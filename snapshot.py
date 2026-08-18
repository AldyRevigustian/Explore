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
_VERSION_RE = re.compile(r"^v_(?P<slot>.+)_(?P<stamp>\d{14})$")

# int() is unbounded but the key column is int64.
_I64_MIN = -(2 ** 63)
_I64_MAX = 2 ** 63 - 1

# Below this, sorting the keys costs more than the cache misses it avoids.
_SORT_MIN = 128


def _servable(path: Path) -> bool:
    """meta.json is written last, so both present means the build finished."""
    return (path / "meta.json").is_file() and (path / "cust.npy").is_file()


def version_name(slot: str, stamp: str) -> str:
    # The stamp is the batch's last_update_dt: metadata_id is fixed per slot
    # now, so it cannot tell one load from the next.
    return f"v_{slot}_{stamp}"


def parse_version(name: str) -> Optional[Dict[str, Any]]:
    m = _VERSION_RE.match(name)
    if not m:
        return None
    return {"slot": m.group("slot"), "stamp": m.group("stamp")}


def list_versions(root: Path) -> List[Dict[str, Any]]:
    """Version directories that finished building."""
    out = []
    for d in root.glob("v_*"):
        if not d.is_dir() or not _servable(d):
            continue
        info = parse_version(d.name)
        if info:
            info["path"] = d
            out.append(info)
    return sorted(out, key=lambda v: (v["slot"], v["stamp"]))


def read_current(root: Path) -> Optional[Dict[str, Any]]:
    """The version the fetcher says to serve, or None if unusable."""
    try:
        data = json.loads((root / CURRENT).read_text())
    except (OSError, ValueError):
        return None
    name = data.get("version")
    if not name or not _servable(root / name):
        return None
    data["path"] = root / name
    return data


def write_current(root: Path, slot: str, stamp: str) -> None:
    """Point at a version; renamed in so readers never see a partial file."""
    tmp = root / (CURRENT + ".tmp")
    tmp.write_text(json.dumps({
        "version": version_name(slot, stamp),
        "slot": slot,
        "stamp": stamp,
        "written_at": datetime.now(timezone.utc).isoformat(),
    }))
    os.replace(tmp, root / CURRENT)


class Snapshot:
    """Read-only snapshot mapped from .npy files."""

    __slots__ = ("columns", "pygroup_ids", "pygroup_names", "name_of_id",
                 "slot", "batch_id", "batch_date", "loaded_at", "n_rows",
                 "n_cust", "path", "cust")

    def __init__(self, path: Path):
        meta = json.loads((path / "meta.json").read_text())
        self.path          = path
        self.slot          = meta["slot"]
        self.batch_id      = meta["batch_id"]
        self.batch_date    = meta.get("batch_date")
        self.n_rows        = meta["n_rows"]
        self.n_cust        = meta["n_cust"]
        self.loaded_at     = datetime.now(timezone.utc)
        self.pygroup_ids   = meta["pygroup_ids"]
        self.pygroup_names = meta["pygroup_names"]
        self.name_of_id    = dict(zip(self.pygroup_ids, self.pygroup_names))
        # mmap_mode='r' -> pages are shared between workers, never copied.
        self.cust = np.load(path / "cust.npy", mmap_mode="r")
        # One file per pygroup, so a request's pages are packed not strided.
        self.columns = {
            pid: np.load(path / f"pygroup_{pid}.npy", mmap_mode="r")
            for pid in self.pygroup_ids
        }

    def warm(self) -> None:
        """Fault every page in so the first requests do not pay for it."""
        for arr in [self.cust] + list(self.columns.values()):
            # One element per page: a fixed 4096 would skip pages on int64.
            step = max(1, 4096 // arr.itemsize)
            float(np.asarray(arr[::step]).sum())

    def mapped_mb(self) -> float:
        """Bytes mapped; resident memory is only what has been touched."""
        total = self.cust.nbytes
        total += sum(c.nbytes for c in self.columns.values())
        return total / 1024 / 1024

    def row_index(self, cust_list: List[str]) -> np.ndarray:
        """Row index for each cust_no, or -1 when absent."""
        keys: List[int] = []
        for c in cust_list:
            try:
                v = int(c)
            except (ValueError, TypeError):
                v = _I64_MIN
            # Out of range keys are treated as absent, not as an error.
            keys.append(v if _I64_MIN <= v <= _I64_MAX else _I64_MIN)
        arr = np.asarray(keys, dtype=np.int64)

        if self.n_cust == 0:
            return np.full(len(arr), -1, dtype=np.int64)
        idx = self._search(arr)
        idx = np.clip(idx, 0, self.n_cust - 1)
        # searchsorted gives an insertion point, so the hit must be checked.
        return np.where(np.asarray(self.cust)[idx] == arr, idx, -1)

    def _search(self, keys: np.ndarray) -> np.ndarray:
        """searchsorted, with the keys pre-sorted once the batch is large."""
        if len(keys) < _SORT_MIN:
            return np.searchsorted(self.cust, keys)
        # Ascending order lets the cache serve what the previous key pulled.
        order = np.argsort(keys)
        idx = np.empty(len(keys), dtype=np.int64)
        idx[order] = np.searchsorted(self.cust, keys[order])
        return idx
