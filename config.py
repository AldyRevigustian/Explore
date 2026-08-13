"""YAML configuration readers. See README.md.

Three separate files, each loaded on its own:

    configs/pg_db_conf.yaml    database connection   -> load_db_config()
    configs/api_conf.yaml      API settings          -> load_api_config()
    configs/loader_conf.yaml   loader settings       -> load_loader_config()
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

# Each file is looked up in the current working directory first, then in the
# CDSW project config directory.
SEARCH_DIRS = [Path("configs"), Path("/home/cdsw/configs")]

DB_KEYS = ["host", "port", "user", "password", "database", "schema"]

API_KEYS = ["pyissue", "view_pattern", "poll_seconds", "max_items",
            "max_concurrent", "queue_timeout_ms", "fetch_chunk",
            "snapshot_dir", "warm_snapshot",
            "log_level", "access_log"]

# Keys added after the first release. A deployment whose api_conf.yaml lives
# outside this repository - the CDSW config directory, a mounted ConfigMap -
# will not have them, and refusing to start over a tuning knob is a worse
# outcome than running with its default. They still accept an API_<KEY>
# override like every other key.
API_DEFAULTS = {"lut_max_mb": 512, "log_dir": ""}

LOADER_KEYS = ["view_pattern", "n_processes", "chunks_per_process",
               "batch_size", "unlogged_slots", "index_cols",
               "maintenance_work_mem", "lock_timeout", "swap_retries", "verbose"]


def _resolve(filename: str, path: Optional[str], env_var: str) -> Path:
    for candidate in (path, os.getenv(env_var)):
        if candidate:
            p = Path(candidate)
            if not p.is_file():
                raise FileNotFoundError(f"Config file not found: {p}")
            return p
    for d in SEARCH_DIRS:
        p = d / filename
        if p.is_file():
            return p
    raise FileNotFoundError(
        f"{filename} not found. Set {env_var} or place the file in "
        + " or ".join(str(d) for d in SEARCH_DIRS)
    )


def _coerce(raw: str, sample: Any) -> Any:
    """Cast an environment override to the type of the YAML value."""
    if isinstance(sample, bool):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(sample, int):
        return int(raw)
    if isinstance(sample, list):
        return [x.strip() for x in raw.split(",") if x.strip()]
    return raw


def _load(filename: str, path: Optional[str], env_var: str,
          prefix: str, required: List[str],
          defaults: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    p = _resolve(filename, path, env_var)
    with open(p) as f:
        data = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        raise TypeError(f"{p} must contain a mapping at the top level")

    missing = [k for k in required if k not in data]
    if missing:
        raise KeyError(f"{p} is missing: {', '.join(missing)}")

    # Filled in before the override loop below, so an absent optional key is
    # still reachable through its environment variable.
    for key, value in (defaults or {}).items():
        data.setdefault(key, value)

    # Environment wins over the file, so secrets can stay out of the repo.
    for key, default in list(data.items()):
        raw = os.getenv(f"{prefix}_{key}".upper())
        if raw is not None:
            data[key] = _coerce(raw, default)

    data["_path"] = str(p)
    return data


def load_db_config(path: Optional[str] = None) -> Dict[str, Any]:
    """Database settings. Override any key with PG_<KEY>, e.g. PG_PASSWORD."""
    return _load("pg_db_conf.yaml", path, "PG_CONFIG_PATH", "PG", DB_KEYS)


def load_api_config(path: Optional[str] = None) -> Dict[str, Any]:
    """API settings. Override any key with API_<KEY>, e.g. API_PYISSUE."""
    return _load("api_conf.yaml", path, "API_CONFIG_PATH", "API", API_KEYS,
                 API_DEFAULTS)


def load_loader_config(path: Optional[str] = None) -> Dict[str, Any]:
    """Loader settings. Override any key with LOADER_<KEY>."""
    cfg = _load("loader_conf.yaml", path, "LOADER_CONFIG_PATH",
                "LOADER", LOADER_KEYS)
    cfg["index_cols"] = tuple(cfg["index_cols"])
    return cfg


def pg_connect_kwargs(db: Dict[str, Any]) -> Dict[str, Any]:
    """asyncpg connection kwargs, without the schema or bookkeeping keys."""
    return {k: db[k] for k in ("host", "port", "user", "password", "database")}
