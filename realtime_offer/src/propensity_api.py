from __future__ import annotations
import asyncpg
import asyncio
import json
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, Dict, List, Optional
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import ORJSONResponse
from starlette.datastructures import MutableHeaders
from pydantic import BaseModel, Field, field_validator
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from functions.config_reader import read_config
from functions.helper import setup_logging, stop_listener, detect_cpus

########################################################################
# CONFIG #
########################################################################
__version__ = "2.0.0"

_CONFIG_PATH = "/app/configs/api_conf.yaml"
_DB_CONFIG_PATH = "/app/configs/pg_db_conf.yaml"

_api_cfg = read_config(_CONFIG_PATH)
_db_cfg = read_config(_DB_CONFIG_PATH)
_SOURCES = (_CONFIG_PATH, _DB_CONFIG_PATH)

# API settings
SERVICE_NAME = str(_api_cfg["service_name"])
MAX_ITEMS = int(_api_cfg["max_items"])
MAX_CONCURRENT = int(_api_cfg["max_concurrent"])
QUEUE_TIMEOUT = float(_api_cfg["queue_timeout_ms"]) / 1000
DB_MIN_POOL = int(_api_cfg.get("pool_min_size", 10))
DB_MAX_POOL = int(_api_cfg.get("pool_max_size", 20))
DB_CMD_TIMEOUT = float(_api_cfg.get("pool_command_timeout", 60))
_TBL_SCORING_NAME = str(_api_cfg["table_scoring"])
_TBL_GROUP_NAME = str(_api_cfg["table_group"])

# apply_dt refresh retry settings
APPLY_DT_RETRY_MAX = int(_api_cfg.get("apply_dt_retry_max", 5))
APPLY_DT_RETRY_DELAY = int(_api_cfg.get("apply_dt_retry_delay_secs", 30))

# Guards
if MAX_ITEMS < 1:
    raise RuntimeError("api.max_items must be at least 1")
if MAX_CONCURRENT < 1:
    raise RuntimeError("api.max_concurrent must be at least 1")
if QUEUE_TIMEOUT <= 0:
    raise RuntimeError("api.queue_timeout_ms must be positive")
if DB_MIN_POOL < 1:
    raise RuntimeError("pool_min_size must be at least 1")
if DB_MAX_POOL < DB_MIN_POOL:
    raise RuntimeError("pool_max_size must be >= pool_min_size")

# DB connection settings
DB_USER = str(_db_cfg["user"])
DB_PASSWORD = str(_db_cfg["password"])
DB_HOST = str(_db_cfg["host"])
DB_PORT = int(_db_cfg["port"])
DB_DATABASE = str(_db_cfg["database"])
DB_SCHEMA = str(_db_cfg["schema"])

logging.getLogger("uvicorn.error").addFilter(
    lambda r: "invalid HTTP request" not in r.getMessage().lower()
)

SERVICE_NAME_LOGGING = f"jarvis_{SERVICE_NAME}_api"
log = setup_logging(
    SERVICE_NAME_LOGGING,
    os.environ.get("DPA_ENV", "production"),
)

