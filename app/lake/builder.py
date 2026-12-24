"""Offline builder for the Delta Lake lakehouse (never imported by the API at startup).

Writes Delta tables from AEOLUS's own data. Run it through `scripts/build_lake.py`.

Tables
    reference_sites       the 40 reference rows of `app/data/reference_sites.json`, loaded in two
                          commits (Delta version 0 = the 30 labelled US wind farms the AI
                          correction was trained on; version 1 = the 10 unlabelled Bangladesh
                          screening sites appended). The two-step load is a staged load, not a
                          claim about the project's history.
    site_quarterly_wind   the same rows reshaped to (code, quarter, mean_ws_ms), long format.
    grid_points           OPTIONAL: your Bay of Bengal grid Parquet, copied as is (version 0).
    era5_monthly          OPTIONAL: your ERA5 monthly Parquet, copied as is (version 0).

Real values only: nothing is filled in. The Bangladesh rows keep their null `actual_*` and
`correction_factor` (they are not measured generation). Optional tables are written only when a
Parquet file is passed; without one the table does not exist (the tools then say so).
"""

import json
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
from deltalake import DeltaTable, write_deltalake

REFERENCE_JSON = Path(__file__).resolve().parents[1] / "data" / "reference_sites.json"

_STR, _F64, _I64, _BOOL = pa.string(), pa.float64(), pa.int64(), pa.bool_()
REFERENCE_SCHEMA = pa.schema(
    [
        ("code", _STR),
        ("name", _STR),
        ("state", _STR),
        ("is_labelled", _BOOL),
        ("lat", _F64),
        ("lon", _F64),
        ("plant_capacity_mw", _F64),
        ("n_turbines", _I64),
        ("hub_height_m", _F64),
        ("rated_power_kw", _F64),
        ("weibull_a", _F64),
        ("weibull_k", _F64),
        ("mean_ws_ms", _F64),
        ("dominant_dir_deg", _F64),
        ("ws_q1", _F64),
        ("ws_q2", _F64),
        ("ws_q3", _F64),
        ("ws_q4", _F64),
        ("monthly_std_ms", _F64),
        ("air_density", _F64),
        ("density_tier", _I64),
        ("physics_aep_mwh", _F64),
        ("physics_cf", _F64),
        ("actual_aep_mwh", _F64),
        ("actual_cf", _F64),
        ("correction_factor", _F64),
        ("source", _STR),
    ]
)
QUARTERLY_SCHEMA = pa.schema([("code", _STR), ("quarter", _STR), ("mean_ws_ms", _F64)])


def flatten_reference_row(row: Mapping[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in row.items() if k != "quarterly_mean_ws"}
    for q, value in (row.get("quarterly_mean_ws") or {}).items():
        out[f"ws_{q}"] = value
    return out


def reference_table(rows: Iterable[Mapping[str, Any]]) -> pa.Table:
    flat = [flatten_reference_row(r) for r in rows]
    return pa.Table.from_pylist(flat, schema=REFERENCE_SCHEMA)


def quarterly_table(rows: Iterable[Mapping[str, Any]]) -> pa.Table:
    long: list[dict[str, Any]] = []
    for r in rows:
        for q, value in (r.get("quarterly_mean_ws") or {}).items():
            long.append({"code": r["code"], "quarter": q, "mean_ws_ms": value})
    return pa.Table.from_pylist(long, schema=QUARTERLY_SCHEMA)


def build_lake(
    out_dir: Path,
    *,
    reference_rows: list[dict[str, Any]] | None = None,
    grid_parquet: Path | None = None,
    era5_parquet: Path | None = None,
) -> dict[str, Any]:
    """Build (or rebuild from scratch) the lakehouse under `out_dir`; return the manifest."""
    rows = reference_rows if reference_rows is not None else json.loads(REFERENCE_JSON.read_text())
    out_dir.mkdir(parents=True, exist_ok=True)
    for stale in out_dir.glob("*/_delta_log"):  # rebuild from scratch: versions restart at 0
        import shutil

        shutil.rmtree(stale.parent)

    us_rows = [r for r in rows if r.get("is_labelled")]
    bd_rows = [r for r in rows if not r.get("is_labelled")]
    ref_path = str(out_dir / "reference_sites")
    write_deltalake(ref_path, reference_table(us_rows), mode="overwrite")
    if bd_rows:
        write_deltalake(ref_path, reference_table(bd_rows), mode="append")
    write_deltalake(str(out_dir / "site_quarterly_wind"), quarterly_table(rows), mode="overwrite")
    for name, source in (("grid_points", grid_parquet), ("era5_monthly", era5_parquet)):
        if source is not None:
            write_deltalake(str(out_dir / name), pq.read_table(source), mode="overwrite")

    manifest = verify_lake(out_dir, expected_rows=len(rows))
    (out_dir / "MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def verify_lake(out_dir: Path, *, expected_rows: int | None = None) -> dict[str, Any]:
    """Check the built tables and describe them (the manifest is taken from the tables)."""
    tables: dict[str, Any] = {}
    for log in sorted(out_dir.glob("*/_delta_log")):
        dt = DeltaTable(str(log.parent))
        arrow = dt.to_pyarrow_table(engine="datafusion")
        tables[log.parent.name] = {"version": dt.version(), "rows": arrow.num_rows}

    ref = tables.get("reference_sites")
    if ref is None:
        raise RuntimeError("reference_sites was not built")
    if expected_rows is not None and ref["rows"] != expected_rows:
        raise RuntimeError(f"reference_sites has {ref['rows']} rows, expected {expected_rows}")
    ref_table = DeltaTable(str(out_dir / "reference_sites")).to_pyarrow_table(engine="datafusion")
    table = ref_table.to_pylist()
    for row in table:
        if not row["is_labelled"] and any(
            row[k] is not None for k in ("actual_aep_mwh", "actual_cf", "correction_factor")
        ):
            raise RuntimeError(f"unlabelled row {row['code']} has measured values")
    return {"built_at": datetime.now(UTC).isoformat(), "tables": tables}
