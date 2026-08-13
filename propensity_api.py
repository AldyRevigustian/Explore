"""Propensity score lookup API. One process serves one pyissue.
See README.md.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import asyncpg
import numpy as np
import orjson
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import ORJSONResponse
from pydantic import BaseModel, Field, field_validator

from config import load_api_config, load_db_config, pg_connect_kwargs

__version__ = "1.0.0"


# ========================================================
#                     CONFIGURATION                      #
# ========================================================
class Settings:
    """Runtime settings drawn from configs/pg_db_conf.yaml and configs/api_conf.yaml."""

    __slots__ = ("db", "api", "pg", "schema", "pyissue", "view_pattern",
                 "poll_seconds", "fetch_chunk", "max_items", "max_concurrent",
                 "queue_timeout", "snapshot_dir", "log_level",
                 "access_log", "warm_snapshot", "lut_max_mb", "sources")

    def __init__(self) -> None:
        self.db  = load_db_config()
        self.api = load_api_config()
        self.sources = (self.db["_path"], self.api["_path"])

        self.pg     = pg_connect_kwargs(self.db)
        self.schema = self.db["schema"]

        self.pyissue      = self.api["pyissue"]
        self.view_pattern = self.api["view_pattern"]
        self.poll_seconds = int(self.api["poll_seconds"])
        self.fetch_chunk  = int(self.api["fetch_chunk"])
        self.max_items    = int(self.api["max_items"])
        self.max_concurrent  = int(self.api["max_concurrent"])
        self.queue_timeout   = float(self.api["queue_timeout_ms"]) / 1000
        self.snapshot_dir = self.api["snapshot_dir"]
        self.log_level    = str(self.api["log_level"]).upper()
        self.access_log   = bool(self.api["access_log"])
        self.warm_snapshot = bool(self.api["warm_snapshot"])
        self.lut_max_mb    = float(self.api["lut_max_mb"])

        if self.poll_seconds < 10:
            raise RuntimeError("api.poll_seconds must be at least 10")
        if self.max_items < 1:
            raise RuntimeError("api.max_items must be at least 1")
        if self.max_concurrent < 1:
            raise RuntimeError("api.max_concurrent must be at least 1")
        if self.queue_timeout <= 0:
            raise RuntimeError("api.queue_timeout_ms must be positive")

    @property
    def view(self) -> str:
        return self.view_pattern.format(pyissue=self.pyissue)


cfg = Settings()

logging.basicConfig(
    level=getattr(logging, cfg.log_level, logging.INFO),
    format="%(asctime)s %(levelname)-7s [pid %(process)d] %(name)s: %(message)s",
)
log = logging.getLogger("propensity-api")


# Only one worker may build a snapshot; the rest wait for the version
# directory to appear. flock is POSIX-only and importing it at module level
# made this service impossible to even start on Windows, so the lock is taken
# through whichever primitive the platform has. Both release automatically if
# the holder dies - a lock file created with O_EXCL would not, and a worker
# killed mid-build would then block every later start.
try:
    import fcntl
    _msvcrt = None
except ImportError:                       # Windows
    fcntl = None
    import msvcrt as _msvcrt


def _try_lock(fh) -> bool:
    """Take an exclusive lock without blocking. True if we got it."""
    try:
        if fcntl is not None:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            _msvcrt.locking(fh.fileno(), _msvcrt.LK_NBLCK, 1)
        return True
    except OSError:                       # BlockingIOError is an OSError
        return False


def _unlock(fh) -> None:
    try:
        if fcntl is not None:
            fcntl.flock(fh, fcntl.LOCK_UN)
        else:
            fh.seek(0)
            _msvcrt.locking(fh.fileno(), _msvcrt.LK_UNLCK, 1)
    except OSError:
        pass


def detect_cpus() -> int:
    """Real CPU allowance; os.cpu_count() reports host cores, not the cgroup."""
    try:
        quota, period = Path("/sys/fs/cgroup/cpu.max").read_text().split()
        if quota != "max":
            return max(1, int(int(quota) / int(period)))
    except Exception:
        pass
    try:
        q = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_quota_us").read_text())
        p = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_period_us").read_text())
        if q > 0:
            return max(1, q // p)
    except Exception:
        pass
    return os.cpu_count() or 1


# Worker processes mmap these files rather than each holding its own copy, so
# the kernel keeps one set of pages in the page cache and hands the same
# physical memory to all of them. That holds on an ordinary filesystem, so the
# directory only has to be writable and big enough for the snapshot.
ROOT = Path(cfg.snapshot_dir) / f"propensity_{cfg.pyissue}"
ROOT.mkdir(parents=True, exist_ok=True)
LOCKFILE = ROOT / "build.lock"


# ========================================================
#                         ERRORS                         #
# ========================================================

class ApiError(HTTPException):
    """Error carrying a machine-readable code, so clients never parse text."""

    def __init__(self, status_code: int, code: str, message: str,
                 details: Optional[Dict[str, Any]] = None,
                 headers: Optional[Dict[str, str]] = None):
        super().__init__(status_code=status_code, detail=message,
                         headers=headers)
        self.code = code
        self.message = message
        self.details = details or {}


# ========================================================
#                        SNAPSHOT                        #
# ========================================================

# Batch size from which sorting the lookup keys pays for itself. Measured
# against 10M rows: at 1k sorting is ~30% ahead and at 10k it is 2.6x, both
# far outside run-to-run variance. Below a few hundred keys the two are
# indistinguishable from noise, so the exact cut-off is not critical -
# anywhere in the low hundreds behaves the same. See README.md.
_SORT_MIN = 128

# Python ints are unbounded; the key column is int64. A cust_no with more
# digits than int64 holds parses fine and then raises OverflowError inside
# np.asarray, which reaches the client as a 500 rather than "not found".
_I64_MIN = -(2 ** 63)
_I64_MAX = 2 ** 63 - 1


def lut_plan(cust: np.ndarray, cust_is_int: bool,
             max_mb: float) -> Optional[tuple]:
    """Decide whether a direct cust_no -> row table is worth building.

    Binary search over a sorted array costs log2(n) dependent loads - 23 at
    10M customers - and every one of them is a pointer chase the CPU cannot
    overlap with the next. Once the array outgrows L3 (80 MB of cust_no at
    10M against 33 MB of cache on a typical node) most of those loads reach
    DRAM, and the search alone became 39 us of a 73 us request here.

    A table indexed by cust_no replaces all 23 with a single load. It only
    works when the key space is dense enough that the table stays affordable:
    span is the width of the key range, so a customer base numbered 1..10M
    needs 40 MB, while one scattered across 11-digit account numbers would
    need 400 GB and has to keep the binary search.

    Returns (base, span), or None to fall back to searchsorted.
    """
    n = len(cust)
    if not cust_is_int or n == 0:
        return None
    if n > np.iinfo(np.int32).max:      # row numbers must fit int32
        return None
    base = int(cust[0])
    span = int(cust[-1]) - base + 1
    if span < n:                        # cust is sorted and distinct by
        return None                     # construction; this cannot happen
    if span * 4 / 1024 / 1024 > max_mb:
        return None
    return base, span


def build_lut(cust: np.ndarray, base: int, span: int, path: Path) -> None:
    """Write the cust_no -> row table, -1 where no customer holds that key.

    Filled in chunks: `cust - base` materialised whole would be another
    int64 copy of the key column, 80 MB at 10M and proportionally worse on
    the largest pyissues.
    """
    lut = np.lib.format.open_memmap(path, mode="w+", dtype=np.int32,
                                    shape=(span,))
    lut[:] = -1
    step = 4_000_000
    n = len(cust)
    for i in range(0, n, step):
        j = min(i + step, n)
        lut[np.asarray(cust[i:j], dtype=np.int64) - base] = \
            np.arange(i, j, dtype=np.int32)
    lut.flush()
    del lut


class Snapshot:
    """
    Read-only snapshot mapped from .npy files.

    Immutable once opened; a refresh swaps the global pointer instead, so
    in-flight requests keep the old object and no locking is needed.
    """

    __slots__ = ("cust", "cust_is_int", "columns", "pygroup_ids",
                 "pygroup_names", "name_of_id", "slot", "batch_id",
                 "batch_date", "loaded_at", "n_rows", "path",
                 "lut", "lut_base", "lut_span")

    def __init__(self, path: Path):
        meta = json.loads((path / "meta.json").read_text())
        self.path          = path
        self.slot          = meta["slot"]
        self.batch_id      = meta["batch_id"]
        self.batch_date    = meta.get("batch_date")
        self.n_rows        = meta["n_rows"]
        self.loaded_at     = datetime.now(timezone.utc)
        self.cust_is_int   = meta["cust_is_int"]
        self.pygroup_ids   = meta["pygroup_ids"]
        self.pygroup_names = meta["pygroup_names"]
        self.name_of_id    = dict(zip(self.pygroup_ids, self.pygroup_names))
        # mmap_mode='r' -> pages are shared between workers, never copied
        self.cust = np.load(
            path / "cust.npy",
            mmap_mode="r" if meta["cust_is_int"] else None,
            allow_pickle=not meta["cust_is_int"],
        )
        # One contiguous file per pygroup rather than a single wide matrix.
        # A request touches exactly one of them, so the pages it faults in
        # are packed instead of strided across every pygroup; pygroups that
        # are never requested are never paged in at all.
        self.columns = {
            pid: np.load(path / f"pygroup_{pid}.npy", mmap_mode="r")
            for pid in self.pygroup_ids
        }
        # Optional: written by the builder only when the key space is dense
        # enough to be worth it. Absent on snapshots built before this
        # existed, which simply keep the binary search.
        self.lut = None
        self.lut_base = 0
        self.lut_span = 0
        lut_path = path / "cust_lut.npy"
        if meta.get("lut_base") is not None and lut_path.exists():
            self.lut = np.load(lut_path, mmap_mode="r")
            self.lut_base = int(meta["lut_base"])
            self.lut_span = int(meta["lut_span"])

    @property
    def n_cust(self) -> int:
        return len(self.cust)

    def warm(self) -> None:
        """Fault every page in before serving.

        mmap is lazy: pages arrive only when touched. Without this the first
        few hundred requests each pay a page fault and look far slower than
        steady state, which shows up as a latency spike right after a batch
        swap. Summing forces a sequential read, which the kernel prefetches.

        The stride is one element per 4 KiB page, derived from the dtype. A
        fixed stride of 4096 elements steps 32 KiB through an int64 array and
        leaves seven pages in eight untouched, so most of cust_no was still
        being faulted in on the first requests after a swap.
        """
        arrays = list(self.columns.values())
        if self.lut is not None:
            arrays.append(self.lut)
        if self.cust_is_int:
            # An object array of str is not a memmap and .sum() on it would
            # concatenate every customer number into one string.
            arrays.append(self.cust)
        for arr in arrays:
            step = max(1, 4096 // arr.itemsize)
            float(np.asarray(arr[::step]).sum())

    def mapped_mb(self) -> float:
        """Total bytes mapped. Resident memory is only what has been touched."""
        total = self.cust.nbytes + sum(c.nbytes for c in self.columns.values())
        if self.lut is not None:
            total += self.lut.nbytes
        return total / 1024 / 1024

    def row_index(self, cust_list: List[str]) -> np.ndarray:
        """
        Row index for each cust_no, or -1 when absent.

        searchsorted returns an insertion position, so the hit MUST be
        verified - otherwise an absent customer picks up a neighbour's score.
        """
        if len(self.cust) == 0:
            return np.full(len(cust_list), -1, dtype=np.int64)

        if self.cust_is_int:
            # Build a list then convert once; per-element numpy assignment
            # in a Python loop is far slower.
            tmp: List[int] = []
            for c in cust_list:
                try:
                    v = int(c)
                except (ValueError, TypeError):
                    v = -1
                # -1 is the miss sentinel: cust_no is a digit string, so no
                # real customer can carry it.
                tmp.append(v if _I64_MIN <= v <= _I64_MAX else -1)
            keys = np.asarray(tmp, dtype=np.int64)

            if self.lut is not None:
                # One load per customer instead of a 23-step binary search.
                # Keys outside the table's range - and the -1 written above
                # for anything that was not a number - are masked out before
                # the gather, so they can never pick up another row's score.
                off = keys - self.lut_base
                valid = (off >= 0) & (off < self.lut_span)
                rows = np.asarray(self.lut)[np.where(valid, off, 0)]
                # The table already holds -1 for keys no customer owns.
                return np.where(valid, rows, -1)
        else:
            keys = np.asarray([str(c) for c in cust_list], dtype=object)

        idx = self._search(keys)
        idx = np.clip(idx, 0, len(self.cust) - 1)
        ok = np.asarray(self.cust)[idx] == keys
        return np.where(ok, idx, -1)

    def _search(self, keys: np.ndarray) -> np.ndarray:
        """searchsorted, with the keys pre-sorted once the batch is large.

        Each lookup is a binary search over millions of rows: ~23 dependent
        loads, most of which miss cache. Searching in ascending order makes
        consecutive lookups descend through the same upper nodes and land near
        one another, so the cache serves what the previous key already pulled
        in. Sorting is O(n log n) but runs entirely in L2, and below
        _SORT_MIN keys it costs more than the misses it avoids.
        """
        if len(keys) < _SORT_MIN:
            return np.searchsorted(self.cust, keys)
        order = np.argsort(keys)
        idx = np.empty(len(keys), dtype=np.int64)
        idx[order] = np.searchsorted(self.cust, keys[order])
        return idx


class SnapshotState:
    """Global state holder. The Snapshot object is swapped atomically."""

    def __init__(self) -> None:
        self.current: Optional[Snapshot] = None
        self.refreshing: bool = False
        self.last_error: Optional[str] = None
        self.last_check: Optional[datetime] = None
        self.reload_count: int = 0


state = SnapshotState()


# ========================================================
#                    SNAPSHOT BUILDER                    #
# ========================================================

async def _read_control(conn: asyncpg.Connection) -> Dict[str, Any]:
    row = await conn.fetchrow(
        f"SELECT * FROM {cfg.schema}.pyissue_slot_control_arg WHERE pyissue = $1",
        cfg.pyissue,
    )
    if row is None:
        raise RuntimeError(
            f"No control row for pyissue '{cfg.pyissue}'. "
            f"Run the loader first."
        )
    slot = row["active_slot"]
    if slot is None:
        raise RuntimeError(f"pyissue '{cfg.pyissue}' has no active slot yet.")
    return {"slot": slot, "batch_id": row[f"{slot}_metadata_id"]}


def _version_dir(slot: str, batch_id: int) -> Path:
    return ROOT / f"v_{slot}_{batch_id}"


async def _write_snapshot_files(slot: str, batch_id: int, dest: Path) -> None:
    """
    Pull the active slot from Postgres and write it as .npy files.

    Two passes on purpose: the sorted distinct cust_no fixes the array
    length, then rows stream straight into one on-disk file per pygroup.
    Collecting everything first would need ~4 GB transient memory at 300M
    rows.
    """
    t0 = time.time()
    tmp = dest.with_name(dest.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)

    conn = await asyncpg.connect(**cfg.pg, command_timeout=7200)
    try:
        ref = await conn.fetch(
            f"""SELECT pygroup_id, pygroup_name FROM {cfg.schema}.pygroup_ref_arg
                WHERE pyissue = $1 ORDER BY pygroup_id""",
            cfg.pyissue,
        )
        if not ref:
            raise RuntimeError(f"pygroup_ref_arg is empty for '{cfg.pyissue}'")
        pygroup_ids   = [int(r["pygroup_id"]) for r in ref]
        pygroup_names = [r["pygroup_name"] for r in ref]
        n_group = len(pygroup_ids)

        batch_date = await conn.fetchval(
            f"""SELECT last_update_dt FROM {cfg.schema}.pyissue_batch_metadata_arg
                WHERE metadata_id = $1""",
            batch_id,
        )

        log.info("building snapshot slot=%s batch_id=%s pygroup=%d -> %s",
                 slot, batch_id, n_group, dest.name)

        # pass 1: sorted customer list
        rows = await conn.fetch(
            f"SELECT DISTINCT cust_no FROM {cfg.schema}.{cfg.view} ORDER BY cust_no")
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

        # Direct cust_no -> row table, when the key space is dense enough.
        # Built here rather than per worker so the workers mmap one shared
        # copy instead of each holding its own.
        plan = lut_plan(cust, cust_is_int, cfg.lut_max_mb)
        if plan is None:
            lut_base = lut_span = None
            log.info("  no lookup table: key space too sparse or too wide, "
                     "keeping binary search")
        else:
            lut_base, lut_span = plan
            build_lut(cust, lut_base, lut_span, tmp / "cust_lut.npy")
            log.info("  lookup table: span %s, %.0f MB",
                     f"{lut_span:,}", lut_span * 4 / 1024 / 1024)

        # pass 2: fill one file per pygroup
        # NaN means the customer has no score for that pygroup, not zero
        cols = {}
        for pid in pygroup_ids:
            arr = np.lib.format.open_memmap(
                tmp / f"pygroup_{pid}.npy", mode="w+",
                dtype=np.float32, shape=(n_cust,))
            arr[:] = np.nan
            cols[pid] = arr

        n_rows = 0
        async with conn.transaction():
            cur = await conn.cursor(
                f"SELECT cust_no, pygroup_id, propensity "
                f"FROM {cfg.schema}.{cfg.view}")
            while True:
                batch = await cur.fetch(cfg.fetch_chunk)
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
                vals  = np.fromiter((r[2] for r in batch),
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

        # atomic rename: the version directory appears whole or not at all
        tmp.rename(dest)
        log.info("snapshot ready: %s customers x %d pygroups, %s rows, %.1fs",
                 f"{n_cust:,}", n_group, f"{n_rows:,}", time.time() - t0)
    finally:
        await conn.close()
        shutil.rmtree(tmp, ignore_errors=True)


def _cleanup_old(keep: Path) -> None:
    for d in ROOT.glob("v_*"):
        if d != keep and d.is_dir():
            shutil.rmtree(d, ignore_errors=True)


async def refresh_if_changed(force: bool = False) -> bool:
    """
    Reload when the active slot or batch_id changed.

    Only one worker may build: the flock winner does, the rest wait for the
    version directory and mmap it without re-reading Postgres.
    """
    if state.refreshing:
        return False

    try:
        conn = await asyncpg.connect(**cfg.pg, command_timeout=120)
        try:
            ctl = await _read_control(conn)
        finally:
            await conn.close()

        state.last_check = datetime.now(timezone.utc)
        cur = state.current
        if not force and cur is not None \
           and cur.slot == ctl["slot"] and cur.batch_id == ctl["batch_id"]:
            return False

        state.refreshing = True
        dest = _version_dir(ctl["slot"], ctl["batch_id"])

        if not dest.exists():
            lock = open(LOCKFILE, "w")
            try:
                got_lock = _try_lock(lock)

                if got_lock:
                    if not dest.exists():
                        await _write_snapshot_files(
                            ctl["slot"], ctl["batch_id"], dest)
                else:
                    log.info("another worker is building, waiting for %s", dest.name)
                    for _ in range(1800):
                        if dest.exists():
                            break
                        await asyncio.sleep(1)
                    if not dest.exists():
                        raise TimeoutError("timed out waiting for another worker's snapshot")
            finally:
                _unlock(lock)
                lock.close()

        fresh = Snapshot(dest)
        if cfg.warm_snapshot:
            t_warm = time.time()
            fresh.warm()
            log.info("  warmed %.0f MB in %.1fs",
                     fresh.mapped_mb(), time.time() - t_warm)
        state.current = fresh            # pointer swap, atomic under the GIL
        state.reload_count += 1
        _cleanup_old(dest)
        state.last_error = None
        log.info("snapshot active: batch_id=%s (%s customers)",
                 state.current.batch_id, f"{state.current.n_cust:,}")
        return True

    except Exception as exc:
        state.last_error = f"{type(exc).__name__}: {exc}"
        log.error("refresh failed: %s", state.last_error)
        # keep the previous snapshot - yesterday's data beats a 503
        return False
    finally:
        state.refreshing = False


async def _poller() -> None:
    while True:
        try:
            await asyncio.sleep(cfg.poll_seconds)
            await refresh_if_changed()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("poller error")


# ========================================================
#                         MODELS                         #
# ========================================================
class PropensityRequest(BaseModel):
    cust_no: List[str] = Field(
        ..., min_length=1, examples=[["00000000001", "00000000002"]],
        description="List of customer numbers.",
    )
    pygroup_id: int = Field(
        ..., ge=1, examples=[1],
        description="pygroup_id from pygroup_ref_arg. See GET /pygroups.",
    )

    @field_validator("cust_no")
    @classmethod
    def _strip(cls, v: List[str]) -> List[str]:
        out = [str(c).strip() for c in v]
        if any(not c for c in out):
            raise ValueError("cust_no must not contain empty strings")
        return out


class CustomerScore(BaseModel):
    cust_no: str
    propensity: Optional[float] = Field(
        None,
        description="null when the customer is absent from the snapshot, or "
                    "present but has no score for this pygroup. `meta.matched` "
                    "carries how many of the requested customers were found.",
    )


class ResponseMeta(BaseModel):
    pyissue: str
    pygroup_id: int
    pygroup_name: str
    batch_id: int = Field(..., description="Version of the data being served")
    batch_date: Optional[str] = None
    returned: int
    matched: int
    took_ms: float


class PropensityResponse(BaseModel):
    data: List[CustomerScore]
    meta: ResponseMeta


class PygroupItem(BaseModel):
    pygroup_id: int
    pygroup_name: str


class PygroupResponse(BaseModel):
    pyissue: str
    data: List[PygroupItem]


# ========================================================
#                          APP                           #
# ========================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("startup v%s pyissue=%s snapshot_dir=%s cpu_quota=%d",
             __version__, cfg.pyissue, ROOT, detect_cpus())
    log.info("config: %s", ", ".join(cfg.sources))
    log.info("admission: max_concurrent=%d queue_timeout=%.0fms",
             cfg.max_concurrent, cfg.queue_timeout * 1000)
    if cfg.access_log:
        # Diam-diam mahal, dan gejalanya menunjuk ke mana-mana kecuali ke
        # sini. Semua worker berbagi satu pipe stdout, jadi mereka saling
        # menahan di write() alih-alih melambat sendiri-sendiri.
        log.warning(
            "access_log is ON: one line per request through a stdout pipe "
            "shared by every worker. Measured on this service at 2500 "
            "concurrent users it capped throughput at ~1,000 rps against "
            "~16,000 with it off, and the workers look idle while it "
            "happens. Set API_ACCESS_LOG=false before measuring anything.")
    admission.start(cfg.max_concurrent)
    await refresh_if_changed(force=True)
    if state.current is None:
        # Not fatal: readiness holds traffic back and the poller retries.
        # Exiting here would crash-loop the pod when the DB is briefly down.
        log.error("initial snapshot failed to load: %s", state.last_error)
    tasks = [asyncio.create_task(_poller()),
             asyncio.create_task(_loop_lag_monitor())]
    try:
        yield
    finally:
        for t in tasks:
            t.cancel()
        for t in tasks:
            try:
                await t
            except asyncio.CancelledError:
                pass
        log.info("shutdown")


app = FastAPI(
    title=f"Propensity API - {cfg.pyissue}",
    description="Per-customer propensity score lookup for a single pygroup.",
    version=__version__,
    lifespan=lifespan,
    default_response_class=ORJSONResponse,
)


# request id + access log
# Paths that must answer even while the service is shedding load.
# Paths that must answer even while the service is shedding load.
_NO_ADMISSION = frozenset(("/health/live", "/health/ready", "/status",
                           "/docs", "/openapi.json"))
_NO_ACCESS_LOG = frozenset(("/health/live", "/health/ready"))


class RequestContext:
    """Pure ASGI middleware: request id, admission control, access log.

    Deliberately NOT written with @app.middleware("http"). That decorator
    uses BaseHTTPMiddleware, which wraps every request in an anyio memory
    stream pair. Measured on this service at payload 10, that wrapper cost
    664 us of an 844 us request - 79% of the total, against 35 us of actual
    data work. Written as raw ASGI the same logic costs almost nothing and
    per-core throughput goes from ~1,200 rps to ~5,500 rps.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        global _listen_port
        if _listen_port is None:
            server = scope.get("server")
            if server:
                _listen_port = server[1]

        rid = _header(scope, b"x-request-id") or uuid.uuid4().hex[:16]
        scope.setdefault("state", {})["request_id"] = rid
        path = scope["path"]
        t0 = time.perf_counter()
        status_code = 0

        async def send_wrapper(message):
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                message["headers"] = list(message.get("headers", [])) + [
                    (b"x-request-id", rid.encode())
                ]
            await send(message)

        try:
            if path in _NO_ADMISSION:
                await self.app(scope, receive, send_wrapper)
            elif path == "/propensity" and scope["method"] == "POST":
                async with admission.slot():
                    await _propensity_asgi(scope, receive, send_wrapper)
            else:
                async with admission.slot():
                    await self.app(scope, receive, send_wrapper)
        except ApiError as exc:
            status_code = exc.status_code
            await _send_error(send, exc, rid)

        if path not in _NO_ACCESS_LOG:
            took_ms = (time.perf_counter() - t0) * 1000
            latency.record(took_ms)
            if cfg.access_log:
                log.info("rid=%s %s %s -> %d (%.1f ms)", rid, scope["method"],
                         path, status_code, took_ms)


