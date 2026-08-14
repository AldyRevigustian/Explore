"""Start the API with one SO_REUSEPORT socket per worker.

    python serve.py

`uvicorn --workers N` shares one listening socket, so workers race to accept()
and keep-alive pins each connection to whoever won: 2500 connections over 4
workers split 42/30/18/10, against 26/26/25/23 here.

Host, port, worker count and backlog come from configs/api_conf.yaml.
"""

from __future__ import annotations

import multiprocessing as mp
import os
import signal
import socket
import sys
from datetime import datetime
from typing import List

import uvicorn

import config

APP = "propensity_api:app"

api = config.load_api_config()
HOST = str(api["host"])
PORT = int(api["port"])
BACKLOG = int(api["backlog"])
KEEP_ALIVE = int(api["keep_alive_seconds"])
LOG_LEVEL = str(api["log_level"]).lower()


def detect_workers() -> int:
    """Configured count, or the container's CPU allowance when set to 0."""
    return max(1, int(api["workers"])) if int(api["workers"]) else \
        config.detect_cpus()


def _listen() -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    # The point of the whole module.
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    sock.bind((HOST, PORT))
    sock.listen(BACKLOG)
    sock.set_inheritable(True)
    return sock


def _worker(index: int, stamp: str) -> None:
    # Names this worker's log file; must precede the app import.
    config.WORKER = f"w{index}"
    config.STAMP = stamp

    # Created in the child: its own socket is the whole point.
    sock = _listen()
    cfg = uvicorn.Config(
        APP,
        loop="uvloop",
        http="httptools",
        access_log=False,          # the service writes its own; see api_conf
        timeout_keep_alive=KEEP_ALIVE,
        log_level=LOG_LEVEL,
    )
    server = uvicorn.Server(cfg)
    server.run(sockets=[sock])


def main() -> int:
    workers = detect_workers()
    print(f"serve: {workers} workers, SO_REUSEPORT on {HOST}:{PORT}, "
          f"backlog {BACKLOG}", flush=True)

    # One stamp per start, so a run's log files group together.
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")

    ctx = mp.get_context("spawn")
    procs: List[mp.process.BaseProcess] = []
    for i in range(workers):
        p = ctx.Process(target=_worker, args=(i, stamp), daemon=False)
        p.start()
        procs.append(p)

    stopping = False

    def _shutdown(signum, _frame):
        nonlocal stopping
        stopping = True
        for p in procs:
            if p.pid:
                try:
                    os.kill(p.pid, signum)
                except ProcessLookupError:
                    pass

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    # A dead worker is not replaced, so restart whole rather than serve with
    # fewer sockets than the port advertises.
    while True:
        for p in procs:
            p.join(timeout=0.5)
            if p.exitcode is not None and not stopping:
                print(f"serve: worker {p.pid} exited with {p.exitcode}, "
                      f"stopping the rest", flush=True)
                _shutdown(signal.SIGTERM, None)
                for q in procs:
                    q.join(timeout=10)
                return 1
        if stopping and all(p.exitcode is not None for p in procs):
            return 0


if __name__ == "__main__":
    sys.exit(main())
