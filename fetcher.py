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
from typing import Any, Dict, Tuple

import asyncpg
import numpy as np

from config import load_api_config, load_db_config, pg_connect_kwargs
from snapshot import list_versions, read_current, version_name, write_current

api = load_api_config()
db = load_db_config()

PYISSUE = api["pyissue"]
VIEW = api["view_pattern"].format(pyissue=PYISSUE)
SCHEMA = db["schema"]
PG = pg_connect_kwargs(db)
POLL_SECONDS = int(api["poll_seconds"])
LUT_MAX_MB = float(api["lut_max_mb"])
COPY_WORKERS = int(api["copy_parallel_workers"])
KEEP_PER_SLOT = max(1, int(api["keep_per_slot"]))
ROOT = Path(api["snapshot_dir"]) / f"propensity_{PYISSUE}"

# Rows per block while building. 8M rows is ~128 MB of working set.
BLOCK = 8_000_000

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

_SIG = b"PGCOPY\n\377\r\n\0"

# One COPY BINARY row: a length prefix before each field, all three fixed
# width, so a block of rows parses as one numpy view instead of row by row.
_WIRE = np.dtype([("_n", ">i2"), ("_w0", ">i4"), ("cust", ">i8"),
                  ("_w1", ">i4"), ("pg", ">i4"), ("_w2", ">i4"), ("val", ">f4")])

# The same row packed native-endian, which is what the temp file holds.
_ROW = np.dtype([("cust", "<i8"), ("pg", "<i4"), ("val", "<f4")])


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


