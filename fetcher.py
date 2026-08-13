"""Builds snapshots from Postgres so the API never has to.

    python fetcher.py            # poll forever
    python fetcher.py --once     # build once and exit
    python fetcher.py --check    # healthcheck: 0 when a snapshot is servable
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

import asyncpg
import numpy as np

from config import load_api_config, load_db_config, pg_connect_kwargs
from snapshot import (build_lut, list_versions, lut_plan, read_current,
                      version_name, write_current)

api = load_api_config()
db = load_db_config()

PYISSUE = api["pyissue"]
VIEW = api["view_pattern"].format(pyissue=PYISSUE)
SCHEMA = db["schema"]
PG = pg_connect_kwargs(db)
POLL_SECONDS = int(api["poll_seconds"])
FETCH_CHUNK = int(api["fetch_chunk"])
LUT_MAX_MB = float(api["lut_max_mb"])
KEEP_PER_SLOT = max(1, int(api["keep_per_slot"]))
ROOT = Path(api["snapshot_dir"]) / f"propensity_{PYISSUE}"

_fmt = "%(asctime)s %(levelname)-7s [pid %(process)d] %(name)s: %(message)s"
_log_dir = str(api["log_dir"] or "")
if _log_dir:
    Path(_log_dir).mkdir(parents=True, exist_ok=True)
    _stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    _h: logging.Handler = logging.FileHandler(
        Path(_log_dir) / f"{_stamp}_fetcher.log", encoding="utf-8")
else:
    _h = logging.StreamHandler()
_h.setFormatter(logging.Formatter(_fmt))
logging.basicConfig(level=getattr(logging, str(api["log_level"]).upper(),
                                  logging.INFO), handlers=[_h])
log = logging.getLogger("propensity-fetcher")


async def read_control(conn: asyncpg.Connection) -> Dict[str, Any]:
    """Which slot and batch the loader published."""
    row = await conn.fetchrow(
        f"SELECT * FROM {SCHEMA}.pyissue_slot_control_arg WHERE pyissue = $1",
        PYISSUE)
    if row is None:
        raise RuntimeError(f"No control row for pyissue '{PYISSUE}'. "
                           f"Run the loader first.")
    slot = row["active_slot"]
    if slot is None:
        raise RuntimeError(f"pyissue '{PYISSUE}' has no active slot yet.")
    return {"slot": slot, "batch_id": row[f"{slot}_metadata_id"]}


async def build(conn: asyncpg.Connection, slot: str, batch_id: int,
                dest: Path) -> None:
    """Pull the active slot and write it as .npy files."""
    t0 = time.time()
    tmp = dest.with_name(dest.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)

    try:
        ref = await conn.fetch(
            f"""SELECT pygroup_id, pygroup_name FROM {SCHEMA}.pygroup_ref_arg
                WHERE pyissue = $1 ORDER BY pygroup_id""", PYISSUE)
        if not ref:
            raise RuntimeError(f"pygroup_ref_arg is empty for '{PYISSUE}'")
        pygroup_ids = [int(r["pygroup_id"]) for r in ref]
        pygroup_names = [r["pygroup_name"] for r in ref]

        batch_date = await conn.fetchval(
            f"""SELECT last_update_dt FROM {SCHEMA}.pyissue_batch_metadata_arg
                WHERE metadata_id = $1""", batch_id)

        log.info("building slot=%s batch_id=%s pygroup=%d -> %s",
                 slot, batch_id, len(pygroup_ids), dest.name)

        # Pass 1: the sorted distinct cust_no fixes the array length.
        rows = await conn.fetch(
            f"SELECT DISTINCT cust_no FROM {SCHEMA}.{VIEW} ORDER BY cust_no")
        raw = [r["cust_no"] for r in rows]
        del rows

        cust_is_int = bool(raw) and all(c.isdigit() for c in raw[:1000])
        if cust_is_int:
            try:
                cust = np.asarray([int(c) for c in raw], dtype=np.int64)
            except (ValueError, OverflowError):
                cust_is_int = False
                cust = np.asarray(raw, dtype=object)
        else:
            cust = np.asarray(raw, dtype=object)
        del raw

        n_cust = len(cust)
        np.save(tmp / "cust.npy", cust, allow_pickle=not cust_is_int)
        log.info("  %s customers sorted (int64=%s)", f"{n_cust:,}", cust_is_int)

        plan = lut_plan(cust, cust_is_int, LUT_MAX_MB)
        if plan is None:
            lut_base = lut_span = None
            log.info("  no lookup table: key space too sparse or too wide")
        else:
            lut_base, lut_span = plan
            build_lut(cust, lut_base, lut_span, tmp / "cust_lut.npy")
            log.info("  lookup table: span %s, %.0f MB",
                     f"{lut_span:,}", lut_span * 4 / 1024 / 1024)

        # Pass 2: rows stream straight into one on-disk file per pygroup;
        # collecting them first would need ~4 GB transient memory at 300M rows.
        cols = {}
        for pid in pygroup_ids:
            arr = np.lib.format.open_memmap(
                tmp / f"pygroup_{pid}.npy", mode="w+",
                dtype=np.float32, shape=(n_cust,))
            # NaN means no score for that pygroup, not zero.
            arr[:] = np.nan
            cols[pid] = arr

        n_rows = 0
        async with conn.transaction():
            cur = await conn.cursor(
                f"SELECT cust_no, pygroup_id, propensity "
                f"FROM {SCHEMA}.{VIEW}")
            while True:
                batch = await cur.fetch(FETCH_CHUNK)
                if not batch:
                    break
                if cust_is_int:
                    keys = np.fromiter((int(r[0]) for r in batch),
                                       dtype=np.int64, count=len(batch))
                else:
                    keys = np.asarray([r[0] for r in batch], dtype=object)
                r_idx = np.searchsorted(cust, keys)
                g_idx = np.fromiter((r[1] for r in batch),
                                    dtype=np.int64, count=len(batch))
                vals = np.fromiter((r[2] for r in batch),
                                   dtype=np.float32, count=len(batch))
                for pid, arr in cols.items():
                    m = g_idx == pid
                    if m.any():
                        arr[r_idx[m]] = vals[m]
                n_rows += len(batch)
        for arr in cols.values():
            arr.flush()
        cols.clear()

        (tmp / "meta.json").write_text(json.dumps({
            "slot": slot, "batch_id": batch_id,
            "batch_date": batch_date.isoformat() if batch_date else None,
            "n_rows": n_rows, "n_cust": n_cust, "cust_is_int": cust_is_int,
            "lut_base": lut_base, "lut_span": lut_span,
            "pygroup_ids": pygroup_ids, "pygroup_names": pygroup_names,
            "built_at": datetime.now(timezone.utc).isoformat(),
            "build_seconds": round(time.time() - t0, 1),
        }))

        # Renamed in, so the directory appears whole or not at all.
        tmp.rename(dest)
        log.info("built %s: %s customers x %d pygroups, %s rows, %.1fs",
                 dest.name, f"{n_cust:,}", len(pygroup_ids),
                 f"{n_rows:,}", time.time() - t0)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def prune() -> None:
    """Keep the newest batches per slot; the rest go."""
    current = read_current(ROOT)
    keep = current["path"] if current else None

    # Per slot, not overall: ping-pong can roll back to the other slot and
    # that version has to still be on disk when it does.
    by_slot: Dict[str, list] = {}
    for v in list_versions(ROOT):
        by_slot.setdefault(v["slot"], []).append(v)

    for versions in by_slot.values():
        versions.sort(key=lambda v: v["batch_id"], reverse=True)
        for v in versions[KEEP_PER_SLOT:]:
            if v["path"] == keep:
                continue
            # Safe while the API has it mapped: the inode lives until the API
            # drops it, and the API only opens what current.json names.
            shutil.rmtree(v["path"], ignore_errors=True)
            log.info("pruned %s", v["path"].name)


async def cycle() -> bool:
    """One check against the control table. True when the version changed."""
    conn = await asyncpg.connect(**PG, command_timeout=7200)
    try:
        ctl = await read_control(conn)
        slot, batch_id = ctl["slot"], ctl["batch_id"]
        current = read_current(ROOT)
        if current and current["slot"] == slot \
                and current["batch_id"] == batch_id:
            return False

        dest = ROOT / version_name(slot, batch_id)
        if not (dest / "meta.json").is_file():
            await build(conn, slot, batch_id, dest)
        else:
            # Rollback to a version still on disk: repoint, do not rebuild.
            log.info("%s already built, switching to it", dest.name)

        # Only now, with the npy files complete, is the version published.
        write_current(ROOT, slot, batch_id)
        log.info("now serving %s", dest.name)
        prune()
        return True
    finally:
        await conn.close()


async def loop() -> int:
    log.info("fetcher start pyissue=%s view=%s root=%s poll=%ds keep=%d/slot",
             PYISSUE, VIEW, ROOT, POLL_SECONDS, KEEP_PER_SLOT)
    while True:
        try:
            await cycle()
        except Exception as exc:
            # Keep the last good snapshot: yesterday's data beats none.
            log.error("cycle failed: %s: %s", type(exc).__name__, exc)
        await asyncio.sleep(POLL_SECONDS)


def check() -> int:
    """Healthcheck; compose gates the API on this."""
    current = read_current(ROOT)
    if not current:
        print(f"no servable snapshot under {ROOT}", file=sys.stderr)
        return 1
    print(f"serving {current['version']}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Propensity snapshot fetcher.")
    ap.add_argument("--once", action="store_true",
                    help="build once and exit")
    ap.add_argument("--check", action="store_true",
                    help="exit 0 when a snapshot is servable")
    a = ap.parse_args()

    ROOT.mkdir(parents=True, exist_ok=True)
    if a.check:
        return check()
    if a.once:
        asyncio.run(cycle())
        return 0
    return asyncio.run(loop())


if __name__ == "__main__":
    sys.exit(main())
