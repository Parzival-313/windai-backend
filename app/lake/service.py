"""Lakehouse queries: ranking, climatology, history/time travel and guarded read-only SQL.

DuckDB runs the SQL over Arrow tables read by `deltalake`; no DuckDB extension has to be
downloaded at runtime. Every answer names the table versions it used.
"""

import math
import re
import threading
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from app.core.errors import FieldValidationError, LakeUnavailableError, QueryNotAllowedError
from app.lake import reader
from app.schemas.resource import DEMO_DISCLAIMER

MAX_ROWS = 1000
QUERY_TIMEOUT_SECONDS = 5.0
DUCKDB_MEMORY_LIMIT = "256MB"

RANK_METRICS = {
    "mean_ws_ms": "mean wind speed (m/s)",
    "weibull_a": "Weibull scale A (m/s)",
    "monthly_std_ms": "monthly standard deviation of wind speed (m/s)",
    "physics_cf": "physics capacity factor",
    "physics_aep_mwh": "physics annual energy (MWh)",
    "air_density": "air density (kg/m3)",
}

_FORBIDDEN_WORDS = re.compile(
    r"\b(attach|detach|copy|export|import|install|load|pragma|set|reset|call|create|drop|alter|"
    r"insert|update|delete|truncate|replace|merge|vacuum|checkpoint|use|begin|commit|rollback)\b",
    re.IGNORECASE,
)
_FILE_FUNCTIONS = re.compile(
    r"\b(read_\w+|\w+_scan|glob|sniff_csv|parquet_\w+|query|query_table|"
    r"duckdb_\w+|current_setting|getenv)\s*\(",
    re.IGNORECASE,
)
_STARTS_READ_ONLY = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)
_WORD = re.compile(r"[a-z_][a-z0-9_]*")


def _stamp(**extra: Any) -> dict[str, Any]:
    return {"source": "delta", "disclaimer": DEMO_DISCLAIMER, **extra}


def _rows(table: Any) -> list[dict[str, Any]]:
    return table.to_pylist()


