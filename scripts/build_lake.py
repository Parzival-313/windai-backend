"""Build the Delta Lake lakehouse from AEOLUS data (offline; the API never writes to it).

    python scripts/build_lake.py                                  # reference tables only
    python scripts/build_lake.py --grid-parquet data/bob_grid.parquet \
                                 --era5-parquet data/era5_monthly.parquet

Output: app/data/lake/<table>/ (Delta tables) + app/data/lake/MANIFEST.json.
Optional tables exist only when you pass their Parquet file; nothing is invented.
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.lake.builder import build_lake  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "app" / "data" / "lake")
    parser.add_argument("--grid-parquet", type=Path, help="Bay of Bengal grid points (Parquet)")
    parser.add_argument("--era5-parquet", type=Path, help="ERA5 monthly values (Parquet)")
    args = parser.parse_args()
    for p in (args.grid_parquet, args.era5_parquet):
        if p is not None and not p.is_file():
            print(f"error: {p} does not exist", file=sys.stderr)
            return 2
    manifest = build_lake(args.out, grid_parquet=args.grid_parquet, era5_parquet=args.era5_parquet)
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
