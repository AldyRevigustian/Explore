"""YAML configuration readers. See README.md.

    configs/pg_db_conf.yaml    database connection   -> load_db_config()
    configs/api_conf.yaml      API + fetcher         -> load_api_config()
    configs/loader_conf.yaml   loader settings       -> load_loader_config()
"""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

# Set by serve.py in each worker process before the app is imported, so a
# worker can name its log file without an environment variable.
WORKER = ""

# Working directory first, then the CDSW project config directory.
SEARCH_DIRS = [Path("configs"), Path("/home/cdsw/configs")]

DB_KEYS = ["host", "port", "user", "password", "database", "schema"]

API_KEYS = ["pyissue", "view_pattern", "poll_seconds", "max_items",
            "max_concurrent", "queue_timeout_ms",
            "snapshot_dir", "warm_snapshot",
            "log_level", "access_log"]

# Keys added after the first release; an api_conf.yaml living outside this
# repo will not have them, and refusing to start over a tuning knob is worse
# than running with its default.
API_DEFAULTS = {"lut_max_mb": 512, "log_dir": "", "watch_seconds": 2.0,
                "keep_per_slot": 1, "host": "0.0.0.0", "port": 8000,
                "workers": 0, "backlog": 4096, "keep_alive_seconds": 30,
                "copy_parallel_workers": 4}

LOADER_KEYS = ["view_pattern", "n_processes", "chunks_per_process",
               "batch_size", "unlogged_slots", "index_cols",
               "maintenance_work_mem", "lock_timeout", "swap_retries", "verbose"]

LOADER_DEFAULTS = {"sample_rows": 5000000}


def _resolve(filename: str, path: Optional[str]) -> Path:
    if path:
        p = Path(path)
        if not p.is_file():
            raise FileNotFoundError(f"Config file not found: {p}")
        return p
    for d in SEARCH_DIRS:
        p = d / filename
        if p.is_file():
            return p
    raise FileNotFoundError(
        f"{filename} not found in "
        + " or ".join(str(d) for d in SEARCH_DIRS)
    )


def _load(filename: str, path: Optional[str], required: List[str],
          defaults: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    p = _resolve(filename, path)
    with open(p) as f:
        data = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        raise TypeError(f"{p} must contain a mapping at the top level")

    missing = [k for k in required if k not in data]
    if missing:
        raise KeyError(f"{p} is missing: {', '.join(missing)}")

    for key, value in (defaults or {}).items():
        data.setdefault(key, value)

    data["_path"] = str(p)
    return data


def load_db_config(path: Optional[str] = None) -> Dict[str, Any]:
    """Database settings, including the password."""
    return _load("pg_db_conf.yaml", path, DB_KEYS)


def load_api_config(path: Optional[str] = None) -> Dict[str, Any]:
    """API and fetcher settings."""
    return _load("api_conf.yaml", path, API_KEYS, API_DEFAULTS)


def load_loader_config(path: Optional[str] = None) -> Dict[str, Any]:
    """Loader settings."""
    cfg = _load("loader_conf.yaml", path, LOADER_KEYS, LOADER_DEFAULTS)
    cfg["index_cols"] = tuple(cfg["index_cols"])
    return cfg


def pg_connect_kwargs(db: Dict[str, Any]) -> Dict[str, Any]:
    """asyncpg connection kwargs, without the schema or bookkeeping keys."""
    return {k: db[k] for k in ("host", "port", "user", "password", "database")}


def _next_midnight() -> float:
    tomorrow = datetime.now() + timedelta(days=1)
    return tomorrow.replace(hour=0, minute=0, second=0,
                            microsecond=0).timestamp()


class DailyFileHandler(logging.FileHandler):
    """One file per worker per day: <YYYYMMDD>_<worker>.log."""

    def __init__(self, directory: Path, worker: str,
                 buffered: bool = False) -> None:
        self._dir = Path(directory)
        self._worker = worker
        self._buffered = buffered
        self._rolls_at = 0.0
        # delay=True: a process that logs nothing - the healthcheck runs the
        # module for its exit code - leaves no file behind.
        super().__init__(self._today(), encoding="utf-8", delay=True)

    def _today(self) -> Path:
        self._rolls_at = _next_midnight()
        return self._dir / f"{datetime.now():%Y%m%d}_{self._worker}.log"

    def emit(self, record: logging.LogRecord) -> None:
        if time.time() >= self._rolls_at:
            self.acquire()
            try:
                if self.stream:
                    self.stream.flush()
                    self.stream.close()
                    self.stream = None
                # Mode is 'a', so a restart on the same day appends.
                self.baseFilename = str(self._today())
            finally:
                self.release()
        super().emit(record)

    def flush(self) -> None:
        # A flush per line is a write() per request; the API syncs on a timer
        # instead, at the cost of the last lines on a hard kill.
        if not self._buffered:
            super().flush()

    def sync(self) -> None:
        with self.lock:
            if self.stream:
                self.stream.flush()

    def close(self) -> None:
        self.sync()
        super().close()


def log_sink(log_dir: str, worker: str,
             buffered: bool = False) -> logging.Handler:
    """Daily file per worker, or stdout when log_dir is empty."""
    if not log_dir:
        return logging.StreamHandler()
    d = Path(log_dir)
    d.mkdir(parents=True, exist_ok=True)
    # A file per worker, not one shared: one sink is one lock, and on stdout
    # that lock cost 16x throughput here.
    return DailyFileHandler(d, worker, buffered)


def log_handlers(log_dir: str, worker: str, buffered: bool = False,
                 console_level: int = logging.INFO) -> tuple:
    """Returns (file sink, handler list) - the console copy keeps
    `docker logs` from being empty once log_dir is set."""
    sink = log_sink(log_dir, worker, buffered)
    if not log_dir:
        return sink, [sink]
    console = logging.StreamHandler()
    # The API passes WARNING: per-request lines would put every worker back on
    # the one shared pipe. Anything that needs attention still shows up.
    console.setLevel(console_level)
    return sink, [sink, console]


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
