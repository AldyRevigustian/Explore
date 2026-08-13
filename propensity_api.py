"""Propensity score lookup API. One process serves one pyissue.
See README.md.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import orjson
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import ORJSONResponse
from pydantic import BaseModel, Field, field_validator

from config import load_api_config
from snapshot import CURRENT, Snapshot, read_current

__version__ = "1.0.0"


# ========================================================
#                     CONFIGURATION                      #
# ========================================================
class Settings:
    """Runtime settings drawn from configs/api_conf.yaml."""

    __slots__ = ("api", "pyissue", "watch_seconds", "max_items",
                 "max_concurrent", "queue_timeout", "snapshot_dir",
                 "log_level", "log_dir", "access_log", "warm_snapshot",
                 "sources")

    def __init__(self) -> None:
        self.api = load_api_config()
        self.sources = (self.api["_path"],)

        self.pyissue       = self.api["pyissue"]
        self.watch_seconds = float(self.api["watch_seconds"])
        self.max_items     = int(self.api["max_items"])
        self.max_concurrent = int(self.api["max_concurrent"])
        self.queue_timeout  = float(self.api["queue_timeout_ms"]) / 1000
        self.snapshot_dir  = self.api["snapshot_dir"]
        self.log_level     = str(self.api["log_level"]).upper()
        self.log_dir       = str(self.api["log_dir"] or "")
        self.access_log    = bool(self.api["access_log"])
        self.warm_snapshot = bool(self.api["warm_snapshot"])

        if self.watch_seconds <= 0:
            raise RuntimeError("api.watch_seconds must be positive")
        if self.max_items < 1:
            raise RuntimeError("api.max_items must be at least 1")
        if self.max_concurrent < 1:
            raise RuntimeError("api.max_concurrent must be at least 1")
        if self.queue_timeout <= 0:
            raise RuntimeError("api.queue_timeout_ms must be positive")


cfg = Settings()

LOG_FORMAT = "%(asctime)s %(levelname)-7s [pid %(process)d] %(name)s: %(message)s"


class _BufferedFileHandler(logging.FileHandler):
    """Lets the OS buffer instead of flushing every record."""

    # A flush per line is a write() per request; _log_flusher syncs on an
    # interval instead, at the cost of the last lines on a hard kill.
    def flush(self) -> None:
        pass

    def sync(self) -> None:
        with self.lock:
            if self.stream:
                self.stream.flush()

    def close(self) -> None:
        self.sync()
        super().close()


def _log_sink() -> logging.Handler:
    """One file per worker, or stdout when log_dir is empty."""
    if not cfg.log_dir:
        return logging.StreamHandler()
    d = Path(cfg.log_dir)
    d.mkdir(parents=True, exist_ok=True)
    stamp = os.getenv("PROPENSITY_LOG_STAMP") or \
        datetime.now().strftime("%Y%m%d-%H%M%S")
    # A file per worker, not per start: one sink is one lock, and on stdout
    # that lock cost 16x throughput here.
    worker = os.getenv("PROPENSITY_WORKER") or f"pid{os.getpid()}"
    return _BufferedFileHandler(d / f"{stamp}_{worker}.log", encoding="utf-8")


_sink = _log_sink()
_sink.setFormatter(logging.Formatter(LOG_FORMAT))
logging.basicConfig(level=getattr(logging, cfg.log_level, logging.INFO),
                    handlers=[_sink])
log = logging.getLogger("propensity-api")


def _handler_target() -> str:
    return getattr(_sink, "baseFilename", "stdout")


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


# Written by the fetcher, read-only here; every worker mmaps the same files so
# the kernel keeps one set of pages and hands it to all of them.
ROOT = Path(cfg.snapshot_dir) / f"propensity_{cfg.pyissue}"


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

class SnapshotState:
    """Global state holder. The Snapshot object is swapped atomically."""

    def __init__(self) -> None:
        self.current: Optional[Snapshot] = None
        self.refreshing: bool = False
        self.last_error: Optional[str] = None
        self.last_check: Optional[datetime] = None
        self.reload_count: int = 0


state = SnapshotState()


async def refresh_if_changed(force: bool = False) -> bool:
    """Open whatever version current.json names, if it is not open already."""
    if state.refreshing:
        return False

    try:
        ptr = read_current(ROOT)
        state.last_check = datetime.now(timezone.utc)
        if ptr is None:
            state.last_error = f"fetcher has not published a snapshot in {ROOT}"
            return False

        cur = state.current
        if not force and cur is not None and cur.path == ptr["path"]:
            state.last_error = None
            return False

        state.refreshing = True
        fresh = Snapshot(ptr["path"])
        if cfg.warm_snapshot:
            t_warm = time.time()
            fresh.warm()
            log.info("  warmed %.0f MB in %.1fs",
                     fresh.mapped_mb(), time.time() - t_warm)
        # Pointer swap, atomic under the GIL: in-flight requests keep the old
        # object and finish on it.
        state.current = fresh
        state.reload_count += 1
        state.last_error = None
        log.info("serving %s: batch_id=%s (%s customers)",
                 ptr["version"], fresh.batch_id, f"{fresh.n_cust:,}")
        return True

    except Exception as exc:
        state.last_error = f"{type(exc).__name__}: {exc}"
        log.error("refresh failed: %s", state.last_error)
        # Keep the previous snapshot - yesterday's data beats a 503.
        return False
    finally:
        state.refreshing = False


async def _log_flusher() -> None:
    """Buffered log lines reach disk within a couple of seconds."""
    while True:
        await asyncio.sleep(2)
        _sink.sync()


async def _watcher() -> None:
    """Pick up a new snapshot within watch_seconds of the fetcher publishing it."""
    while True:
        try:
            await asyncio.sleep(cfg.watch_seconds)
            await refresh_if_changed()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("watcher error")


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
    log.info("watching %s every %.1fs", ROOT / CURRENT, cfg.watch_seconds)
    if cfg.log_dir:
        log.info("logging to %s", _handler_target())
    if cfg.access_log and not cfg.log_dir:
        # Workers queue on one stdout pipe; measured at 16x here.
        log.warning(
            "access_log is ON with no log_dir: every worker logs into one "
            "shared stdout pipe, which held this service to ~1,000 rps "
            "against ~16,000. Set log_dir, or turn access_log off.")
    admission.start(cfg.max_concurrent)
    await refresh_if_changed(force=True)
    if state.current is None:
        # Not fatal: readiness holds traffic back and the watcher retries.
        log.error("no snapshot to serve yet: %s", state.last_error)
    tasks = [asyncio.create_task(_watcher())]
    if isinstance(_sink, _BufferedFileHandler):
        tasks.append(asyncio.create_task(_log_flusher()))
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
        if isinstance(_sink, _BufferedFileHandler):
            _sink.sync()


app = FastAPI(
    title=f"Propensity API - {cfg.pyissue}",
    description="Per-customer propensity score lookup for a single pygroup.",
    version=__version__,
    lifespan=lifespan,
    default_response_class=ORJSONResponse,
)


# Paths that must answer even while the service is shedding load.
_NO_ADMISSION = frozenset(("/health/live", "/health/ready", "/status",
                           "/docs", "/openapi.json"))
_NO_ACCESS_LOG = frozenset(("/health/live", "/health/ready"))


class RequestContext:
    """Pure ASGI middleware: request id, admission control, access log."""

    # Not @app.middleware("http"): that wraps every request in an anyio memory
    # stream pair, measured here at 664 us of an 844 us request.
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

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


# One response shape for every error.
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
    """Bounded concurrency with fast shedding."""

    # It does not raise throughput - the work is CPU bound either way - it
    # bounds the queue, so overload answers 503 in milliseconds instead of
    # piling up until every client times out.
    #
    # Taken in middleware, not in the endpoint: the handler has no await
    # points, so a semaphore held there never fills and never sheds.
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
                # Nothing can take the slot between the check and the call, and
                # skipping wait_for saves a Task and a timer on every request.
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
    """Histogram of time spent inside the service, in 0.1 ms buckets."""

    # A load generator reports round-trip time, which also carries its own
    # scheduling delay; this is the half of the picture a client cannot see.
    # Counts are per worker process.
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

    # Widen before rounding: np.round on float32 yields 0.511821985244751 as a
    # Python float and doubles the payload.
    scores = np.round(vals.astype(np.float64), 6).tolist()

    # No `found` key: a null propensity already says so, and at 10k customers
    # it would be a tenth of the payload.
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
# hot path never enters it: at payload 10 the lookup is ~80 us while FastAPI's
# routing, dependency solving and pydantic validation add ~0.9 ms on top, so
# POST /propensity is answered at ASGI level in RequestContext instead.
# Both paths call _propensity_payload; only the parsing differs.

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
    """PropensityRequest's rules, applied without building the model."""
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
    """Fetch one pygroup's score for a set of customers.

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
    """503 until a snapshot is loaded, so the load balancer skips this pod."""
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
        "watch_seconds": cfg.watch_seconds,
        # Shown because it costs 16x when misconfigured and no other metric
        # reveals it.
        "access_log":    cfg.access_log,
        "config":        list(cfg.sources),
        "snapshot_dir":  str(ROOT),
        "admission":     admission.stats(),
        "latency":       latency.stats(),
        "reload_count":  state.reload_count,
        "last_check":    state.last_check.isoformat() if state.last_check else None,
        "last_error":    state.last_error,
    }
    if s is None:
        base["snapshot"] = None
        return base
    base["snapshot"] = {
        "version":     s.path.name,
        "batch_id":    s.batch_id,
        "batch_date":  s.batch_date,
        "source_slot": s.slot,          # ping-pong internal detail
        "n_cust":      s.n_cust,
        "n_pygroup":   len(s.pygroup_ids),
        "n_rows":      s.n_rows,
        "mapped_mb":   round(s.mapped_mb(), 1),
        # "lut" = one memory load per customer, "binary_search" = log2(n).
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
    """Read current.json now instead of waiting for the next check."""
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
