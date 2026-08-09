"""Ping-pong slot loader: load a wide DataFrame into the idle slot, then
activate it by repointing the view. See README.md.
"""

import asyncio
import functools
import itertools
import logging
import multiprocessing as mp
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Dict, List, Optional, Sequence, Tuple

import asyncpg
import pandas as pd

from config import load_db_config, load_loader_config, pg_connect_kwargs

log = logging.getLogger("pyissue-loader")


# Set by the parent before Pool starts; children inherit via copy-on-write.
_SHARED: Dict = {}

_COPY_COLS = ["cust_no", "pygroup_id", "propensity", "metadata_id"]

_COLS_DDL = """
    cust_no     VARCHAR  NOT NULL,
    pygroup_id  SMALLINT NOT NULL,
    propensity  FLOAT4   NOT NULL,
    metadata_id INT      NOT NULL
"""


# ========================================================
#                      COPY WORKER                       #
# ========================================================
# Must stay at module level so multiprocessing can pickle it.

async def _copy_range(row_start: int, row_end: int, wid: int) -> int:
    """Melt rows [row_start:row_end] and COPY them into the target slot."""
    g          = _SHARED
    df         = g["df"]
    batch_size = g["batch_size"]
    verbose    = g["verbose"]

    written_total = 0
    conn = await asyncpg.connect(**g["pg_config"], command_timeout=14400)
    try:
        await conn.execute("SET synchronous_commit = off")

        for start in range(row_start, row_end, batch_size):
            stop  = min(start + batch_size, row_end)
            chunk = df.iloc[start:stop]

            # melt wide -> long without building a new DataFrame
            cust    = chunk[g["cust_col"]].astype(str).tolist()
            streams = [
                zip(
                    cust,
                    itertools.repeat(g["pygroup_map"][pygroup_name]),
                    chunk[src_col].astype("float32").tolist(),
                    itertools.repeat(g["metadata_id"]),
                )
                for src_col, pygroup_name in g["propensity_cols"].items()
            ]
            records = itertools.chain.from_iterable(streams)

            tb = time.time()
            await conn.copy_records_to_table(
                g["target_table"],
                schema_name=g["schema"],
                records=records,
                columns=_COPY_COLS,
                timeout=7200,
            )
            written = (stop - start) * len(g["propensity_cols"])
            written_total += written

            if verbose:
                log.info(
                    "   [P%d] +%s rows (%.1fs) - process total %s",
                    wid, f"{written:,}", time.time() - tb, f"{written_total:,}",
                )
    finally:
        await conn.close()

    return written_total


def _worker_entry(payload: Tuple[int, int, int]) -> int:
    row_start, row_end, wid = payload
    return asyncio.run(_copy_range(row_start, row_end, wid))


_DDL_CONTROL = """
CREATE TABLE IF NOT EXISTS {schema}.pyissue_slot_control_arg (
    pyissue               VARCHAR   PRIMARY KEY,
    active_slot           VARCHAR(9),
    primary_metadata_id   INT,
    secondary_metadata_id INT,
    primary_rows          BIGINT,
    secondary_rows        BIGINT,
    status          VARCHAR   NOT NULL DEFAULT 'init',
    last_error      TEXT,
    activated_at    TIMESTAMP,
    updated_at      TIMESTAMP NOT NULL DEFAULT now()
)
"""


async def _swap_view(
    conn: asyncpg.Connection,
    schema: str,
    view: str,
    target_table: str,
    lock_timeout: str,
    retries: int,
    verbose: bool,
) -> None:
    """
    Repoint the view at the target slot table.

    CREATE OR REPLACE VIEW takes ACCESS EXCLUSIVE, so a long read blocks it;
    lock_timeout prevents hanging and the swap is retried.
    """
    for attempt in range(1, retries + 1):
        try:
            await conn.execute(f"SET lock_timeout = '{lock_timeout}'")
            await conn.execute(
                f"CREATE OR REPLACE VIEW {schema}.{view} AS "
                f"SELECT * FROM {schema}.{target_table}"
            )
            await conn.execute("SET lock_timeout = 0")
            return
        except asyncpg.LockNotAvailableError:
            if attempt == retries:
                raise
            if verbose:
                log.info("   view is locked, retrying (%d/%d)...", attempt, retries)
            await asyncio.sleep(5)


