"""Time real requests from wherever you run it, next to what the server says.

Every response carries `meta.took_ms`, the server's own measurement of the
same request. Comparing it against the wall clock on this side splits a
request in two: what the service spent, and what everything between you and
it spent. Nothing else in this repository can measure both halves of one
request.

Run it during a load test, from two places, and compare:

    # inside the container - loopback only, no veth, no bridge, no NAT
    docker exec -it propensity-api python probe.py 200

    # from the host or another machine - the full network path
    python probe.py 200 http://<server>:8000

Fast inside and slow outside means the wait is in the container's network
path, not in the application. Slow in both means the application, and
workers.py will say which worker and why.

Two passes run each time. `keep-alive` reuses one connection, the way a real
client does. `new conn` opens one per request, which also exercises the
accept path - if only that pass is slow, connections are the problem rather
than requests.
"""

from __future__ import annotations

import http.client
import json
import os
import random
import statistics
import sys
import time
from typing import List, Optional, Tuple
from urllib.parse import urlparse

PAYLOAD = int(os.getenv("PAYLOAD", "10"))
MAX_CUST_ID = int(os.getenv("MAX_CUST_ID", "10000000"))
PYGROUP_IDS = [int(x) for x in os.getenv("PYGROUP_IDS", "1,2,3").split(",")]


def body(rng: random.Random) -> bytes:
    return json.dumps({
        "cust_no": [f"{rng.randint(1, MAX_CUST_ID):011d}" for _ in range(PAYLOAD)],
        "pygroup_id": rng.choice(PYGROUP_IDS),
    }).encode()


def once(conn: http.client.HTTPConnection, raw: bytes) -> Tuple[float, Optional[float], int]:
    t0 = time.perf_counter()
    conn.request("POST", "/propensity", raw,
                 {"Content-Type": "application/json"})
    resp = conn.getresponse()
    data = resp.read()
    wall = (time.perf_counter() - t0) * 1000
    took = None
    if resp.status == 200:
        try:
            took = json.loads(data)["meta"]["took_ms"]
        except (ValueError, KeyError):
            pass
    return wall, took, resp.status


def run(host: str, port: int, n: int, reuse: bool) -> None:
    rng = random.Random(11)
    walls: List[float] = []
    tooks: List[float] = []
    bad = 0
    conn = http.client.HTTPConnection(host, port, timeout=60) if reuse else None
    for _ in range(n):
        c = conn or http.client.HTTPConnection(host, port, timeout=60)
        try:
            wall, took, status = once(c, body(rng))
        except Exception as exc:
            bad += 1
            if conn is not None:          # a dead connection stays dead
                conn.close()
                conn = http.client.HTTPConnection(host, port, timeout=60)
            print(f"    request failed: {type(exc).__name__}: {exc}",
                  file=sys.stderr)
            continue
        finally:
            if conn is None:
                c.close()
        if status != 200:
            bad += 1
            continue
        walls.append(wall)
        if took is not None:
            tooks.append(took)
    if conn is not None:
        conn.close()

    label = "keep-alive" if reuse else "new conn "
    if not walls:
        print(f"  {label}  no successful requests ({bad} failed)")
        return
    walls.sort()
    q = lambda a, p: a[min(len(a) - 1, int(len(a) * p / 100))]
    print(f"  {label}  client: p50 {q(walls,50):8.1f}  p95 {q(walls,95):9.1f}  "
          f"max {walls[-1]:9.1f} ms")
    if tooks:
        print(f"{'':13}server: p50 {statistics.median(tooks):8.3f}  "
              f"max {max(tooks):9.3f} ms   "
              f"(meta.took_ms, the handler's own work)")
    if bad:
        print(f"{'':13}{bad} request(s) failed")


def main() -> int:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 100
    target = sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:8000"
    u = urlparse(target)
    host, port = u.hostname or "127.0.0.1", u.port or 8000

    print(f"\nprobing {host}:{port} - {n} requests per pass, payload {PAYLOAD}\n")
    run(host, port, n, reuse=True)
    run(host, port, n, reuse=False)
    print("\n  client >> server means the time is spent outside the handler.")
    print("  Run this inside the container and again from outside during the")
    print("  same load test: if only the outside run is slow, the wait is in")
    print("  the container's network path, not in the application.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
