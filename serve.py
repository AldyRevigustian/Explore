"""Start the API with one listening socket per worker.

`uvicorn --workers N` forks N processes that share a single listening
socket, so every new connection goes to whichever worker wins the race to
accept() it. That race is not fair - the kernel wakes the most recently
blocked waiter, which tends to be the same one - and with keep-alive
clients the assignment is permanent: a connection stays on the worker that
accepted it until it closes.

Measured here with 2500 keep-alive connections over 4 workers, the split
came out 42 / 30 / 18 / 10 percent. The busiest worker carries four times
the load of the quietest, saturates first, and its clients queue for
seconds while the other workers' clients are still answered in
milliseconds. A load test sees that as a healthy median with a p90 in
seconds, and the container's CPU sits near one core no matter how many
workers were asked for.

SO_REUSEPORT replaces the race. Each worker binds its own socket on the
same port and the kernel chooses one by hashing the connection's
four-tuple, which spreads connections evenly and keeps them that way.

Usage mirrors the uvicorn command it replaces:

    python serve.py

    HOST, PORT, WORKERS, BACKLOG, TIMEOUT_KEEP_ALIVE from the environment.
"""

from __future__ import annotations

import multiprocessing as mp
import os
import signal
import socket
import sys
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
    # The point of the whole module. Without it every worker below would be
    # sharing one queue again.
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    sock.bind((HOST, PORT))
    sock.listen(BACKLOG)
    sock.set_inheritable(True)
    return sock


def _worker() -> None:
    # Created inside the child: each worker needs its own socket, which is
    # what makes the kernel spread connections instead of racing for them.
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

    ctx = mp.get_context("spawn")
    procs: List[mp.process.BaseProcess] = []
    for _ in range(workers):
        p = ctx.Process(target=_worker, daemon=False)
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

    # A worker that dies takes its share of the connections with it and is
    # not replaced, so the container is better off restarting whole than
    # limping on with fewer sockets than it advertises.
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
