"""API yang memuat snapshot lokal, tanpa Postgres.

propensity_api membangun snapshot-nya dari Postgres dan mem-poll tabel kontrol
untuk batch baru. Untuk tes kapasitas di laptop Windows keduanya tidak
diperlukan dan hanya menambah hal yang bisa gagal - yang diukur adalah jalur
request, dan jalur itu identik.

Semua sisanya kode asli: middleware ASGI, admission control, jalur cepat
/propensity, orjson, tabel indeks. Tidak ada yang di-stub selain sumber data.

Dipakai oleh win_serve_api.py; tidak dijalankan langsung.
"""

from __future__ import annotations

import os
from pathlib import Path

import propensity_api as P

# Ditentukan win_serve_api.py; default cocok dengan win_make_snapshot.py.
SNAPSHOT = Path(os.getenv("WIN_SNAPSHOT", r".\win_snapshot\v_win_1"))


async def _refresh(force: bool = False) -> bool:
    """Ganti pembangun snapshot berbasis Postgres dengan pemuat direktori."""
    if P.state.current is not None:
        return False
    if not (SNAPSHOT / "meta.json").is_file():
        raise RuntimeError(
            f"Snapshot tidak ada di {SNAPSHOT}. "
            f"Jalankan dulu: python win_make_snapshot.py")
    snap = P.Snapshot(SNAPSHOT)
    if P.cfg.warm_snapshot:
        snap.warm()
    P.state.current = snap
    P.state.reload_count += 1
    return True


P.refresh_if_changed = _refresh
app = P.app