def _json_value(value: Any) -> Any:
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, list | tuple):
        return [_json_value(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _json_value(v) for k, v in value.items()}
    return value


def _run(con: Any, sql: str, params: list[Any] | None = None) -> tuple[list[str], list[dict]]:
    """Execute on a DuckDB connection; return (columns, rows as JSON-safe dicts)."""
    cursor = con.execute(sql, params or [])
    columns = [d[0] for d in cursor.description]
    rows = [
        {c: _json_value(v) for c, v in zip(columns, row, strict=True)} for row in cursor.fetchall()
    ]
    return columns, rows


# --- catalogue ----------------------------------------------------------------------------


def list_tables() -> dict[str, Any]:
    names = reader.table_names()
    if not names:
        raise LakeUnavailableError(
            "No lakehouse tables found; run scripts/build_lake.py.",
            details={"path": str(reader.lake_root())},
        )
    tables = [reader.describe(n) for n in names]
    return _stamp(count=len(tables), tables=tables)


def table_history(name: str) -> dict[str, Any]:
    dt = reader.open_table(name)
    history = [
        {
            "version": h.get("version"),
            "timestamp_ms": h.get("timestamp"),
            "operation": h.get("operation"),
            "parameters": h.get("operationParameters"),
            "rows_added": (h.get("operationMetrics") or {}).get("num_added_rows"),
        }
        for h in dt.history()
    ]
    history.sort(key=lambda h: (h["version"] is None, h["version"]))
    return _stamp(table=name, current_version=dt.version(), history=history)


def compare_versions(name: str, from_version: int, to_version: int, *, sample: int = 20) -> dict:
    import duckdb

    a = reader.read_table(name, from_version)
    b = reader.read_table(name, to_version)
    con = duckdb.connect(":memory:")
    try:
        con.register("v_from", a)
        con.register("v_to", b)
        _, added = _run(con, "SELECT * FROM v_to EXCEPT SELECT * FROM v_from")
        _, removed = _run(con, "SELECT * FROM v_from EXCEPT SELECT * FROM v_to")
    finally:
        con.close()
    return _stamp(
        table=name,
        from_version=from_version,
        to_version=to_version,
        rows_from=a.num_rows,
        rows_to=b.num_rows,
        added_count=len(added),
        removed_count=len(removed),
        added_sample=added[:sample],
    )


# --- fixed analytics ------------------------------------------------------------------------


def rank_sites(
    *,
    metric: str = "mean_ws_ms",
    limit: int = 10,
    state: str | None = None,
    labelled: bool | None = None,
    version: int | None = None,
) -> dict[str, Any]:
    if metric not in RANK_METRICS:
        raise FieldValidationError(
            "metric", f"Must be one of {sorted(RANK_METRICS)}.", "literal_error"
        )
    import duckdb

    table = reader.read_table("reference_sites", version)
    con = duckdb.connect(":memory:")
    try:
        con.register("t", table)
        where, params = [], []
        if state:
            where.append("state = ?")
            params.append(state.upper())
        if labelled is not None:
            where.append("is_labelled = ?")
            params.append(labelled)
        clause = f"WHERE {' AND '.join(where)}" if where else ""
        # `metric` is checked against RANK_METRICS above, so interpolating it is safe.
        sql = (
            f"SELECT code, name, state, is_labelled, {metric} AS value FROM t {clause} "
            f"ORDER BY {metric} DESC NULLS LAST, code LIMIT {int(limit)}"
        )
        _, result = _run(con, sql, params)
    finally:
        con.close()
    rows = [{"rank": i + 1, **r} for i, r in enumerate(result)]
    used_version = (
        version if version is not None else reader.open_table("reference_sites").version()
    )
    return _stamp(
        table="reference_sites",
        table_version=used_version,
        metric=metric,
        metric_label=RANK_METRICS[metric],
        count=len(rows),
        results=rows,
    )


def site_climatology(code: str, *, version: int | None = None) -> dict[str, Any]:
    table = reader.read_table("reference_sites", version)
    rows = [r for r in _rows(table) if r["code"] == code]
    if not rows:
        raise LakeUnavailableError(
            f"Reference site '{code}' is not in the lakehouse.",
            details={"code": code},
        )
    r = rows[0]
    return _stamp(
        table="reference_sites",
        code=r["code"],
        name=r["name"],
        state=r["state"],
        is_labelled=r["is_labelled"],
        mean_ws_ms=r["mean_ws_ms"],
        quarterly_mean_ws_ms={q: r[f"ws_{q}"] for q in ("q1", "q2", "q3", "q4")},
        monthly_std_ms=r["monthly_std_ms"],
        weibull_a=r["weibull_a"],
        weibull_k=r["weibull_k"],
        air_density=r["air_density"],
        note=None
        if r["is_labelled"]
        else "Unlabelled screening site: no measured generation exists for it.",
    )


# --- guarded free-form SQL --------------------------------------------------------------------


def validate_sql(sql: str) -> str:
    """Return the single read-only statement, or raise QueryNotAllowedError."""
    text = sql.strip().rstrip(";").strip()
    if not text or ";" in text:
        raise QueryNotAllowedError("Exactly one SQL statement is allowed.")
    if not _STARTS_READ_ONLY.match(text):
        raise QueryNotAllowedError("Only SELECT (or WITH ... SELECT) statements are allowed.")
    stripped = re.sub(r"'(?:[^']|'')*'", "''", text)  # ignore words inside string literals
    if _FORBIDDEN_WORDS.search(stripped) or _FILE_FUNCTIONS.search(stripped):
        raise QueryNotAllowedError(
            "The query uses a statement or function that is not allowed (read-only SQL over "
            "the lakehouse tables only)."
        )
    return text


def query_readonly(
    sql: str, *, versions: dict[str, int] | None = None, limit: int = 200
) -> dict[str, Any]:
    import duckdb

    statement = validate_sql(sql)
    limit = max(1, min(int(limit), MAX_ROWS))
    versions = versions or {}
    wanted = {w for w in _WORD.findall(statement.lower())}
    names = [n for n in reader.table_names() if n in wanted]
    if not names:
        raise QueryNotAllowedError(
            "The query does not reference any lakehouse table.",
            details={"tables": reader.table_names()},
        )
    con = duckdb.connect(":memory:")
    used: dict[str, int] = {}
    try:
        con.execute(f"SET memory_limit='{DUCKDB_MEMORY_LIMIT}'")
        con.execute("SET threads=2")
        for name in names:
            dt = reader.open_table(name, versions.get(name))
            used[name] = dt.version()
            con.register(name, reader.read_table(name, versions.get(name)))
        con.execute("SET enable_external_access=false")
        con.execute("SET lock_configuration=true")
        timer = threading.Timer(QUERY_TIMEOUT_SECONDS, con.interrupt)
        timer.start()
        try:
            columns, rows = _run(con, f"SELECT * FROM ({statement}) LIMIT {limit}")
        except duckdb.InterruptException as exc:
            raise QueryNotAllowedError(
                f"The query exceeded {QUERY_TIMEOUT_SECONDS:.0f} s and was stopped."
            ) from exc
        except duckdb.Error as exc:
            raise QueryNotAllowedError(
                "The query could not be executed.", details={"reason": str(exc)[:200]}
            ) from exc
        finally:
            timer.cancel()
    finally:
        con.close()
    return _stamp(
        table_versions=used,
        row_limit=limit,
        columns=columns,
        count=len(rows),
        rows=rows,
    )
