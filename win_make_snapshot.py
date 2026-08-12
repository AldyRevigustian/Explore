"""Bangun snapshot sintetis tanpa Postgres, untuk tes di Windows.

Tes kapasitas tidak butuh data asli - ia butuh data dengan BENTUK yang sama:
jumlah nasabah yang sama, jumlah pygroup yang sama, dan cust_no yang rapat
sehingga tabel indeks terbentuk persis seperti di produksi.

    python win_make_snapshot.py
    python win_make_snapshot.py --customers 10000000 --pygroups 3

Hasilnya ditulis ke .\\win_snapshot\\v_win_1 dan dipakai win_app.py.
Butuh sekitar 240 MB disk untuk 10 juta nasabah x 3 pygroup.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from propensity_api import build_lut, lut_plan


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--customers", type=int, default=10_000_000)
    ap.add_argument("--pygroups", type=int, default=3)
    ap.add_argument("--dest", default=r".\win_snapshot\v_win_1")
    ap.add_argument("--lut-max-mb", type=float, default=512.0)
    a = ap.parse_args()

    dest = Path(a.dest)
    dest.mkdir(parents=True, exist_ok=True)
    pygroup_ids = list(range(1, a.pygroups + 1))
    t0 = time.time()

    print(f"membangun {a.customers:,} nasabah x {a.pygroups} pygroup -> {dest}")

    # cust_no 1..N, sama seperti yang ditulis loader (11 digit, nol di depan).
    # Rapat, jadi tabel indeks pasti terbentuk - itu yang dipakai produksi.
    cust = np.arange(1, a.customers + 1, dtype=np.int64)
    np.save(dest / "cust.npy", cust)
    print(f"  cust.npy      {cust.nbytes / 1e6:8.0f} MB")

    plan = lut_plan(cust, True, a.lut_max_mb)
    if plan is None:
        lut_base = lut_span = None
        print("  cust_lut.npy  (dilewati - anggaran lut_max_mb terlampaui)")
    else:
        lut_base, lut_span = plan
        build_lut(cust, lut_base, lut_span, dest / "cust_lut.npy")
        print(f"  cust_lut.npy  {lut_span * 4 / 1e6:8.0f} MB")

    rng = np.random.default_rng(42)
    step = 2_000_000
    for pid in pygroup_ids:
        arr = np.lib.format.open_memmap(
            dest / f"pygroup_{pid}.npy", mode="w+",
            dtype=np.float32, shape=(a.customers,))
        for i in range(0, a.customers, step):
            n = min(step, a.customers - i)
            arr[i:i + n] = rng.random(n, dtype=np.float32)
        arr.flush()
        del arr
        print(f"  pygroup_{pid}.npy {a.customers * 4 / 1e6:8.0f} MB")

    (dest / "meta.json").write_text(json.dumps({
        "slot": "win", "batch_id": 1,
        "batch_date": datetime.now(timezone.utc).isoformat(),
        "n_rows": a.customers * a.pygroups, "n_cust": a.customers,
        "cust_is_int": True, "lut_base": lut_base, "lut_span": lut_span,
        "pygroup_ids": pygroup_ids,
        "pygroup_names": [f"pygroup_{p}" for p in pygroup_ids],
        "built_at": datetime.now(timezone.utc).isoformat(),
        "build_seconds": round(time.time() - t0, 1),
    }))

    print(f"selesai dalam {time.time() - t0:.0f} detik")
    print(f"jalankan berikutnya: python win_run_test.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