#########################################################################
# ERRORS #
#########################################################################
EC_SUCCESS = (
    200,
    "JARVISAPI-00-000",
    {"english": "Transaction Success", "indonesian": "Transaksi Berhasil"},
)
EC_INTERNAL_ERROR = (
    500,
    "JARVISAPI-01-001",
    {
        "english": "Transaction cannot be processed",
        "indonesian": "Transaksi Tidak Dapat Diproses",
    },
)
EC_SERVICE_NOT_READY = (
    503,
    "JARVISAPI-01-002",
    {"english": "Service not ready", "indonesian": "Layanan belum siap"},
)
EC_SERVER_BUSY = (
    503,
    "JARVISAPI-01-003",
    {
        "english": "Server is at capacity, retry shortly",
        "indonesian": "Server sedang penuh, coba lagi nanti",
    },
)
EC_INQUIRY_FAILED = (
    503,
    "JARVISAPI-01-004",
    {"english": "Inquiry data failed", "indonesian": "Gagal mengambil data"},
)
EC_INVALID_REQUEST = (
    422,
    "JARVISAPI-02-001",
    {"english": "Invalid Request", "indonesian": "Permintaan Tidak Valid"},
)
EC_TOO_MANY_ITEMS = (
    413,
    "JARVISAPI-02-002",
    {
        "english": "Number of items exceeds the limit",
        "indonesian": "Jumlah item melebihi batas",
    },
)
EC_RESOURCE_NOT_FOUND = (
    404,
    "JARVISAPI-02-003",
    {"english": "Resource not found", "indonesian": "Sumber daya tidak ditemukan"},
)

_LOG_MESSAGES = {
    ec[0]: ec[2]["english"]
    for ec in (EC_SUCCESS, EC_INTERNAL_ERROR, EC_SERVICE_NOT_READY, EC_SERVER_BUSY,
               EC_INQUIRY_FAILED, EC_INVALID_REQUEST, EC_TOO_MANY_ITEMS,
               EC_RESOURCE_NOT_FOUND)
}


def _error_schema(code: str, messages: Dict[str, str]) -> Dict[str, Any]:
    return {"error_code": code, "error_message": messages}


def _success_response(output: Dict[str, Any]) -> Dict[str, Any]:
    _, code, msgs = EC_SUCCESS
    return {"error_schema": _error_schema(code, msgs), "output_schema": output}


