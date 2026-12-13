"""Seed ``v2.reference_stations`` from a DS100 CSV (default: ``data/ds100_orte_de.csv``).

Usage:
    python scripts/seed_reference_stations.py
    python scripts/seed_reference_stations.py --csv data/ds100_orte_de.csv
"""

import argparse
import csv
import re
import sys
from pathlib import Path

import psycopg

_SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from nasa_v2.config import get_v2_settings
from nasa_v2.storage import V2Database

_ALIAS_SPLIT_RE = re.compile(r"[|;]")


def _parse_float(value: str | None) -> float | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _parse_aliases(value: str | None) -> list[str] | None:
    text = (value or "").strip()
    if not text:
        return None
    parts = [p.strip() for p in _ALIAS_SPLIT_RE.split(text) if p.strip()]
    return parts or None


def load_station_rows(csv_path: Path) -> list[tuple[str, str, list[str] | None, str | None, float | None, float | None]]:
    """Read and deduplicate DS100 rows from ``csv_path``."""
    deduped: dict[str, tuple[str, str, list[str] | None, str | None, float | None, float | None]] = {}
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            code = (row.get("ds100_code") or "").strip().upper()
            name = (row.get("official_name") or "").strip()
            if not code or not name:
                continue
            lat = _parse_float(row.get("lat"))
            lon = _parse_float(row.get("lon"))
            if lat is None or lon is None:
                lat = lon = None
            state = (row.get("federal_state") or "").strip() or None
            aliases = _parse_aliases(row.get("aliases"))
            deduped[code] = (code, name, aliases, state, lon, lat)
    return list(deduped.values())


def seed_reference_stations(csv_path: Path, *, batch_size: int = 1000) -> int:
    """Upsert all DS100 rows into ``<schema>.reference_stations`` in batches."""
    if not csv_path.is_file():
        raise FileNotFoundError(f"DS100 CSV not found: {csv_path}")

    settings = get_v2_settings()
    db = V2Database(settings.database_url, schema=settings.v2_db_schema)
    db.ensure_schema()

    rows = load_station_rows(csv_path)
    s = db.schema
    sql = f"""
    INSERT INTO {s}.reference_stations (
        ds100_code, official_name, aliases, federal_state, geom
    ) VALUES (
        %s, %s, %s, %s,
        CASE
            WHEN %s::double precision IS NOT NULL AND %s::double precision IS NOT NULL
            THEN ST_SetSRID(ST_MakePoint(%s::double precision, %s::double precision), 4326)
            ELSE NULL
        END
    )
    ON CONFLICT (ds100_code) DO UPDATE SET
        official_name = EXCLUDED.official_name,
        aliases = COALESCE(EXCLUDED.aliases, {s}.reference_stations.aliases),
        federal_state = COALESCE(EXCLUDED.federal_state, {s}.reference_stations.federal_state),
        geom = COALESCE(EXCLUDED.geom, {s}.reference_stations.geom)
    """

    with psycopg.connect(db.database_url, connect_timeout=5) as conn, conn.cursor() as cur:
        for start in range(0, len(rows), batch_size):
            batch = [
                (code, name, aliases, state, lon, lat, lon, lat)
                for code, name, aliases, state, lon, lat in rows[start : start + batch_size]
            ]
            cur.executemany(sql, batch)
        conn.commit()
    return len(rows)


def main() -> None:
    default_csv = Path(__file__).resolve().parents[1] / "data" / "ds100_orte_de.csv"
    parser = argparse.ArgumentParser(description="Seed v2.reference_stations from DS100 CSV.")
    parser.add_argument("--csv", type=Path, default=default_csv, help="Path to ds100_orte_de.csv")
    parser.add_argument("--batch-size", type=int, default=1000, help="Rows per batch (default: 1000)")
    args = parser.parse_args()

    count = seed_reference_stations(args.csv, batch_size=args.batch_size)
    print(f"Seeded {count} DS100 stations into v2.reference_stations from {args.csv}")


if __name__ == "__main__":
    main()
