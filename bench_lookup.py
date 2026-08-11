"""Time the lookup itself, on this machine and this snapshot.

Everything else in a load test - the generator, the network, uvicorn, the
host's spare CPU - sits between you and the question "is the data path
slow here?". This answers it directly: no HTTP, no sockets, no load
generator. Run it inside the API container, against the snapshot the API
is actually serving.

    docker exec -it propensity-api python bench_lookup.py

Compare the reported us/request against the reference in README.md
(BAGIAN 4). If this is fast and the API is slow, the time is going
somewhere outside the handler and `curl /status` is the next stop. If
this is slow, `cpu_seconds` and `major_faults` below say whether the
machine is computing or waiting on disk.
"""

from __future__ import annotations

import os
import random
import sys
import time
from pathlib import Path
from typing import List, Optional

import numpy as np

import propensity_api as P

PAYLOAD = int(os.getenv("PAYLOAD", "10"))
ITERS = int(os.getenv("ITERS", "5000"))


def _proc() -> tuple:
    """(cpu_seconds, major_faults) for this process."""
    try:
        raw = Path("/proc/self/stat").read_text()
        f = raw[raw.rindex(")") + 2:].split()
        ticks = os.sysconf("SC_CLK_TCK")
        return (int(f[11]) + int(f[12])) / ticks, int(f[9])
    except Exception:
        return 0.0, 0


def find_snapshot(arg: Optional[str]) -> Path:
    """The version directory the API is serving, or the newest one present."""
    if arg:
        p = Path(arg)
        if not (p / "meta.json").is_file():
            raise SystemExit(
                f"{p} is not a snapshot version directory "
                f"(no meta.json). Expected something like {P.ROOT}/v_a_123.")
        return p
    versions = sorted((d for d in P.ROOT.glob("v_*") if d.is_dir()),
                      key=lambda d: d.stat().st_mtime)
    if not versions:
        raise SystemExit(
            f"No snapshot under {P.ROOT}. Start the API first, or pass the "
            f"version directory as an argument.")
    return versions[-1]


def sample_keys(snap: "P.Snapshot", n: int) -> List[List[str]]:
    """Batches drawn from customers that really exist in this snapshot.

    Random digits would mostly miss, and a miss skips the score gather -
    which would quietly measure the cheaper half of the work.
    """
    rng = random.Random(7)
    total = snap.n_cust
    cust = snap.cust
    out = []
    for _ in range(n):
        rows = [rng.randrange(total) for _ in range(PAYLOAD)]
        out.append([str(cust[r]) for r in rows])
    return out


def main() -> None:
    snap_dir = find_snapshot(sys.argv[1] if len(sys.argv) > 1 else None)
    print(f"snapshot   : {snap_dir}")
    t0 = time.time()
    snap = P.Snapshot(snap_dir)
    print(f"opened in  : {time.time() - t0:.1f}s")
    print(f"customers  : {snap.n_cust:,}")
    print(f"pygroups   : {len(snap.pygroup_ids)}")
    print(f"cust_is_int: {snap.cust_is_int}")
    print(f"lookup     : {'lut' if snap.lut is not None else 'binary_search'}")
    print(f"mapped     : {snap.mapped_mb():.0f} MB")

    if P.cfg.warm_snapshot:
        t0 = time.time()
        snap.warm()
        print(f"warmed in  : {time.time() - t0:.1f}s")

    pid = snap.pygroup_ids[0]
    column = snap.columns[pid]
    batches = sample_keys(snap, ITERS)

    for b in batches[:200]:                     # let the interpreter settle
        snap.row_index(b)

    cpu0, flt0 = _proc()
    t_idx = t_gather = t_build = 0.0
    wall = time.perf_counter()
    for b in batches:
        a = time.perf_counter()
        idx = snap.row_index(b)
        c = time.perf_counter()

        hit = idx >= 0
        vals = np.asarray(column[np.where(hit, idx, 0)], dtype=np.float32)
        vals[~hit] = np.nan
        scores = np.round(vals.astype(np.float64), 6).tolist()
        d = time.perf_counter()

        [{"cust_no": k, "propensity": None if s != s else s}
         for k, s in zip(b, scores)]
        e = time.perf_counter()

        t_idx += c - a
        t_gather += d - c
        t_build += e - d
    wall = time.perf_counter() - wall
    cpu1, flt1 = _proc()

    per = wall / ITERS * 1e6
    print()
    print(f"payload    : {PAYLOAD} cust_no per request, {ITERS:,} requests")
    print(f"  row_index  {t_idx / ITERS * 1e6:8.1f} us")
    print(f"  gather     {t_gather / ITERS * 1e6:8.1f} us")
    print(f"  build      {t_build / ITERS * 1e6:8.1f} us")
    print(f"  TOTAL      {per:8.1f} us/request  ->  {1e6 / per:,.0f} rps on one core")
    print()
    cpu = cpu1 - cpu0
    print(f"cpu burned : {cpu:.1f}s of {wall:.1f}s wall  ({cpu / wall * 100:.0f}%)")
    print(f"major page faults during the run: {flt1 - flt0:,}")
    if wall and cpu / wall < 0.8:
        print("  -> the process spent most of its time waiting, not computing.")
        print("     With major faults above zero that wait is the snapshot")
        print("     being read off disk: check what snapshot_dir points at.")


if __name__ == "__main__":
    main()