def _error_response(
    code: str,
    messages: Dict[str, str],
    details: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    body: Dict[str, Any] = {"error_schema": _error_schema(code, messages)}
    if details:
        body["error_schema"]["details"] = details
    return body


def raise_api_error(
    error_tuple: tuple,
    details: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
) -> None:
    status_code, code, messages = error_tuple
    raise HTTPException(
        status_code=status_code,
        detail={
            "__api__": True,
            "code": code,
            "messages": messages,
            "details": details or {},
        },
        headers=headers or {},
    )


#########################################################################
# ASYNCPG POOL #
#########################################################################
_pool: Optional[asyncpg.Pool] = None


async def _reset_noop(conn: asyncpg.Connection) -> None:
    """Replaces asyncpg's default reset on release (RESET ALL, CLOSE ALL,
    UNLISTEN *, pg_advisory_unlock_all), which is one extra round trip per
    request while the connection is still held. Safe here: this service
    never changes session state. An open transaction is still rolled back
    by asyncpg before this is called."""

#########################################################################
# APPLY_DT CACHE #
#########################################################################
_cached_apply_dt: Optional[datetime] = None
_apply_dt_lock = asyncio.Lock()
_is_ready = False


async def _fetch_latest_apply_dt() -> datetime:
    """Fetch latest apply_dt"""
    async with _pool.acquire() as conn:
        val = await conn.fetchval("""
            SELECT to_date(substring(c.relname from '[0-9]{8}'), 'YYYYMMDD')
            FROM pg_inherits i
            JOIN pg_class c ON c.oid = i.inhrelid
            JOIN pg_class p ON p.oid = i.inhparent
            JOIN pg_namespace n ON n.oid = p.relnamespace
            WHERE n.nspname = $1
              AND p.relname = $2
            ORDER BY c.relname DESC
            LIMIT 1
        """, DB_SCHEMA, _TBL_SCORING_NAME)
        if val is None:
            raise RuntimeError("No data found in scoring table")
        return val


async def _refresh_apply_dt() -> None:
    """Refresh apply_dt with retry logic."""
    global _cached_apply_dt, _is_ready
    async with _apply_dt_lock:
        for attempt in range(1, APPLY_DT_RETRY_MAX + 1):
            try:
                new_apply_dt = await _fetch_latest_apply_dt()
                old_apply_dt = _cached_apply_dt
                _cached_apply_dt = new_apply_dt
                _is_ready = True
                log.info(
                    "apply_dt updated: %s -> %s (attempt %d)",
                    old_apply_dt.isoformat() if old_apply_dt else "None",
                    new_apply_dt.isoformat(),
                    attempt,
                    extra={
                        "request_id": "-",
                        "ip": "-",
                        "response_code": "-",
                        "endpoint": "-",
                        "http_method": "-",
                        "duration_ms": None,
                    },
                )
                return
            except Exception as exc:
                log.error(
                    "apply_dt refresh failed (attempt %d/%d): %s: %s",
                    attempt, APPLY_DT_RETRY_MAX, type(exc).__name__, exc,
                    exc_info=True,
                    extra={
                        "request_id": "-",
                        "ip": "-",
                        "response_code": "-",
                        "endpoint": "-",
                        "http_method": "-",
                        "duration_ms": None,
                    },
                )
                if attempt < APPLY_DT_RETRY_MAX:
                    await asyncio.sleep(APPLY_DT_RETRY_DELAY)

        _is_ready = False
        log.critical(
            "apply_dt refresh exhausted all %d retries, service NOT READY",
            APPLY_DT_RETRY_MAX,
            extra={
                "request_id": "-",
                "ip": "-",
                "response_code": "-",
                "endpoint": "-",
                "http_method": "-",
                "duration_ms": None,
            },
        )


#########################################################################
# GROUP CACHE #
#########################################################################
_cached_groups: Optional[List[Dict[str, Any]]] = None
_group_lock = asyncio.Lock()


async def _refresh_groups() -> None:
    """Refresh group dimension cache."""
    global _cached_groups
    if _pool is None:
        return
    async with _group_lock:
        try:
            async with _pool.acquire() as conn:
                rows = await conn.fetch(
                    """
                    SELECT type, id, name
                    FROM {schema}.{table}
                    WHERE type = $1
                    ORDER BY id
                    """.format(schema=DB_SCHEMA, table=_TBL_GROUP_NAME),
                    SERVICE_NAME,
                )
            _cached_groups = [
                {"group_id": r["id"], "group_name": r["name"]}
                for r in rows
            ]
            log.info(
                "group cache refreshed: %d entries", len(rows),
                extra={
                    "request_id": "-",
                    "ip": "-",
                    "response_code": "-",
                    "endpoint": "-",
                    "http_method": "-",
                    "duration_ms": None,
                },
            )
        except Exception as exc:
            log.error(
                "group cache refresh failed: %s", exc,
                extra={
                    "request_id": "-",
                    "ip": "-",
                    "response_code": "-",
                    "endpoint": "-",
                    "http_method": "-",
                    "duration_ms": None,
                },
            )


async def _refresh_all_caches() -> None:
    await _refresh_apply_dt()
    await _refresh_groups()


def _apscheduler_refresh_all() -> None:
    if _aps_loop is not None:
        asyncio.run_coroutine_threadsafe(_refresh_all_caches(), _aps_loop)


#########################################################################
# ADMISSION CONTROL #
#########################################################################
_sem: Optional[asyncio.Semaphore] = None


def _start_admission(limit: int) -> None:
    global _sem
    _sem = asyncio.Semaphore(limit)


@asynccontextmanager
async def _admission_slot():
    assert _sem is not None, "_start_admission() was never called"
    try:
        if _sem.locked():
            await asyncio.wait_for(_sem.acquire(), timeout=QUEUE_TIMEOUT)
        else:
            # A slot is free: acquire() returns at once, no wait_for needed.
            await _sem.acquire()
    except asyncio.TimeoutError:
        raise_api_error(
            EC_SERVER_BUSY,
            {
                "max_concurrent": MAX_CONCURRENT,
                "waited_ms": round(QUEUE_TIMEOUT * 1000),
            },
            headers={"Retry-After": "1"},
        )
    try:
        yield
    finally:
        _sem.release()


#########################################################################
# MODELS #
#########################################################################
class PropensityRequest(BaseModel):
    cust_no: List[str] = Field(
        ...,
        min_length=1,
        examples=[["00000000001", "00000000002"]],
        description="List of customer numbers.",
    )
    group_id: int = Field(
        ..., ge=1, examples=[1], description="group_id. See GET /groups."
    )

    @field_validator("cust_no")
    @classmethod
    def _strip(cls, v: List[str]) -> List[str]:
        out = [str(c).strip() for c in v]
        if any(not c for c in out):
            raise ValueError("cust_no must not contain empty strings")
        bad = [c for c in out if len(c) != 11]
        if bad:
            raise ValueError(f"cust_no must be exactly 11 characters, got: {bad[:5]}")
        return out


#########################################################################
# LIFESPAN #
#########################################################################
_apscheduler: Optional[BackgroundScheduler] = None
_aps_loop: Optional[asyncio.AbstractEventLoop] = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _pool, _apscheduler, _aps_loop
    log.info(
        "startup v%s | service_name=%s | %s@%s:%d/%s | pool=%d-%d | cpu=%d",
        __version__, SERVICE_NAME,
        DB_USER, DB_HOST, DB_PORT, DB_DATABASE,
        DB_MIN_POOL, DB_MAX_POOL,
        detect_cpus(),
        extra={
            "request_id": "-",
            "ip": "-",
            "response_code": "-",
            "endpoint": "-",
            "http_method": "-",
            "duration_ms": None,
        },
    )
    log.info(
        "config: %s", ", ".join(_SOURCES),
        extra={
            "request_id": "-",
            "ip": "-",
            "response_code": "-",
            "endpoint": "-",
            "http_method": "-",
            "duration_ms": None,
        },
    )
    log.info(
        "admission: max_concurrent=%d queue_timeout=%.0f ms",
        MAX_CONCURRENT, QUEUE_TIMEOUT * 1000,
        extra={
            "request_id": "-",
            "ip": "-",
            "response_code": "-",
            "endpoint": "-",
            "http_method": "-",
            "duration_ms": None,
        },
    )
    log.info(
        "apply_dt retry: max=%d delay=%ds", APPLY_DT_RETRY_MAX, APPLY_DT_RETRY_DELAY,
        extra={
            "request_id": "-",
            "ip": "-",
            "response_code": "-",
            "endpoint": "-",
            "http_method": "-",
            "duration_ms": None,
        },
    )

    _start_admission(MAX_CONCURRENT)
    _aps_loop = asyncio.get_running_loop()

    # Create asyncpg pool
    _pool = await asyncpg.create_pool(
        user=DB_USER,
        password=DB_PASSWORD,
        host=DB_HOST,
        port=DB_PORT,
        database=DB_DATABASE,
        min_size=DB_MIN_POOL,
        max_size=DB_MAX_POOL,
        command_timeout=DB_CMD_TIMEOUT,
        max_inactive_connection_lifetime=0,  # default 300s closes idle connections
        reset=_reset_noop,
    )
    log.info(
        "asyncpg pool ready | min=%d max=%d timeout=%.0fs",
        DB_MIN_POOL, DB_MAX_POOL, DB_CMD_TIMEOUT,
        extra={
            "request_id": "-",
            "ip": "-",
            "response_code": "-",
            "endpoint": "-",
            "http_method": "-",
            "duration_ms": None,
        },
    )

    await _refresh_all_caches()

    # Start APScheduler: daily at 06:00
    _apscheduler = BackgroundScheduler(daemon=True)
    _apscheduler.add_job(
        _apscheduler_refresh_all,
        trigger=CronTrigger(hour=6, minute=0, second=0),
        id="refresh_all_caches",
        name="Refresh all caches at 06:00",
        replace_existing=True,
        misfire_grace_time=3600,
    )
    _apscheduler.start()
    log.info(
        "APScheduler started: daily refresh at 06:00",
        extra={
            "request_id": "-",
            "ip": "-",
            "response_code": "-",
            "endpoint": "-",
            "http_method": "-",
            "duration_ms": None,
        },
    )

    try:
        yield
    finally:
        if _apscheduler is not None:
            _apscheduler.shutdown(wait=False)
            log.info(
                "APScheduler stopped",
                extra={
                    "request_id": "-",
                    "ip": "-",
                    "response_code": "-",
                    "endpoint": "-",
                    "http_method": "-",
                    "duration_ms": None,
                },
            )
        if _pool is not None:
            await _pool.close()
            log.info(
                "asyncpg pool closed",
                extra={
                    "request_id": "-",
                    "ip": "-",
                    "response_code": "-",
                    "endpoint": "-",
                    "http_method": "-",
                    "duration_ms": None,
                },
            )
        log.info(
            "shutdown",
            extra={
                "request_id": "-",
                "ip": "-",
                "response_code": "-",
                "endpoint": "-",
                "http_method": "-",
                "duration_ms": None,
            },
        )
        stop_listener()


#########################################################################
# APP #
#########################################################################
app = FastAPI(
    title=f"Propensity API - {SERVICE_NAME}",
    description="Per-customer propensity score lookup by group.",
    version=__version__,
    lifespan=lifespan,
    default_response_class=ORJSONResponse,
)

_NO_ADMISSION = frozenset(("/health/live", "/health/ready", "/status", "/docs", "/openapi.json"))
_NO_ACCESS_LOG = frozenset(("/health/live", "/health/ready"))


class RequestContextMiddleware:
    """Request id, client ip, admission control and access log.

    Same behaviour as the former @app.middleware("http") function, written
    as plain ASGI: BaseHTTPMiddleware runs every request through an extra
    task group and a streaming response wrapper, and under load that was
    the largest CPU cost per request.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope)
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:16]
        request.state.request_id = rid

        client_ip = (
            request.headers.get("x-forwarded-for", "").split(",")[0].strip()
            or request.headers.get("x-original-forwarded-for", "").strip()
            or request.headers.get("x-client-ip", "").strip()
            or request.headers.get("x-real-ip", "").strip()
            or (request.client.host if request.client else "-")
        )
        request.state.client_ip = client_ip

        path = request.url.path
        t0 = time.perf_counter()
        status_code = 500
        started = False

        async def send_with_request_id(message):
            nonlocal status_code, started
            if message["type"] == "http.response.start":
                started = True
                status_code = message["status"]
                MutableHeaders(scope=message)["x-request-id"] = rid
            await send(message)

        try:
            if path in _NO_ADMISSION:
                await self.app(scope, receive, send_with_request_id)
            else:
                async with _admission_slot():
                    await self.app(scope, receive, send_with_request_id)

        except HTTPException as exc:
            if started:
                raise
            detail = exc.detail
            if isinstance(detail, dict) and detail.get("__api__"):
                response = ORJSONResponse(
                    _error_response(detail["code"], detail["messages"], detail.get("details")),
                    status_code=exc.status_code,
                    headers=exc.headers or {},
                )
            else:
                _, code, msgs = EC_INTERNAL_ERROR
                response = ORJSONResponse(
                    _error_response(code, msgs, {"detail": str(detail)}),
                    status_code=exc.status_code,
                )
            await response(scope, receive, send_with_request_id)

        if path not in _NO_ACCESS_LOG:
            duration_ms = round((time.perf_counter() - t0) * 1000, 2)
            sc = status_code
            log_msg = _LOG_MESSAGES.get(sc, "Unknown Error")
            if 400 <= sc < 600:
                log_level = logging.ERROR
            else:
                log_level = logging.INFO

            db_duration_ms = getattr(request.state, "db_duration_ms", None)
            api_duration_ms = getattr(request.state, "api_duration_ms", None)

            extra = {
                "request_id": rid,
                "ip": client_ip,
                "response_code": sc,
                "endpoint": path,
                "http_method": request.method,
                "duration_ms": duration_ms,
                "db_duration_ms": db_duration_ms,
                "api_duration_ms": api_duration_ms,
            }

            if log_level == logging.ERROR:
                log.error(log_msg, extra=extra)
            else:
                log.info(log_msg, extra=extra)


app.add_middleware(RequestContextMiddleware)


@app.exception_handler(HTTPException)
async def _http_error_handler(request: Request, exc: HTTPException):
    detail = exc.detail
    if isinstance(detail, dict) and detail.get("__api__"):
        return ORJSONResponse(
            _error_response(detail["code"], detail["messages"], detail.get("details")),
            status_code=exc.status_code,
            headers=exc.headers or {},
        )
    _, code, msgs = EC_INTERNAL_ERROR
    if exc.status_code == 404:
        _, code, msgs = EC_RESOURCE_NOT_FOUND
    return ORJSONResponse(
        _error_response(code, msgs, {"detail": str(exc.detail)}),
        status_code=exc.status_code,
    )


@app.exception_handler(RequestValidationError)
async def _validation_error_handler(request: Request, exc: RequestValidationError):
    _, code, msgs = EC_INVALID_REQUEST
    details = {"errors": json.loads(json.dumps(exc.errors(), default=str))}
    return ORJSONResponse(
        _error_response(code, msgs, details),
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
    )


@app.exception_handler(Exception)
async def _unhandled_handler(request: Request, exc: Exception):
    rid = getattr(request.state, "request_id", None)
    client_ip = getattr(request.state, "client_ip", "-")
    _, code, msgs = EC_INTERNAL_ERROR
    log.exception(
        "unhandled error",
        extra={
            "request_id": rid or "-",
            "ip": client_ip,
            "response_code": status.HTTP_500_INTERNAL_SERVER_ERROR,
            "endpoint": request.url.path,
            "http_method": request.method,
            "duration_ms": None,
        },
    )
    return ORJSONResponse(
        _error_response(code, msgs),
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )


#########################################################################
# ENDPOINTS #
#########################################################################
async def _propensity_payload(
    cust_no: List[str],
    group_id: int,
    request: Request,
) -> Dict[str, Any]:
    t0 = time.perf_counter()
    db_duration_ms = 0.0

    if len(cust_no) > MAX_ITEMS:
        raise_api_error(
            EC_TOO_MANY_ITEMS,
            {"received": len(cust_no), "limit": MAX_ITEMS},
        )

    # Check apply_dt is loaded
    if _cached_apply_dt is None or not _is_ready:
        await _refresh_apply_dt()
        if _cached_apply_dt is None or not _is_ready:
            raise_api_error(
                EC_SERVICE_NOT_READY,
                {"reason": "apply_dt not available, waiting for data refresh"},
            )

    # Query propensity scores
    pool = _pool
    if pool is None:
        raise_api_error(
            EC_SERVICE_NOT_READY,
            {"reason": "database connection pool is not initialized"},
        )

    score_rows: list = []
    try:
        db_t0 = time.perf_counter()
        cust_no_int = [int(c) for c in cust_no]
        async with pool.acquire() as conn:
            score_rows = await conn.fetch(
                f"""
                SELECT cust_no, propensity
                FROM {DB_SCHEMA}.{_TBL_SCORING_NAME}
                WHERE cust_no = ANY($1::int8[])
                  AND group_id = $2
                  AND apply_dt = $3
                """,
                cust_no_int,
                group_id,
                _cached_apply_dt,
            )
        db_duration_ms = round((time.perf_counter() - db_t0) * 1000, 2)
    except HTTPException:
        raise
    except Exception as exc:
        log.error(
            "propensity db error: %s", exc, exc_info=True,
            extra={
                "request_id": "-",
                "ip": "-",
                "response_code": "-",
                "endpoint": "-",
                "http_method": "-",
                "duration_ms": None,
            },
        )
        raise_api_error(
            EC_INQUIRY_FAILED,
            {"reason": str(exc)},
        )

    score_map = {r["cust_no"]: float(r["propensity"]) for r in score_rows}
    data = []
    matched_count = 0

    for c in cust_no:
        cust_int = int(c)
        if cust_int in score_map:
            matched_count += 1
            data.append({
                "cust_no": f"{cust_int:011d}",
                "propensity": score_map[cust_int]
            })
        else:
            data.append({
                "cust_no": f"{cust_int:011d}",
                "propensity": None
            })

    total_ms = round((time.perf_counter() - t0) * 1000, 2)
    api_duration_ms = round(total_ms - db_duration_ms, 2)

    request.state.db_duration_ms = db_duration_ms
    request.state.api_duration_ms = api_duration_ms

    return {
        "data": data,
        "meta": {
            "service_name": SERVICE_NAME,
            "group_id": group_id,
            "apply_dt": _cached_apply_dt.isoformat(),
            "returned": len(data),
            "matched": matched_count,
            "took_ms": total_ms,
            "db_duration_ms": db_duration_ms,
            "api_duration_ms": api_duration_ms,
        },
    }


@app.post("/propensity", tags=["propensity"])
async def get_propensity(req: PropensityRequest, request: Request):
    output = await _propensity_payload(req.cust_no, req.group_id, request)
    return ORJSONResponse(_success_response(output))


@app.get("/groups", tags=["propensity"])
async def list_groups():
    if _cached_apply_dt is None or not _is_ready:
        await _refresh_apply_dt()
        if _cached_apply_dt is None or not _is_ready:
            raise_api_error(
                EC_SERVICE_NOT_READY,
                {"reason": "apply_dt not available, waiting for data refresh"},
            )

    if _cached_groups is None:
        await _refresh_groups()
    return ORJSONResponse(_success_response({"data": _cached_groups or []}))


@app.get("/health/live", tags=["ops"])
async def liveness():
    return ORJSONResponse(
        _success_response({"status": "alive", "version": __version__})
    )


@app.get("/health/ready", tags=["ops"])
async def readiness():
    """Readiness: pool aktif dan data apply_dt sudah ter-load."""
    if _pool is None or _pool._closed:
        raise_api_error(
            EC_SERVICE_NOT_READY,
            {"reason": "database pool is not initialized or closed"},
        )

    if not _is_ready or _cached_apply_dt is None:
        raise_api_error(
            EC_SERVICE_NOT_READY,
            {"reason": "apply_dt not available yet"},
        )

    return ORJSONResponse(
        _success_response({
            "status": "ready",
            "apply_dt": _cached_apply_dt.isoformat(),
        })
    )


@app.get("/status", tags=["ops"])
async def service_status():
    pool = _pool

    pool_info: Optional[Dict[str, Any]] = (
        {
            "min_size": pool.get_min_size(),
            "max_size": pool.get_max_size(),
        }
        if pool is not None
        else None
    )

    apply_dt_info: Optional[Dict[str, Any]] = None
    if _is_ready and _cached_apply_dt is not None:
        apply_dt_info = {
            "apply_dt": _cached_apply_dt.isoformat(),
            "ready": _is_ready,
        }

    base: Dict[str, Any] = {
        "version": __version__,
        "service_name": SERVICE_NAME,
        "pid": os.getpid(),
        "cpu_quota": detect_cpus(),
        "max_items": MAX_ITEMS,
        "max_concurrent": MAX_CONCURRENT,
        "config": list(_SOURCES),
        "pool": pool_info,
        "apply_dt": apply_dt_info,
    }

    return ORJSONResponse(_success_response(base))