def _header(scope, name: bytes) -> Optional[str]:
    for k, v in scope["headers"]:
        if k == name:
            return v.decode("latin-1")
    return None


async def _send_error(send, exc: "ApiError", rid: str) -> None:
    """Emit an error response without going through the app."""
    body = orjson.dumps({
        "error": {"code": exc.code, "message": exc.message,
                  "details": exc.details},
        "request_id": rid,
    })
    headers = [(b"content-type", b"application/json"),
               (b"content-length", str(len(body)).encode()),
               (b"x-request-id", rid.encode())]
    for k, v in (exc.headers or {}).items():
        headers.append((k.encode(), str(v).encode()))
    await send({"type": "http.response.start",
                "status": exc.status_code, "headers": headers})
    await send({"type": "http.response.body", "body": body})


app.add_middleware(RequestContext)


# error handlers: one response shape for everything
def _error_body(request: Request, code: str, message: str,
                details: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {
        "error": {"code": code, "message": message, "details": details or {}},
        "request_id": getattr(request.state, "request_id", None),
    }


@app.exception_handler(ApiError)
async def _api_error(request: Request, exc: ApiError):
    return ORJSONResponse(
        _error_body(request, exc.code, exc.message, exc.details),
        status_code=exc.status_code,
        headers=exc.headers,
    )


@app.exception_handler(HTTPException)
async def _http_error(request: Request, exc: HTTPException):
    return ORJSONResponse(
        _error_body(request, "HTTP_ERROR", str(exc.detail)),
        status_code=exc.status_code,
    )


@app.exception_handler(RequestValidationError)
async def _validation_error(request: Request, exc: RequestValidationError):
    return ORJSONResponse(
        _error_body(request, "VALIDATION_ERROR", "Invalid request body.",
                    {"errors": json.loads(json.dumps(exc.errors(), default=str))}),
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
    )


@app.exception_handler(Exception)
async def _unhandled(request: Request, exc: Exception):
    # Internal detail is never leaked to the client; correlate via request_id.
    rid = getattr(request.state, "request_id", None)
    log.exception("unhandled error rid=%s %s %s",
                  rid, request.method, request.url.path)
    return ORJSONResponse(
        _error_body(request, "INTERNAL_ERROR", "An internal error occurred."),
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )


class Admission:
    """Bounded concurrency with fast shedding.

    A semaphore does not raise throughput: the work is CPU bound either way.
    What it buys is a bounded queue. Past the limit a request is rejected in
    milliseconds with 503 and Retry-After instead of sitting in an unbounded
    asyncio queue until the client gives up, which is what turns overload
    into a wall of timeouts.

    This MUST be acquired in middleware, not inside the endpoint. The handler
    contains no await points, so once its task is scheduled it runs straight
    through and releases before any other task can enter - a semaphore taken
    there never fills and never sheds. The queue actually forms earlier, while
    tasks wait on `await call_next`, which is where this belongs.
    """

    def __init__(self) -> None:
        self.sem: Optional[asyncio.Semaphore] = None
        self.inflight = 0
        self.peak = 0
        self.shed = 0
        self.waited_ms = 0.0
        self.served = 0

    def start(self, limit: int) -> None:
        # Created inside the running loop so it binds to the right one.
        self.sem = asyncio.Semaphore(limit)

    @asynccontextmanager
    async def slot(self):
        assert self.sem is not None, "Admission.start() was never called"
        t0 = time.perf_counter()
        try:
            if not self.sem.locked():
                # Capacity is free. acquire() cannot suspend here - there is
                # no await between the check and the call, so nothing else can
                # take the slot first - and skipping wait_for saves a Task and
                # a timer handle on every request. Under normal load this is
                # the branch that always runs; the queue only forms in
                # overload, which is where paying for the timeout belongs.
                await self.sem.acquire()
            else:
                await asyncio.wait_for(self.sem.acquire(),
                                       timeout=cfg.queue_timeout)
        except asyncio.TimeoutError:
            self.shed += 1
            raise ApiError(
                status.HTTP_503_SERVICE_UNAVAILABLE, "SERVER_BUSY",
                "Server is at capacity; retry shortly.",
                {"max_concurrent": cfg.max_concurrent,
                 "waited_ms": round(cfg.queue_timeout * 1000)},
                headers={"Retry-After": "1"},
            )
        self.waited_ms += (time.perf_counter() - t0) * 1000
        self.inflight += 1
        self.peak = max(self.peak, self.inflight)
        try:
            yield
        finally:
            self.inflight -= 1
            self.served += 1
            self.sem.release()

    def stats(self) -> Dict[str, Any]:
        return {
            "limit": cfg.max_concurrent,
            "queue_timeout_ms": round(cfg.queue_timeout * 1000),
            "inflight": self.inflight,
            "peak_inflight": self.peak,
            "served": self.served,
            "shed": self.shed,
            "avg_queue_wait_ms": round(self.waited_ms / self.served, 2)
                                 if self.served else 0.0,
        }


admission = Admission()


class Latency:
    """Histogram of time spent inside the service, in 0.1 ms buckets.

    A load generator reports round-trip time, which also contains its own
    scheduling delay - and on a single machine the generator is usually what
    saturates first, so its numbers drift upward while the service is still
    idle. This measures only what the service itself spent, which is the half
    of the picture a client cannot see.

    Counts are per worker process; each of them serves roughly an equal share.
    """

    __slots__ = ("buckets", "count", "over")

    _PER_MS  = 10       # bucket resolution
    _MAX_MS  = 1000     # anything slower lands in `over`

    def __init__(self) -> None:
        self.buckets = [0] * (self._MAX_MS * self._PER_MS)
        self.count = 0
        self.over = 0

    def record(self, ms: float) -> None:
        i = int(ms * self._PER_MS)
        if i >= len(self.buckets):
            self.over += 1
            return
        self.buckets[i] += 1
        self.count += 1

    def stats(self) -> Dict[str, Any]:
        total = self.count + self.over
        out: Dict[str, Any] = {"count": total, "over_1s": self.over}
        if not total:
            return out
        wanted = [(q, total * q / 100.0) for q in (50.0, 95.0, 99.0, 99.9)]
        cum = 0
        w = 0
        for i, c in enumerate(self.buckets):
            if not c:
                continue
            cum += c
            while w < len(wanted) and cum >= wanted[w][1]:
                out[f"p{wanted[w][0]:g}_ms"] = round(i / self._PER_MS, 1)
                w += 1
            if w == len(wanted):
                break
        # Percentiles past the last bucket fall in the overflow tail.
        for q, _ in wanted[w:]:
            out[f"p{q:g}_ms"] = None
        return out


latency = Latency()


class LoopLag:
    """How late the event loop runs a timer that was already due.

    The latency histogram above starts when a request reaches the ASGI app,
    so it cannot see a request that is still queued in the kernel waiting for
    a worker to call accept(). That gap is what makes a saturated service
    report sub-millisecond latency while clients wait seconds.

    A task that sleeps for a fixed interval and measures its overshoot fills
    the gap: the loop can only be late if the worker is busy elsewhere or
    blocked - in a page fault on the snapshot, for instance. Lag near zero
    while clients see seconds proves the wait is happening before this
    process, not inside it.
    """

    __slots__ = ("max_ms", "total_ms", "n")

    INTERVAL = 0.1

    def __init__(self) -> None:
        self.max_ms = 0.0
        self.total_ms = 0.0
        self.n = 0

    def record(self, ms: float) -> None:
        if ms > self.max_ms:
            self.max_ms = ms
        self.total_ms += ms
        self.n += 1

    def stats(self) -> Dict[str, Any]:
        return {
            "avg_ms": round(self.total_ms / self.n, 2) if self.n else 0.0,
            "max_ms": round(self.max_ms, 1),
            "samples": self.n,
            # Raw totals so a caller sampling twice can work out the average
            # over its own window. The cumulative average above cannot tell
            # one bad stall at startup from a loop that is late all the time.
            "total_ms": round(self.total_ms, 1),
        }


loop_lag = LoopLag()


async def _loop_lag_monitor() -> None:
    while True:
        t0 = time.perf_counter()
        await asyncio.sleep(LoopLag.INTERVAL)
        late = (time.perf_counter() - t0 - LoopLag.INTERVAL) * 1000
        if late > 0:
            loop_lag.record(late)


# Learned from the first request; uvicorn reports it in the ASGI scope.
_listen_port: Optional[int] = None


def _accept_queue() -> Optional[int]:
    """Connections the kernel holds that no worker has accepted yet.

    A connection sitting here has not reached the application, so it counts in
    neither the latency histogram nor admission control - the wait is real but
    every in-process number still looks healthy.

    This counts connection setup, not requests. Clients that keep connections
    alive are accepted once and then queue inside the socket buffers instead,
    where the kernel does not expose a depth; on that traffic shape watch
    event_loop lag rather than this. It rises when clients reconnect per
    request or arrive faster than accept() can drain them.

    For a socket in LISTEN state the kernel puts sk_ack_backlog in rx_queue.
    tx_queue is not the configured backlog - it reads 0 on a listening socket,
    so the limit is whatever uvicorn was started with (--backlog).
    """
    if _listen_port is None:
        return None
    want = f"{_listen_port:04X}"
    for path in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            lines = Path(path).read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            f = line.split()
            if len(f) < 5 or f[3] != "0A":          # 0A = TCP_LISTEN
                continue
            if f[1].rsplit(":", 1)[-1].upper() != want:
                continue
            return int(f[4].split(":")[1], 16)
    return None


def _snake(name: str) -> str:
    """TCPBacklogDrop -> tcp_backlog_drop, not t_c_p_backlog_drop.

    A run of capitals is one word; the boundary is where the case turns.
    """
    out = []
    for i, c in enumerate(name):
        if (c.isupper() and i
                and (name[i - 1].islower()
                     or (i + 1 < len(name) and name[i + 1].islower()))):
            out.append("_")
        out.append(c.lower())
    return "".join(out)


def _net_counters() -> Dict[str, Any]:
    """TCP counters for this network namespace.

    A request whose packet is dropped waits for the retransmit timer - one
    second on the first try, doubling after - and this process never learns
    it existed. That is how a handler measured in microseconds turns into a
    client-side average above a second, and no other metric here can see it:
    the request is not slow, it has not arrived.

    listen_overflows and listen_drops rise when the accept queue is full,
    which is the usual cause and is capped by min(uvicorn --backlog,
    net.core.somaxconn). retrans_segs rises for loss anywhere on the path -
    a full conntrack table on a bridge network, for instance.

    All three are cumulative since the namespace started, so read them
    before and after a load test and compare the difference.
    """
    want = {
        "Tcp": ("RetransSegs", "PassiveOpens", "AttemptFails"),
        "TcpExt": (
            # Antrean accept meluap.
            "ListenOverflows", "ListenDrops",
            # Antrean SYN meluap. Kalau syncookies aktif kernel tidak
            # membuang koneksinya, ia menerbitkan cookie - dan koneksi yang
            # terbentuk lewat cookie kehilangan window scaling serta SACK
            # SEUMUR HIDUPNYA. Itu sebabnya throughput bisa runtuh tepat saat
            # koneksi mencapai target lalu tidak pernah pulih: yang rusak
            # bukan kondisi sesaat, melainkan koneksinya sendiri.
            "SyncookiesSent", "SyncookiesRecv", "SyncookiesFailed",
            "TCPReqQFullDoCookies", "TCPReqQFullDrop",
            # Paket dibuang di backlog per-CPU sebelum sampai socket.
            "TCPBacklogDrop",
            # Kernel kehabisan memori socket dan mulai memangkas buffer.
            "TCPMemoryPressures", "PruneCalled", "RcvPruned",
            # Retransmit yang berujung timeout - inilah yang membayar RTO
            # satu detik, dan tidak terlihat di RetransSegs sisi ini kalau
            # yang hilang adalah paket request.
            "TCPTimeouts", "TCPLostRetransmit", "TCPSynRetrans",
        ),
    }
    out: Dict[str, Any] = {}
    for path in ("/proc/net/snmp", "/proc/net/netstat"):
        try:
            lines = Path(path).read_text().splitlines()
        except OSError:
            continue
        # The file alternates a header row and a values row per protocol.
        for head_line, val_line in zip(lines[::2], lines[1::2]):
            head = head_line.split()
            vals = val_line.split()
            if not head or len(head) != len(vals):
                continue
            proto = head[0].rstrip(":")
            for name in want.get(proto, ()):
                if name in head:
                    try:
                        out[_snake(name)] = int(vals[head.index(name)])
                    except ValueError:
                        pass
    try:
        out["somaxconn"] = int(
            Path("/proc/sys/net/core/somaxconn").read_text().strip())
    except (OSError, ValueError):
        pass
    return out


def _proc_self() -> Dict[str, Any]:
    """CPU actually burned and pages faulted in, for this worker.

    cpu_seconds far below wall-clock while requests are slow means the worker
    is waiting, not computing. A climbing major_faults is what that wait
    usually turns out to be: the snapshot being read from disk one page at a
    time because it never got warmed or does not stay in the page cache.
    """
    out: Dict[str, Any] = {}
    try:
        raw = Path("/proc/self/stat").read_text()
        # comm is parenthesised and may contain spaces; everything after the
        # last ')' is field 3 onward.
        f = raw[raw.rindex(")") + 2:].split()
        ticks = os.sysconf("SC_CLK_TCK")
        out["minor_faults"] = int(f[7])
        out["major_faults"] = int(f[9])
        out["cpu_seconds"] = round((int(f[11]) + int(f[12])) / ticks, 1)
        out["threads"] = int(f[17])
    except Exception:
        pass
    try:
        rss_pages = int(Path("/proc/self/statm").read_text().split()[1])
        out["rss_mb"] = round(rss_pages * os.sysconf("SC_PAGE_SIZE")
                              / 1024 / 1024, 1)
    except Exception:
        pass
    return out


def _require_snapshot() -> Snapshot:
    if state.current is None:
        raise ApiError(
            status.HTTP_503_SERVICE_UNAVAILABLE, "SNAPSHOT_NOT_READY",
            "Data is not ready to be served.",
            {"reason": state.last_error or "snapshot is loading"},
        )
    return state.current


# ========================================================
#                       ENDPOINTS                        #
# ========================================================
def _propensity_payload(cust_no: List[str], pygroup_id: int) -> Dict[str, Any]:
    """The lookup itself, independent of how the request was parsed."""
    t0 = time.perf_counter()
    snap = _require_snapshot()

    if len(cust_no) > cfg.max_items:
        raise ApiError(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "TOO_MANY_ITEMS",
            f"Number of cust_no exceeds the limit of {cfg.max_items}.",
            {"received": len(cust_no), "limit": cfg.max_items},
        )

    column = snap.columns.get(pygroup_id)
    if column is None:
        raise ApiError(
            status.HTTP_404_NOT_FOUND, "PYGROUP_NOT_FOUND",
            f"pygroup_id {pygroup_id} is not known for pyissue "
            f"'{cfg.pyissue}'.",
            {"available": [
                {"pygroup_id": i, "pygroup_name": n}
                for i, n in zip(snap.pygroup_ids, snap.pygroup_names)
            ]},
        )

    idx = snap.row_index(cust_no)
    hit = idx >= 0

    # A single 1-D gather at C level, not a Python loop per customer.
    vals = np.asarray(column[np.where(hit, idx, 0)], dtype=np.float32)
    vals[~hit] = np.nan

    # Widen to float64 before rounding: np.round on float32 yields
    # 0.511821985244751 as a Python float and doubles the payload.
    scores = np.round(vals.astype(np.float64), 6).tolist()

    # `found` is not carried: a null propensity already says the score is not
    # available, and at 10k customers the extra key is a tenth of the payload.
    data = [
        {"cust_no": c, "propensity": None if s != s else s}   # s != s -> NaN
        for c, s in zip(cust_no, scores)
    ]

    return {
        "data": data,
        "meta": {
            "pyissue":      cfg.pyissue,
            "pygroup_id":   pygroup_id,
            "pygroup_name": snap.name_of_id[pygroup_id],
            "batch_id":     snap.batch_id,
            "batch_date":   snap.batch_date,
            "returned":     len(data),
            "matched":      int(hit.sum()),
            "took_ms":      round((time.perf_counter() - t0) * 1000, 2),
        },
    }


# ========================================================
#                   /propensity FAST PATH                #
# ========================================================
# The route below documents the contract and is what /docs renders, but the
# hot path never enters it. Measured at payload 10, the lookup is ~80 us
# while FastAPI's routing, dependency solving, and pydantic validation of the
# body add roughly 0.9 ms on top of it. At a 4-core budget that overhead, not
# the data work, is what sets the throughput ceiling, so POST /propensity is
# answered at ASGI level in RequestContext instead.
#
# Both paths call _propensity_payload, so there is exactly one implementation
# of the lookup; only the parsing differs.

def _invalid(detail: str) -> ApiError:
    return ApiError(status.HTTP_422_UNPROCESSABLE_ENTITY, "VALIDATION_ERROR",
                    "Invalid request body.", {"errors": [detail]})


async def _read_body(receive) -> bytes:
    chunks: List[bytes] = []
    while True:
        msg = await receive()
        if msg["type"] != "http.request":
            break
        chunk = msg.get("body", b"")
        if chunk:
            chunks.append(chunk)
        if not msg.get("more_body", False):
            break
    if not chunks:
        return b""
    return chunks[0] if len(chunks) == 1 else b"".join(chunks)


def _parse_body(raw: bytes) -> tuple:
    """Apply PropensityRequest's rules without building the model.

    These checks must stay in step with PropensityRequest above, which
    remains the published contract.
    """
    try:
        body = orjson.loads(raw)
    except orjson.JSONDecodeError:
        raise _invalid("Body is not valid JSON.")
    if not isinstance(body, dict):
        raise _invalid("Body must be a JSON object.")

    cust_no = body.get("cust_no")
    if not isinstance(cust_no, list) or not cust_no:
        raise _invalid("cust_no must be a non-empty list of strings.")
    out: List[str] = []
    for c in cust_no:
        # pydantic v2 does not coerce numbers to str in lax mode, so neither
        # does this: a numeric cust_no is a client bug worth reporting.
        if not isinstance(c, str):
            raise _invalid("cust_no must contain strings only.")
        c = c.strip()
        if not c:
            raise _invalid("cust_no must not contain empty strings")
        out.append(c)

    pygroup_id = body.get("pygroup_id")
    # bool is a subclass of int; True is not a pygroup_id.
    if isinstance(pygroup_id, bool) or not isinstance(pygroup_id, int):
        raise _invalid("pygroup_id must be an integer.")
    if pygroup_id < 1:
        raise _invalid("pygroup_id must be greater than or equal to 1.")

    return out, pygroup_id


async def _propensity_asgi(scope, receive, send) -> None:
    cust_no, pygroup_id = _parse_body(await _read_body(receive))
    body = orjson.dumps(_propensity_payload(cust_no, pygroup_id))
    await send({
        "type": "http.response.start",
        "status": 200,
        "headers": [(b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode())],
    })
    await send({"type": "http.response.body", "body": body})


@app.post("/propensity", response_model=PropensityResponse, tags=["propensity"])
async def get_propensity(req: PropensityRequest, request: Request):
    """
    Fetch one pygroup's score for a set of customers.

    `data` follows request order, one row per requested customer. A null
    `propensity` means no score is available for that customer; `meta.matched`
    reports how many were found.
    """
    return ORJSONResponse(_propensity_payload(req.cust_no, req.pygroup_id))



@app.get("/pygroups", response_model=PygroupResponse, tags=["propensity"])
async def list_pygroups():
    """List the pygroup_id values available for this pyissue."""
    snap = _require_snapshot()
    return ORJSONResponse({
        "pyissue": cfg.pyissue,
        "data": [
            {"pygroup_id": i, "pygroup_name": n}
            for i, n in zip(snap.pygroup_ids, snap.pygroup_names)
        ],
    })


@app.get("/health/live", tags=["ops"])
async def liveness():
    """Process is alive. Always 200 while the event loop responds."""
    return {"status": "alive", "version": __version__}


@app.get("/health/ready", tags=["ops"])
async def readiness():
    """
    Returns 503 until a snapshot is loaded, so the load balancer skips
    pods that cannot serve yet.
    """
    if state.current is None:
        raise ApiError(
            status.HTTP_503_SERVICE_UNAVAILABLE, "SNAPSHOT_NOT_READY",
            "Snapshot has not been loaded.",
            {"reason": state.last_error or "loading"},
        )
    return {"status": "ready", "batch_id": state.current.batch_id}


@app.get("/status", tags=["ops"])
async def service_status():
    """Snapshot and process detail, for monitoring and troubleshooting."""
    s = state.current
    base: Dict[str, Any] = {
        "version":       __version__,
        "pyissue":       cfg.pyissue,
        "pid":           os.getpid(),
        "cpu_quota":     detect_cpus(),
        "max_items":     cfg.max_items,
        "poll_seconds":  cfg.poll_seconds,
        # Ditampilkan karena menyalakannya memangkas throughput belasan kali
        # lipat tanpa membuat satu pun metrik lain terlihat salah. Kalau ini
        # true saat mengukur, angkanya tidak berarti apa-apa.
        "access_log":    cfg.access_log,
        "config":        list(cfg.sources),
        "snapshot_dir":  str(ROOT),
        "admission":     admission.stats(),
        "latency":       latency.stats(),
        # These three answer "is this worker the bottleneck?" without a
        # profiler. See README.md, BAGIAN 4.
        "event_loop":    loop_lag.stats(),
        "accept_queue":  _accept_queue(),
        "process":       _proc_self(),
        "net":           _net_counters(),
        "refreshing":    state.refreshing,
        "reload_count":  state.reload_count,
        "last_check":    state.last_check.isoformat() if state.last_check else None,
        "last_error":    state.last_error,
    }
    if s is None:
        base["snapshot"] = None
        return base
    base["snapshot"] = {
        "batch_id":    s.batch_id,
        "batch_date":  s.batch_date,
        "source_slot": s.slot,          # ping-pong internal detail
        "n_cust":      s.n_cust,
        "n_pygroup":   len(s.pygroup_ids),
        "n_rows":      s.n_rows,
        "mapped_mb":   round(s.mapped_mb(), 1),
        # "lut" means each customer costs one memory load; "binary_search"
        # means log2(n_cust) of them. See api_conf.yaml: lut_max_mb.
        "lookup":      "lut" if s.lut is not None else "binary_search",
        "lut_mb":      round(s.lut.nbytes / 1024 / 1024, 1)
                       if s.lut is not None else None,
        "loaded_at":   s.loaded_at.isoformat(),
        "age_seconds": round(
            (datetime.now(timezone.utc) - s.loaded_at).total_seconds()),
    }
    return base


@app.post("/admin/refresh", tags=["ops"])
async def admin_refresh(force: bool = False):
    """
    Check for changes now instead of waiting for the next poll.
    `force=true` rebuilds even when batch_id is unchanged.
    """
    reloaded = await refresh_if_changed(force=force)
    if state.current is None:
        raise ApiError(
            status.HTTP_503_SERVICE_UNAVAILABLE, "SNAPSHOT_NOT_READY",
            "Refresh ran but no snapshot is available.",
            {"reason": state.last_error},
        )
    return {
        "reloaded":   reloaded,
        "batch_id":   state.current.batch_id,
        "last_error": state.last_error,
    }
