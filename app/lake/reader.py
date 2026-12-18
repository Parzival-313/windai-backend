"""Read-only access to the Delta Lake lakehouse (runtime side).

Heavy libraries (`deltalake`, `pyarrow`, `duckdb`) are imported inside functions, so an API
process that never touches the lake does not pay their memory at startup.

Failure policy: a missing lake, table or version raises `LakeUnavailableError` (503
LAKE_UNAVAILABLE). Nothing here falls back to loose Parquet files or invented rows.
"""

import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from app.core.config import get_settings
from app.core.errors import LakeUnavailableError

if TYPE_CHECKING:  # pragma: no cover
    import pyarrow as pa
    from deltalake import DeltaTable

_TABLE_NAME = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


def lake_root() -> Path:
    return get_settings().lake_path


def table_names() -> list[str]:
    root = lake_root()
    if not root.is_dir():
        return []
    return sorted(p.parent.name for p in root.glob("*/_delta_log") if p.is_dir())


def status() -> Literal["ok", "down", "not_configured"]:
    """For /health/components: not_configured = no lake directory/tables; down = unreadable."""
    names = table_names()
    if not names:
        return "not_configured"
    try:
        for name in names:
            open_table(name)
        return "ok"
    except LakeUnavailableError:
        return "down"


def open_table(name: str, version: int | None = None) -> "DeltaTable":
    if not _TABLE_NAME.match(name) or name not in table_names():
        raise LakeUnavailableError(
            f"Lakehouse table '{name}' does not exist.",
            details={"table": name, "available": table_names()},
        )
    from deltalake import DeltaTable

    try:
        if version is None:
            return DeltaTable(str(lake_root() / name))
        return DeltaTable(str(lake_root() / name), version=version)
    except Exception as exc:  # noqa: BLE001 - deltalake raises its own non-public errors
        raise LakeUnavailableError(
            f"Lakehouse table '{name}'"
            f"{'' if version is None else f' version {version}'} cannot be read.",
            details={"table": name, "version": version, "reason": str(exc)[:200]},
        ) from exc


def read_table(name: str, version: int | None = None) -> "pa.Table":
    dt = open_table(name, version)
    try:
        return dt.to_pyarrow_table(engine="datafusion")
    except Exception as exc:  # noqa: BLE001
        raise LakeUnavailableError(
            f"Lakehouse table '{name}' cannot be read.",
            details={"table": name, "reason": str(exc)[:200]},
        ) from exc


def describe(name: str) -> dict[str, Any]:
    dt = open_table(name)
    table = read_table(name)
    return {
        "name": name,
        "version": dt.version(),
        "rows": table.num_rows,
        "columns": [{"name": f.name, "type": str(f.type)} for f in table.schema],
    }