async def copy_rows(conn: asyncpg.Connection, path: Path) -> Tuple[int, int, int]:
    """Stream the view into a packed file. Returns (rows, min cust, max cust).

    COPY BINARY, not a cursor: asyncpg would otherwise build a Record and three
    Python objects per row, which at 150M rows is minutes of pure allocation.
    """
    sql = (f"SELECT cust_no::bigint, pygroup_id::int4, "
           f"coalesce(propensity, 'NaN'::float4) FROM {SCHEMA}.{VIEW}")
    if COPY_WORKERS:
        # The planner will not pick a parallel scan for a COPY that returns
        # every row unless the per-tuple transfer cost is discounted.
        await conn.execute(f"SET max_parallel_workers_per_gather = {COPY_WORKERS}")
        await conn.execute("SET parallel_tuple_cost = 0")
    buf = bytearray()
    out = open(path, "wb", buffering=1 << 20)
    seen_header = False
    n = 0
    lo = np.iinfo(np.int64).max
    hi = np.iinfo(np.int64).min

    async def sink(data: bytes) -> None:
        nonlocal seen_header, n, lo, hi
        buf.extend(data)
        if not seen_header:
            if len(buf) < 19:
                return
            if bytes(buf[:11]) != _SIG:
                raise RuntimeError("not a COPY BINARY stream")
            ext = int.from_bytes(buf[15:19], "big")
            if len(buf) < 19 + ext:
                return
            del buf[:19 + ext]
            seen_header = True
        take = (len(buf) // _WIRE.itemsize) * _WIRE.itemsize
        if not take:
            return
        wire = np.frombuffer(bytes(buf[:take]), dtype=_WIRE)
        del buf[:take]
        # A NULL is width -1 and would shift every row after it out of step.
        if not (np.all(wire["_n"] == 3) and np.all(wire["_w0"] == 8)
                and np.all(wire["_w1"] == 4) and np.all(wire["_w2"] == 4)):
            raise RuntimeError("unexpected NULL or column layout in the "
                               "COPY stream; cust_no and pygroup_id must be "
                               "NOT NULL")
        rows = np.empty(len(wire), dtype=_ROW)
        rows["cust"] = wire["cust"]
        rows["pg"] = wire["pg"]
        rows["val"] = wire["val"]
        out.write(rows)
        n += len(rows)
        lo = min(lo, int(rows["cust"].min()))
        hi = max(hi, int(rows["cust"].max()))

    try:
        await conn.copy_from_query(sql, output=sink, format="binary",
                                   timeout=7200)
    finally:
        out.close()
    if bytes(buf) != b"\xff\xff":
        raise RuntimeError("COPY stream ended mid-row")
    if n == 0:
        raise RuntimeError(f"{SCHEMA}.{VIEW} is empty")
    return n, lo, hi


def build_lut(rows_path: Path, n_rows: int, base: int, span: int,
              path: Path) -> int:
    """Write the cust_no -> row table. Returns the customer count.

    Mark every key that exists, then prefix-sum the marks: the running total
    is the row number, and keys nobody owns stay -1. That replaces sorting
    150M keys with two sequential passes.
    """
    lut = np.lib.format.open_memmap(path, mode="w+", dtype=np.int32,
                                    shape=(span,))
    lut[:] = 0
    raw = np.memmap(rows_path, dtype=_ROW, mode="r")
    for i in range(0, n_rows, BLOCK):
        lut[raw["cust"][i:i + BLOCK] - base] = 1
    del raw

    total = 0
    for i in range(0, span, BLOCK):
        b = lut[i:i + BLOCK]
        present = b != 0
        np.cumsum(b, out=b)
        b += total
        total = int(b[-1])
        # Ranks are 0-based and run in ascending cust_no order.
        b[:] = np.where(present, b - 1, -1)
    lut.flush()
    del lut
    return total


def build_cust(rows_path: Path, n_rows: int, path: Path) -> np.ndarray:
    """Sorted distinct cust_no, for a key space too sparse for a table.

    Sorting 150M keys is what the table avoids, so this is the slower path;
    it exists because 4 bytes per key in the range can be hundreds of GB.
    """
    raw = np.memmap(rows_path, dtype=_ROW, mode="r")
    keys = np.empty(n_rows, dtype=np.int64)
    for i in range(0, n_rows, BLOCK):
        keys[i:i + BLOCK] = raw["cust"][i:i + BLOCK]
    del raw
    # Not np.unique: it copies twice and quicksorts. Timsort runs on the
    # existing order - rows arrive grouped by customer - and the mask is one
    # pass. Measured at 60M keys: 30s against 0.4s.
    keys.sort(kind="stable")
    first = np.empty(n_rows, dtype=bool)
    first[0] = True
    np.not_equal(keys[1:], keys[:-1], out=first[1:])
    cust = keys[first]
    del keys, first
    np.save(path, cust)
    return cust


def fill_columns(rows_path: Path, n_rows: int, index,
                 cols: Dict[int, np.ndarray]) -> Dict[int, int]:
    """Scatter each row's propensity into its pygroup file."""
    filled = {pid: 0 for pid in cols}
    raw = np.memmap(rows_path, dtype=_ROW, mode="r")
    for i in range(0, n_rows, BLOCK):
        blk = raw[i:i + BLOCK]
        rows = index(blk["cust"])
        pg = blk["pg"]
        val = blk["val"]
        for pid, arr in cols.items():
            m = pg == pid
            hits = int(m.sum())
            if hits:
                arr[rows[m]] = val[m]
                filled[pid] += hits
    del raw
    return filled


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

        sample = await conn.fetch(
            f"SELECT cust_no FROM {SCHEMA}.{VIEW} LIMIT 1000")
        bad = next((r[0] for r in sample if not str(r[0]).isdigit()), None)
        if bad is not None:
            raise RuntimeError(f"cust_no must be digits only, found '{bad}'")

        log.info("building slot=%s batch_id=%s pygroup=%d -> %s",
                 slot, batch_id, len(pygroup_ids), dest.name)

        rows_path = tmp / "_rows.bin"
        t = time.time()
        n_rows, lo, hi = await copy_rows(conn, rows_path)
        mb = rows_path.stat().st_size / 1024 / 1024
        log.info("  copy: %s rows, %.0f MB, %.1fs",
                 f"{n_rows:,}", mb, time.time() - t)

        base, span = lo, hi - lo + 1
        need_mb = span * 4 / 1024 / 1024
        use_lut = need_mb <= LUT_MAX_MB

        t = time.time()
        if use_lut:
            n_cust = build_lut(rows_path, n_rows, base, span,
                               tmp / "cust_lut.npy")
            log.info("  lookup table: %s customers, span %s, %.0f MB, %.1fs",
                     f"{n_cust:,}", f"{span:,}", need_mb, time.time() - t)
        else:
            cust = build_cust(rows_path, n_rows, tmp / "cust.npy")
            n_cust = len(cust)
            log.warning("  binary search: %s customers; a table for "
                        "%s..%s would need %s MB against lut_max_mb %s (%.1fs)",
                        f"{n_cust:,}", lo, hi, f"{need_mb:,.0f}",
                        f"{LUT_MAX_MB:,.0f}", time.time() - t)

        t = time.time()
        cols = {}
        for pid in pygroup_ids:
            arr = np.lib.format.open_memmap(
                tmp / f"pygroup_{pid}.npy", mode="w+",
                dtype=np.float32, shape=(n_cust,))
            # NaN means no score for that pygroup, not zero.
            arr[:] = np.nan
            cols[pid] = arr
        if use_lut:
            lut = np.load(tmp / "cust_lut.npy", mmap_mode="r")

            def index(keys):
                return lut[keys - base]
        else:
            def index(keys):
                # Every key came from this file, so no hit needs verifying.
                return np.searchsorted(cust, keys)

        filled = fill_columns(rows_path, n_rows, index, cols)
        for arr in cols.values():
            arr.flush()
        cols.clear()
        log.info("  scatter: %d pygroups, %.1fs", len(pygroup_ids),
                 time.time() - t)

        # An id in the data that pygroup_ref_arg does not list would otherwise
        # produce an all-NaN pygroup and no error at all.
        empty = [pid for pid, c in filled.items() if c == 0]
        if len(empty) == len(pygroup_ids):
            raise RuntimeError(
                f"no row matched any pygroup_id in pygroup_ref_arg "
                f"{pygroup_ids}; the view carries different ids")
        if empty:
            log.warning("  pygroup %s has no rows in this batch",
                        ", ".join(str(p) for p in empty))

        (tmp / "meta.json").write_text(json.dumps({
            "slot": slot, "batch_id": batch_id,
            "batch_date": batch_date.isoformat() if batch_date else None,
            "n_rows": n_rows, "n_cust": n_cust,
            "lut_base": base if use_lut else None,
            "lut_span": span if use_lut else None,
            "pygroup_ids": pygroup_ids, "pygroup_names": pygroup_names,
            "built_at": datetime.now(timezone.utc).isoformat(),
            "build_seconds": round(time.time() - t0, 1),
        }))

        rows_path.unlink()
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
        try:
            asyncio.run(cycle())
        except Exception as exc:
            log.error("build failed: %s: %s", type(exc).__name__, exc)
            return 1
        return 0
    return asyncio.run(loop())


if __name__ == "__main__":
    sys.exit(main())
