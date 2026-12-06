"""realtime_offer API: score lookup per customer from PostgreSQL.

Latency notes (measured, see the commit message for numbers):
  * One query per request. apply_dt and the whole group dimension table are
    kept in memory and refreshed by APScheduler, so the request path only
    reads the scoring table.
  * Pool opens every connection at startup (min = max) and never closes idle
    ones, so a burst without ramp-up does not pay for new connections.
  * asyncpg runs "RESET ALL; CLOSE ALL; UNLISTEN *; ..." on every release by
    default: one extra round trip per request while the connection is still
    held. Skipped unless pool_reset_on_release is true. Safe because this
    code never SETs session state, LISTENs or takes advisory locks; an open
    transaction is still rolled back by asyncpg.
  * The statement is prepared on every connection when it is opened.
  * Admission is a plain ASGI middleware, not @app.middleware("http"), which
    costs a few hundred microseconds per request.

Run: APP_ENV=prod python propensity_api.py
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, Optional

import asyncpg
import orjson
import yaml
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, Request
from fastapi.responses import Response

# ---------------------------------------------------------------- config ----

REQUIRED_KEYS = (
    "service_name", "table_scoring", "table_group",
    "col_cust", "col_group", "col_apply_dt",
    "host", "port", "workers", "backlog", "keep_alive_seconds",
    "log_level", "log_timing",
    "pool_min_size", "pool_max_size", "pool_command_timeout",
    "pool_max_inactive_secs", "pool_reset_on_release",
    "max_items", "max_concurrent", "queue_timeout_ms",
    "refresh_interval_secs", "apply_dt_retry_max", "apply_dt_retry_delay_secs",
)


def load_config() -> Dict[str, Any]:
    default = Path(__file__).resolve().parent.parent / "configs" / "api_conf.yaml"
    path = Path(os.environ.get("API_CONFIG_PATH", default))
    env = os.environ.get("APP_ENV", "dev")
    with open(path) as f:
        blocks = yaml.safe_load(f)
    if env not in blocks:
        raise RuntimeError(f"{path}: no '{env}' block (APP_ENV={env})")
    cfg = blocks[env]
    missing = [k for k in REQUIRED_KEYS if k not in cfg]
    if missing:
        raise RuntimeError(f"{path} [{env}]: missing keys {missing}")
    if cfg["pool_min_size"] > cfg["pool_max_size"]:
        raise RuntimeError("pool_min_size must not exceed pool_max_size")
    cfg["env"] = env
    return cfg


CFG = load_config()

logging.basicConfig(
    level=CFG["log_level"],
    format="%(asctime)s %(levelname)s [%(process)d] %(name)s: %(message)s",
)
log = logging.getLogger(CFG["service_name"])

T_SCORE, T_GROUP = CFG["table_scoring"], CFG["table_group"]
C_CUST, C_GROUP, C_DT = CFG["col_cust"], CFG["col_group"], CFG["col_apply_dt"]

# The only query on the request path. Needs an index on (apply_dt, cust_no).
SQL_SCORE = f"SELECT * FROM {T_SCORE} WHERE {C_DT} = $1 AND {C_CUST} = ANY($2::text[])"
SQL_APPLY_DT = f"SELECT max({C_DT}) FROM {T_SCORE}"
SQL_GROUPS = f"SELECT * FROM {T_GROUP}"

# ----------------------------------------------------------------- state ----


class State:
    pool: Optional[asyncpg.Pool] = None
    apply_dt: Any = None
    groups: Dict[Any, Dict[str, Any]] = {}
    scheduler: Optional[AsyncIOScheduler] = None


state = State()


async def _no_reset(con: asyncpg.Connection) -> None:
    """Replaces asyncpg's per-release RESET ALL. Open transactions are still
    rolled back by asyncpg before this is called."""


async def _init_connection(con: asyncpg.Connection) -> None:
    # Prepare the request statement once per connection, at connect time,
    # instead of on that connection's first request.
    await con.fetch(SQL_SCORE, None, [])


async def create_pool() -> asyncpg.Pool:
    kw: Dict[str, Any] = dict(
        min_size=CFG["pool_min_size"],
        max_size=CFG["pool_max_size"],
        command_timeout=CFG["pool_command_timeout"],
        max_inactive_connection_lifetime=CFG["pool_max_inactive_secs"],
        init=_init_connection,
        server_settings={"application_name": CFG["service_name"]},
    )
    if not CFG["pool_reset_on_release"]:
        kw["reset"] = _no_reset
    if os.environ.get("PG_SCHEMA"):
        kw["server_settings"]["search_path"] = os.environ["PG_SCHEMA"]
    return await asyncpg.create_pool(
        host=os.environ.get("PG_HOST", "127.0.0.1"),
        port=int(os.environ.get("PG_PORT", "5432")),
        user=os.environ.get("PG_USER", "postgres"),
        password=os.environ.get("PG_PASSWORD"),
        database=os.environ.get("PG_DATABASE", "postgres"),
        **kw,
    )


async def refresh_reference() -> bool:
    """Reload apply_dt and the group dimension, with retries. On failure the
    previous values stay in use."""
    retries, delay = CFG["apply_dt_retry_max"], CFG["apply_dt_retry_delay_secs"]
    for attempt in range(1, retries + 1):
        try:
            apply_dt = await state.pool.fetchval(SQL_APPLY_DT)
            if apply_dt is None:
                raise RuntimeError(f"{T_SCORE} has no {C_DT}")
            rows = await state.pool.fetch(SQL_GROUPS)
            groups = {r[C_GROUP]: dict(r) for r in rows}
            changed = apply_dt != state.apply_dt
            # Swap both references at once; requests in flight keep the old ones.
            state.apply_dt, state.groups = apply_dt, groups
            if changed:
                log.info("reference loaded: apply_dt=%s groups=%d", apply_dt, len(groups))
            return True
        except Exception:
            log.exception("reference refresh failed (attempt %d/%d)", attempt, retries)
            if attempt < retries:
                await asyncio.sleep(delay)
    return False


# ------------------------------------------------------------- lifespan ----


@asynccontextmanager
async def lifespan(app: FastAPI):
    state.pool = await create_pool()
    log.info("pool ready: size=%d (min=%d max=%d) reset_on_release=%s",
             state.pool.get_size(), CFG["pool_min_size"], CFG["pool_max_size"],
             CFG["pool_reset_on_release"])
    if not await refresh_reference():
        raise RuntimeError("could not load apply_dt / group dimension at startup")
    state.scheduler = AsyncIOScheduler()
    state.scheduler.add_job(refresh_reference, "interval",
                            seconds=CFG["refresh_interval_secs"],
                            max_instances=1, coalesce=True)
    state.scheduler.start()
    try:
        yield
    finally:
        state.scheduler.shutdown(wait=False)
        await state.pool.close()


# ------------------------------------------------------------ admission ----


class Admission:
    """Caps in-flight requests per worker; waits up to queue_timeout_ms for a
    slot, then answers 503. Pure ASGI so it adds almost nothing per request."""

    BODY_503 = orjson.dumps({"detail": "server busy, retry later"})

    def __init__(self, app, limit: int, timeout_ms: int, paths: set):
        self.app = app
        self.sem = asyncio.Semaphore(limit)
        self.timeout = timeout_ms / 1000
        self.paths = paths

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] not in self.paths:
            return await self.app(scope, receive, send)
        if self.sem.locked():
            try:
                await asyncio.wait_for(self.sem.acquire(), self.timeout)
            except asyncio.TimeoutError:
                await send({"type": "http.response.start", "status": 503,
                            "headers": [(b"content-type", b"application/json")]})
                await send({"type": "http.response.body", "body": self.BODY_503})
                return
        else:
            await self.sem.acquire()
        try:
            await self.app(scope, receive, send)
        finally:
            self.sem.release()


# ------------------------------------------------------------------ app ----

OFFER_PATH = "/offer"

app = FastAPI(title=CFG["service_name"], lifespan=lifespan)
app.add_middleware(Admission, limit=CFG["max_concurrent"],
                   timeout_ms=CFG["queue_timeout_ms"], paths={OFFER_PATH})


def _json(obj: Any, status: int = 200) -> Response:
    return Response(orjson.dumps(obj, default=str), status_code=status,
                    media_type="application/json")


@app.post(OFFER_PATH)
async def offer(request: Request) -> Response:
    """Body: {"cust_no": "0000000001"} or {"cust_no": ["...", "..."]}"""
    try:
        body = orjson.loads(await request.body())
        custs = body[C_CUST]
    except Exception:
        return _json({"detail": f"body must be JSON with '{C_CUST}'"}, 422)
    if isinstance(custs, str):
        custs = [custs]
    if (not isinstance(custs, list) or not custs
            or not all(isinstance(c, str) for c in custs)):
        return _json({"detail": f"'{C_CUST}' must be a string or a non-empty list of strings"}, 422)
    if len(custs) > CFG["max_items"]:
        return _json({"detail": f"at most {CFG['max_items']} items per request"}, 422)

    apply_dt, groups = state.apply_dt, state.groups
    pool = state.pool
    t0 = time.perf_counter()
    # The connection is held only for the query: no processing inside.
    con = await pool.acquire()
    t1 = time.perf_counter()
    try:
        rows = await con.fetch(SQL_SCORE, apply_dt, custs)
        t2 = time.perf_counter()
    finally:
        await pool.release(con)
    t3 = time.perf_counter()

    offers = [{**groups.get(r[C_GROUP], {}), **dict(r)} for r in rows]

    if CFG["log_timing"]:
        log.info("offer items=%d rows=%d acquire=%.2fms query=%.2fms release=%.2fms "
                 "pool_size=%d pool_idle=%d",
                 len(custs), len(rows), (t1 - t0) * 1e3, (t2 - t1) * 1e3,
                 (t3 - t2) * 1e3, pool.get_size(), pool.get_idle_size())
    return _json({"apply_dt": apply_dt, "offers": offers})


@app.get("/health")
async def health() -> Response:
    """Liveness: the process answers."""
    return _json({"status": "ok"})


@app.get("/ready")
async def ready() -> Response:
    """Readiness: pool open and reference data loaded."""
    ok = state.pool is not None and state.apply_dt is not None
    return _json({"status": "ready" if ok else "not ready",
                  "apply_dt": state.apply_dt,
                  "pool_size": state.pool.get_size() if state.pool else 0,
                  "pool_idle": state.pool.get_idle_size() if state.pool else 0},
                 200 if ok else 503)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "propensity_api:app",
        host=CFG["host"],
        port=CFG["port"],
        workers=CFG["workers"],
        loop="uvloop",
        http="httptools",
        access_log=False,
        backlog=CFG["backlog"],
        timeout_keep_alive=CFG["keep_alive_seconds"],
    )
