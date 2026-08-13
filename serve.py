"""Start the API with one SO_REUSEPORT socket per worker.

`uvicorn --workers N` shares one listening socket, so workers race to
accept() and keep-alive pins each connection to whoever won. Measured with
2500 connections over 4 workers that split 42/30/18/10. SO_REUSEPORT lets
the kernel place connections by four-tuple hash instead: 26/26/25/23.

    python serve.py

HOST, PORT, WORKERS, BACKLOG, TIMEOUT_KEEP_ALIVE come from the environment.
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

APP = os.getenv("APP", "propensity_api:app")
HOST = os.getenv("HOST", "0.0.0.0")
PORT = int(os.getenv("PORT", "8000"))
BACKLOG = int(os.getenv("BACKLOG", "4096"))
KEEP_ALIVE = int(os.getenv("TIMEOUT_KEEP_ALIVE", "30"))


def detect_workers() -> int:
    """Default to the container's CPU allowance, not the host's core count."""
    env = os.getenv("WORKERS")
    if env:
        return max(1, int(env))
    try:
        from propensity_api import detect_cpus
        return detect_cpus()
    except Exception:
        return os.cpu_count() or 1


def _listen() -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    # The point of the whole module.
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    sock.bind((HOST, PORT))
    sock.listen(BACKLOG)
    sock.set_inheritable(True)
    return sock


def _worker(index: int) -> None:
    # Names this worker's log file; must precede the app import, which is
    # when the handler is chosen.
    os.environ["PROPENSITY_WORKER"] = f"w{index}"

    # Created in the child: its own socket is the whole point.
    sock = _listen()
    config = uvicorn.Config(
        APP,
        loop="uvloop",
        http="httptools",
        access_log=False,          # the service writes its own; see api_conf
        timeout_keep_alive=KEEP_ALIVE,
        log_level=os.getenv("UVICORN_LOG_LEVEL", "info"),
    )
    server = uvicorn.Server(config)
    server.run(sockets=[sock])


def main() -> int:
    workers = detect_workers()
    print(f"serve: {workers} workers, SO_REUSEPORT on {HOST}:{PORT}, "
          f"backlog {BACKLOG}", flush=True)

    # One stamp per start, so a run's log files group together.
    os.environ.setdefault("PROPENSITY_LOG_STAMP",
                          datetime.now().strftime("%Y%m%d-%H%M%S"))

    ctx = mp.get_context("spawn")
    procs: List[mp.process.BaseProcess] = []
    for i in range(workers):
        p = ctx.Process(target=_worker, args=(i,), daemon=False)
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
