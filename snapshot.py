"""Snapshot format shared by the fetcher and the API."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

CURRENT = "current.json"
_VERSION_RE = re.compile(r"^v_(?P<slot>.+)_(?P<batch>\d+)$")

# Below this many keys, sorting costs more than the cache misses it avoids.
_SORT_MIN = 128

# int() is unbounded but the key column is int64.
_I64_MIN = -(2 ** 63)
_I64_MAX = 2 ** 63 - 1


def version_name(slot: str, batch_id: int) -> str:
    return f"v_{slot}_{batch_id}"


def parse_version(name: str) -> Optional[Dict[str, Any]]:
    m = _VERSION_RE.match(name)
    if not m:
        return None
    return {"slot": m.group("slot"), "batch_id": int(m.group("batch"))}


def list_versions(root: Path) -> List[Dict[str, Any]]:
    """Version directories that finished building."""
    out = []
    for d in root.glob("v_*"):
        if not d.is_dir() or not (d / "meta.json").is_file():
            continue
        info = parse_version(d.name)
        if info:
            info["path"] = d
            out.append(info)
    return sorted(out, key=lambda v: (v["slot"], v["batch_id"]))


def read_current(root: Path) -> Optional[Dict[str, Any]]:
    """The version the fetcher says to serve, or None if unusable."""
    try:
        data = json.loads((root / CURRENT).read_text())
    except (OSError, ValueError):
        return None
    name = data.get("version")
    if not name or not (root / name / "meta.json").is_file():
        return None
    data["path"] = root / name
    return data


def write_current(root: Path, slot: str, batch_id: int) -> None:
    """Point at a version; renamed in so readers never see a partial file."""
    tmp = root / (CURRENT + ".tmp")
    tmp.write_text(json.dumps({
        "version": version_name(slot, batch_id),
        "slot": slot,
        "batch_id": batch_id,
        "written_at": datetime.now(timezone.utc).isoformat(),
    }))
    os.replace(tmp, root / CURRENT)


def lut_plan(cust: np.ndarray, cust_is_int: bool,
             max_mb: float) -> Optional[tuple]:
    """(base, span) for a cust_no -> row table, or None when it will not fit."""
    n = len(cust)
    if not cust_is_int or n == 0:
        return None
    # Row numbers are stored as int32.
    if n > np.iinfo(np.int32).max:
        return None
    base = int(cust[0])
    span = int(cust[-1]) - base + 1
    if span < n:
        return None
    # 4 bytes per key in the range: 40 MB for 1..10M, 400 GB if scattered.
    if span * 4 / 1024 / 1024 > max_mb:
        return None
    return base, span


def build_lut(cust: np.ndarray, base: int, span: int, path: Path) -> None:
    """Write the table, -1 where no customer holds that key."""
    lut = np.lib.format.open_memmap(path, mode="w+", dtype=np.int32,
                                    shape=(span,))
    lut[:] = -1
    # Chunked: `cust - base` whole would be another 80 MB copy at 10M.
    step = 4_000_000
    n = len(cust)
    for i in range(0, n, step):
        j = min(i + step, n)
        lut[np.asarray(cust[i:j], dtype=np.int64) - base] = \
            np.arange(i, j, dtype=np.int32)
    lut.flush()
    del lut


class Snapshot:
    """Read-only snapshot mapped from .npy files."""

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
        # mmap_mode='r' -> pages are shared between workers, never copied.
        self.cust = np.load(
            path / "cust.npy",
            mmap_mode="r" if meta["cust_is_int"] else None,
            allow_pickle=not meta["cust_is_int"],
        )
        # One file per pygroup: a request touches one of them, so its pages
        # are packed instead of strided across every pygroup.
        self.columns = {
            pid: np.load(path / f"pygroup_{pid}.npy", mmap_mode="r")
            for pid in self.pygroup_ids
        }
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
        """Fault every page in so the first requests do not pay for it."""
        arrays = list(self.columns.values())
        if self.lut is not None:
            arrays.append(self.lut)
        if self.cust_is_int:
            # .sum() on an object array would concatenate every cust_no.
            arrays.append(self.cust)
        for arr in arrays:
            # One element per page, from the dtype: a fixed 4096 would step
            # 32 KiB through int64 and leave seven pages in eight cold.
            step = max(1, 4096 // arr.itemsize)
            float(np.asarray(arr[::step]).sum())

    def mapped_mb(self) -> float:
        """Bytes mapped; resident memory is only what has been touched."""
        total = self.cust.nbytes + sum(c.nbytes for c in self.columns.values())
        if self.lut is not None:
            total += self.lut.nbytes
        return total / 1024 / 1024

    def row_index(self, cust_list: List[str]) -> np.ndarray:
        """Row index for each cust_no, or -1 when absent."""
        if len(self.cust) == 0:
            return np.full(len(cust_list), -1, dtype=np.int64)

        if self.cust_is_int:
            # Build a list and convert once; per-element numpy assignment in
            # a Python loop is far slower.
            tmp: List[int] = []
            for c in cust_list:
                try:
                    v = int(c)
                except (ValueError, TypeError):
                    v = -1
                # -1 is the miss sentinel; cust_no is a digit string.
                tmp.append(v if _I64_MIN <= v <= _I64_MAX else -1)
            keys = np.asarray(tmp, dtype=np.int64)

            if self.lut is not None:
                off = keys - self.lut_base
                # Masked before the gather, or an out-of-range key would pick
                # up another row's score.
                valid = (off >= 0) & (off < self.lut_span)
                rows = np.asarray(self.lut)[np.where(valid, off, 0)]
                return np.where(valid, rows, -1)
        else:
            keys = np.asarray([str(c) for c in cust_list], dtype=object)

        idx = self._search(keys)
        idx = np.clip(idx, 0, len(self.cust) - 1)
        # searchsorted returns an insertion point, so the hit must be checked.
        ok = np.asarray(self.cust)[idx] == keys
        return np.where(ok, idx, -1)

    def _search(self, keys: np.ndarray) -> np.ndarray:
        """searchsorted, with the keys pre-sorted once the batch is large."""
        if len(keys) < _SORT_MIN:
            return np.searchsorted(self.cust, keys)
        # Ascending order makes consecutive lookups descend through the same
        # upper nodes, so the cache serves what the previous key pulled in.
        order = np.argsort(keys)
        idx = np.empty(len(keys), dtype=np.int64)
        idx[order] = np.searchsorted(self.cust, keys[order])
        return idx