# ========================================================
#                  MAIN IMPLEMENTATION                   #
# ========================================================
def _load_pingpong_impl(
    df_wide: pd.DataFrame,
    *,
    pyissue_name: str,
    schema: str,
    pg_config: Dict,
    posting_date_key: int,
    last_update_dt: datetime,
    propensity_cols: Optional[Dict[str, str]] = None,
    exclude_cols: Sequence[str] = (),
    cust_col: str = "cust_no",
    view_pattern: str = "pyissue_{pyissue}_arg",
    batch_size: int = 250_000,
    n_processes: int = 4,
    chunks_per_process: int = 4,
    unlogged_slots: bool = False,
    index_cols: Sequence[str] = ("cust_no", "pygroup_id"),
    maintenance_work_mem: str = "4GB",
    lock_timeout: str = "10s",
    swap_retries: int = 6,
    force_slot: Optional[str] = None,
    verbose: bool = True,
) -> Dict:
    """Load a wide DataFrame into the idle slot, then activate it.

    Parameters are documented in README.md.
    """

    # 1. VALIDATION + COLUMN DETECTION
    if cust_col not in df_wide.columns:
        raise KeyError(f"Column '{cust_col}' not present in df_wide")
    if force_slot not in (None, "primary", "secondary"):
        raise ValueError("force_slot must be None, 'primary', or 'secondary'")

    if propensity_cols is None:
        ignored = {cust_col, "last_update_dt", "posting_date_key",
                   "metadata_id", "pyissue", "pygroup_id", "pygroup_name"}
        ignored.update(exclude_cols)

        detected, skipped = [], []
        for c in df_wide.columns:
            if c in ignored:
                continue
            if pd.api.types.is_float_dtype(df_wide[c]):
                detected.append(c)
            else:
                skipped.append((c, str(df_wide[c].dtype)))

        if not detected:
            raise ValueError(
                "Auto-detection failed: df_wide has no float columns. "
                f"Available columns: {list(df_wide.columns)}."
            )
        propensity_cols = {c: c for c in detected}

        if verbose:
            log.info("[AUTO] detected %d propensity columns:", len(detected))
            for c in detected:
                log.info(f"        - {c}  ({df_wide[c].dtype})")
            if skipped:
                log.info("[AUTO] skipped non-float columns:")
                for c, dt in skipped:
                    log.info(f"        - {c}  ({dt})")
    else:
        missing = [c for c in propensity_cols if c not in df_wide.columns]
        if missing:
            raise KeyError(f"Propensity columns not found: {missing}")

    view    = view_pattern.format(pyissue=pyissue_name)
    tbl_pri = f"{view}_primary"
    tbl_sec = f"{view}_secondary"
    n_wide  = len(df_wide)
    timings = {}
    t_all   = time.time()

    if verbose and df_wide[cust_col].dtype == object:
        log.info(
            f"[WARN] column '{cust_col}' has dtype object. At scale this "
            f"breaks copy-on-write on fork, so memory multiplies per "
            f"process. Recommended: "
            f"df['{cust_col}'] = df['{cust_col}'].astype('string[pyarrow]')"
        )

    # 2. SETUP: reference tables, control row, choose target slot
    async def _setup() -> Tuple[Dict[str, int], int, str, Optional[str]]:
        conn = await asyncpg.connect(**pg_config, command_timeout=3600)
        try:
            # shared reference tables
            await conn.execute(f"""
                CREATE TABLE IF NOT EXISTS {schema}.pyissue_batch_metadata_arg (
                    metadata_id      INT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
                    last_update_dt   TIMESTAMP NOT NULL,
                    posting_date_key INT       NOT NULL
                )
            """)
            await conn.execute(f"""
                CREATE TABLE IF NOT EXISTS {schema}.pygroup_ref_arg (
                    pygroup_id   SMALLINT PRIMARY KEY,
                    pyissue      VARCHAR  NOT NULL,
                    pygroup_name VARCHAR  NOT NULL
                )
            """)
            await conn.execute(f"""
                CREATE UNIQUE INDEX IF NOT EXISTS uix_pygroup_ref_pyissue_name
                    ON {schema}.pygroup_ref_arg (pyissue, pygroup_name)
            """)
            await conn.execute(_DDL_CONTROL.format(schema=schema))

            # make sure the view name is not taken by a real table
            kind = await conn.fetchval(
                "SELECT c.relkind FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = $1 AND c.relname = $2",
                schema, view,
            )
            if kind is not None:
                # asyncpg returns the "char" type as bytes, e.g. b'v'
                kind_s = kind.decode() if isinstance(kind, (bytes, bytearray)) else str(kind)
                if kind_s != "v":
                    raise RuntimeError(
                        f"{schema}.{view} already exists as relkind "
                        f"'{kind_s}', not a view. Ping-pong needs that name "
                        f"for the view - rename or drop the object first."
                    )

            # both slots must exist
            unlog = "UNLOGGED " if unlogged_slots else ""
            for t in (tbl_pri, tbl_sec):
                await conn.execute(
                    f"CREATE {unlog}TABLE IF NOT EXISTS {schema}.{t} ({_COLS_DDL})"
                )

            # control row
            await conn.execute(
                f"""INSERT INTO {schema}.pyissue_slot_control_arg (pyissue, status)
                    VALUES ($1, 'init') ON CONFLICT (pyissue) DO NOTHING""",
                pyissue_name,
            )
            ctl = await conn.fetchrow(
                f"SELECT * FROM {schema}.pyissue_slot_control_arg WHERE pyissue = $1",
                pyissue_name,
            )
            active = ctl["active_slot"]

            # CORE RULE: write to whichever slot is NOT active.
            # On the very first run nothing is active yet, so use primary.
            if force_slot:
                target_slot = force_slot
            elif active == "primary":
                target_slot = "secondary"
            else:
                target_slot = "primary"

            await conn.execute(
                f"""UPDATE {schema}.pyissue_slot_control_arg
                    SET status = 'loading', last_error = NULL, updated_at = now()
                    WHERE pyissue = $1""",
                pyissue_name,
            )

            # upsert pygroup_ref
            existing = await conn.fetch(
                f"SELECT pygroup_id, pyissue, pygroup_name "
                f"FROM {schema}.pygroup_ref_arg"
            )
            ref_map = {(r["pyissue"], r["pygroup_name"]): r["pygroup_id"]
                       for r in existing}
            max_id  = max((r["pygroup_id"] for r in existing), default=0)

            to_insert = []
            for name in propensity_cols.values():
                if (pyissue_name, name) not in ref_map:
                    max_id += 1
                    to_insert.append((max_id, pyissue_name, name))
                    ref_map[(pyissue_name, name)] = max_id
            if to_insert:
                await conn.executemany(
                    f"""INSERT INTO {schema}.pygroup_ref_arg
                            (pygroup_id, pyissue, pygroup_name)
                        VALUES ($1, $2, $3) ON CONFLICT DO NOTHING""",
                    to_insert,
                )
            pg_map = {name: ref_map[(pyissue_name, name)]
                      for name in propensity_cols.values()}

            # batch metadata
            meta_id = await conn.fetchval(
                f"""INSERT INTO {schema}.pyissue_batch_metadata_arg
                        (last_update_dt, posting_date_key)
                    VALUES ($1, $2) RETURNING metadata_id""",
                last_update_dt, posting_date_key,
            )

            # prepare target slot: truncate and drop its index
            target_table = f"{view}_{target_slot}"
            await conn.execute(f"TRUNCATE TABLE {schema}.{target_table}")
            if index_cols:
                await conn.execute(
                    f"DROP INDEX IF EXISTS {schema}.idx_{target_table}"
                )

            return pg_map, meta_id, target_slot, active
        finally:
            await conn.close()

    t0 = time.time()
    pygroup_map, metadata_id, target_slot, prev_active = asyncio.run(_setup())
    target_table = f"{view}_{target_slot}"
    timings["setup"] = time.time() - t0

    if verbose:
        log.info(f"{'=' * 62}")
        log.info(f" PING-PONG LOAD  pyissue = '{pyissue_name}'")
        log.info(f" View          : {schema}.{view}")
        log.info(f" Active slot   : {prev_active or '(none yet)'}")
        log.info(f" Target slot   : {target_slot}  -> {schema}.{target_table}")
        log.info(f" Wide rows     : {n_wide:,}  -> long : "
              f"{n_wide * len(propensity_cols):,}")
        log.info(f" Processes     : {n_processes}  |  batch : {batch_size:,}")
        log.info(f"{'=' * 62}")
        log.info(f"[OK] setup done ({timings['setup']:.1f}s)")
        log.info(f"   metadata_id = {metadata_id}")
        log.info(f"   pygroup_map = {pygroup_map}")

    # 3. PARALLEL COPY INTO TARGET SLOT
    async def _mark_failed(msg: str) -> None:
        conn = await asyncpg.connect(**pg_config, command_timeout=600)
        try:
            await conn.execute(
                f"""UPDATE {schema}.pyissue_slot_control_arg
                    SET status = 'failed', last_error = $2, updated_at = now()
                    WHERE pyissue = $1""",
                pyissue_name, msg[:2000],
            )
        finally:
            await conn.close()

    try:
        _SHARED.update({
            "df"              : df_wide,
            "pg_config"       : pg_config,
            "schema"          : schema,
            "target_table"    : target_table,
            "cust_col"        : cust_col,
            "propensity_cols" : propensity_cols,
            "pygroup_map"     : pygroup_map,
            "metadata_id"     : metadata_id,
            "batch_size"      : batch_size,
            "verbose"         : verbose,
        })

        n_chunks   = max(n_processes * chunks_per_process, 1)
        chunk_rows = -(-n_wide // n_chunks)
        payloads: List[Tuple[int, int, int]] = [
            (i, min(i + chunk_rows, n_wide), wid)
            for wid, i in enumerate(range(0, n_wide, chunk_rows), start=1)
        ]

        if verbose:
            log.info(f"COPY into {schema}.{target_table} "
                  f"({len(payloads)} chunks / {n_processes} processes)...")
        t0 = time.time()

        ctx = mp.get_context("fork")
        with ctx.Pool(processes=n_processes) as pool:
            rows_copied = sum(pool.map(_worker_entry, payloads))

        timings["copy"] = time.time() - t0
        rate = rows_copied / timings["copy"] if timings["copy"] else 0
        if verbose:
            log.info(f"[OK] COPY done: {rows_copied:,} rows "
                  f"({timings['copy']:.1f}s, {rate:,.0f} rows/s)")

        # 4. INDEX + ACTIVATION (view swap and control update, one transaction)
        async def _finalize() -> None:
            conn = await asyncpg.connect(**pg_config, command_timeout=28800)
            try:
                await conn.execute("SET synchronous_commit = off")
                await conn.execute(
                    f"SET maintenance_work_mem = '{maintenance_work_mem}'")
                await conn.execute("SET max_parallel_maintenance_workers = 4")

                if index_cols:
                    if verbose:
                        log.info(f"   -> building index ({', '.join(index_cols)})...")
                    await conn.execute(
                        f"CREATE INDEX idx_{target_table} "
                        f"ON {schema}.{target_table} ({', '.join(index_cols)})"
                    )

                if verbose:
                    log.info("   -> ANALYZE...")
                await conn.execute(f"ANALYZE {schema}.{target_table}")

                if verbose:
                    log.info(f"   -> repointing view to {target_slot}...")
                async with conn.transaction():
                    await _swap_view(conn, schema, view, target_table,
                                     lock_timeout, swap_retries, verbose)
                    await conn.execute(
                        f"""UPDATE {schema}.pyissue_slot_control_arg
                            SET active_slot   = $2,
                                {target_slot}_metadata_id = $3,
                                {target_slot}_rows        = $4,
                                status        = 'ok',
                                last_error    = NULL,
                                activated_at  = now(),
                                updated_at    = now()
                            WHERE pyissue = $1""",
                        pyissue_name, target_slot, metadata_id, rows_copied,
                    )
            finally:
                await conn.close()

        if verbose:
            log.info("finalising...")
        t0 = time.time()
        asyncio.run(_finalize())
        timings["finalize"] = time.time() - t0

    except Exception as exc:
        # The view was NOT repointed, so consumers keep reading the old slot.
        asyncio.run(_mark_failed(f"{type(exc).__name__}: {exc}"))
        if verbose:
            log.info(f"[GAGAL] {type(exc).__name__}: {exc}")
            log.info(f"        view {schema}.{view} still points at "
                  f"'{prev_active or 'none'}'; live data is untouched.")
        raise
    finally:
        _SHARED.clear()

    timings["total"] = time.time() - t_all

    if verbose:
        log.info(f"[OK] finalise done ({timings['finalize']:.1f}s)")
        log.info(f"{'=' * 62}")
        log.info(f" DONE - total {timings['total'] / 60:.2f} min")
        log.info(f"   active slot now  : {target_slot}")
        log.info(f"   standby slot     : "
              f"{'secondary' if target_slot == 'primary' else 'primary'}")
        log.info(f"   setup    : {timings['setup']:.1f}s")
        log.info(f"   copy     : {timings['copy']:.1f}s")
        log.info(f"   finalize : {timings['finalize']:.1f}s")
        log.info(f"{'=' * 62}\n")

    return {
        "pyissue"       : pyissue_name,
        "view"          : f"{schema}.{view}",
        "active_slot"   : target_slot,
        "active_table"  : f"{schema}.{target_table}",
        "standby_slot"  : "secondary" if target_slot == "primary" else "primary",
        "previous_slot" : prev_active,
        "metadata_id"   : metadata_id,
        "pygroup_map"   : pygroup_map,
        "rows_wide"     : n_wide,
        "rows_long"     : rows_copied,
        "timings"       : timings,
    }


# ========================================================
#                        ROLLBACK                        #
# ========================================================
def _rollback_impl(
    *,
    pyissue_name: str,
    schema: str,
    pg_config: Dict,
    view_pattern: str = "pyissue_{pyissue}_arg",
    lock_timeout: str = "10s",
    swap_retries: int = 6,
    verbose: bool = True,
) -> Dict:
    """
    Point the view back at the standby slot. Instant, no data is moved.
    Only one step back is possible; calling it twice returns you to start.
    """
    view = view_pattern.format(pyissue=pyissue_name)

    async def _run() -> Dict:
        conn = await asyncpg.connect(**pg_config, command_timeout=3600)
        try:
            ctl = await conn.fetchrow(
                f"SELECT * FROM {schema}.pyissue_slot_control_arg WHERE pyissue = $1",
                pyissue_name,
            )
            if ctl is None:
                raise RuntimeError(
                    f"No control row for pyissue '{pyissue_name}'. "
                    f"Has it ever been loaded?"
                )

            active = ctl["active_slot"]
            if active is None:
                raise RuntimeError(
                    f"pyissue '{pyissue_name}' has no active slot - "
                    f"there is nothing to roll back to."
                )

            other      = "secondary" if active == "primary" else "primary"
            other_meta = ctl[f"{other}_metadata_id"]
            other_rows = ctl[f"{other}_rows"]

            if other_meta is None:
                raise RuntimeError(
                    f"Slot '{other}' has never been populated; rollback "
                    f"aborted. Active slot '{active}' is kept."
                )

            target_table = f"{view}_{other}"

            # make sure the standby table actually holds data
            n = await conn.fetchval(f"SELECT count(*) FROM {schema}.{target_table}")
            if n == 0:
                raise RuntimeError(
                    f"{schema}.{target_table} is empty; rollback aborted."
                )

            if verbose:
                log.info(f"rollback '{pyissue_name}': {active} -> {other}")
                log.info(f"   metadata_id {ctl[f'{active}_metadata_id']} -> {other_meta}")
                log.info(f"   rows        {ctl[f'{active}_rows']:,} -> {n:,}")

            async with conn.transaction():
                await _swap_view(conn, schema, view, target_table,
                                 lock_timeout, swap_retries, verbose)
                await conn.execute(
                    f"""UPDATE {schema}.pyissue_slot_control_arg
                        SET active_slot  = $2,
                            status       = 'rolled_back',
                            activated_at = now(),
                            updated_at   = now()
                        WHERE pyissue = $1""",
                    pyissue_name, other,
                )

            if verbose:
                log.info(f"[OK] view {schema}.{view} now points at {other}")

            return {
                "pyissue"          : pyissue_name,
                "view"             : f"{schema}.{view}",
                "active_slot"      : other,
                "previous_slot"    : active,
                "active_metadata_id": other_meta,
                "rows"             : n,
            }
        finally:
            await conn.close()

    return asyncio.run(_run())


def _status_impl(
    *,
    schema: str,
    pg_config: Dict,
    pyissue_name: Optional[str] = None,
) -> List[Dict]:
    """Return slot status for every pyissue, or just one."""
    async def _run() -> List[Dict]:
        conn = await asyncpg.connect(**pg_config, command_timeout=600)
        try:
            if pyissue_name:
                rows = await conn.fetch(
                    f"SELECT * FROM {schema}.pyissue_slot_control_arg "
                    f"WHERE pyissue = $1", pyissue_name)
            else:
                rows = await conn.fetch(
                    f"SELECT * FROM {schema}.pyissue_slot_control_arg "
                    f"ORDER BY pyissue")
            return [dict(r) for r in rows]
        finally:
            await conn.close()

    return asyncio.run(_run())


# ========================================================
#                    PUBLIC WRAPPERS                     #
# ========================================================
# CDSW/Jupyter already run an event loop, which rejects asyncio.run() from
# sync code. Running on a fresh thread avoids that (the flag is thread-local)
# and keeps the fork away from a live loop.

def _has_running_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def _call(fn, *args, **kwargs):
    call = functools.partial(fn, *args, **kwargs)
    if _has_running_loop():
        with ThreadPoolExecutor(max_workers=1) as ex:
            return ex.submit(call).result()
    return call()


def _defaults(kwargs: Dict, keys: Sequence[str]) -> Dict:
    """Fill anything the caller left out from the YAML config files.

    Explicit arguments always win, so a job can override a single setting
    without copying the whole config.
    """
    if "pg_config" not in kwargs or "schema" not in kwargs:
        db = load_db_config()
        kwargs.setdefault("pg_config", pg_connect_kwargs(db))
        kwargs.setdefault("schema", db["schema"])
    if keys:
        cfg = load_loader_config()
        for k in keys:
            if k in cfg:
                kwargs.setdefault(k, cfg[k])
    return kwargs


_LOADER_KEYS = ("view_pattern", "n_processes", "chunks_per_process",
                "batch_size", "unlogged_slots", "index_cols",
                "maintenance_work_mem", "lock_timeout", "swap_retries",
                "verbose")


def load_pyissue_pingpong(df_wide: pd.DataFrame, **kwargs) -> Dict:
    """Load a batch into the idle slot and activate it."""
    return _call(_load_pingpong_impl, df_wide, **_defaults(kwargs, _LOADER_KEYS))


def rollback_pyissue(**kwargs) -> Dict:
    """Point the view back at the standby slot."""
    return _call(_rollback_impl,
                 **_defaults(kwargs, ("view_pattern", "lock_timeout",
                                      "swap_retries", "verbose")))


def slot_status(**kwargs) -> List[Dict]:
    """Slot status for each pyissue."""
    return _call(_status_impl, **_defaults(kwargs, ()))


async def load_pyissue_pingpong_async(df_wide: pd.DataFrame, **kwargs) -> Dict:
    """Await-able variant, for use inside async code."""
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None, functools.partial(_load_pingpong_impl, df_wide,
                                **_defaults(kwargs, _LOADER_KEYS))
    )


# ========================================================
#                     USAGE EXAMPLE                      #
# ========================================================
# Sample data is built outside the function. Connection and tuning come
# from configs/pg_db_conf.yaml and configs/loader_conf.yaml.

if __name__ == "__main__":
    import numpy as np

    n = 10_000_000
    rng = np.random.default_rng(42)
    df_wide = pd.DataFrame({
        "cust_no": pd.array(
            [f"{i:011d}" for i in range(1, n + 1)], dtype="string[pyarrow]"
        ),
        "AutomotiveLoan":    rng.random(n).astype("float32"),
        "AutomotiveLoanKKB": rng.random(n).astype("float32"),
        "AutomotiveLoanKSM": rng.random(n).astype("float32"),
    })

    result = load_pyissue_pingpong(
        df_wide,
        pyissue_name     = "nurture",
        posting_date_key = 2461245,
        last_update_dt   = datetime(2026, 3, 27, 15, 8, 12),
    )
    print("active slot:", result["active_slot"])
    print(slot_status(pyissue_name="nurture"))

    # rollback_pyissue(pyissue_name="nurture")
