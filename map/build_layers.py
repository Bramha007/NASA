"""Build the map layers for Phase 3 from the DB InfraGO infrastructure GeoPackage.

Reads Infrastrukturdaten.gpkg (EPSG:25832), keeps the features of one federal state
(optionally plus a buffer around it), cleans the columns, converts to WGS84 and writes
one GeoJSON file per layer into map/data/, plus metadata.json describing the build.

Run it again whenever DB publishes a new data release; the map always shows whatever
was built last.

Usage (from the repo root):
    python map/build_layers.py
    python map/build_layers.py --gpkg ../Infrasturcture/Infrastrukturdaten.gpkg --data-status 2026-04-20
    python map/build_layers.py --buffer-km 30        # state + 30 km around it

Needs: pip install geopandas pyogrio shapely pyproj
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyogrio
import shapely

SOURCE_CRS = 25832  # ETRS89 / UTM 32N, metres (used for buffers and lengths)
WEB_CRS = 4326  # WGS84 longitude/latitude (what web maps expect)

# Passenger-relevant operating point types ("Art"); everything else is technical
# (junctions, crossovers, sidings) and hidden on the map by default.
STATION_TYPES = {"Bf", "Bf Abzw", "Bf Üst", "Bft"}
STOP_TYPES = {"Hp", "Hp Bk", "Hp Üst", "Hp Awanst", "Hp Abzw"}


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def km_value(km_part, metres) -> float | None:
    """Turn DB's split kilometre (e.g. 170.9 and 58) into one number (170.958).

    DB writes positions as 'hectometre post + metres', e.g. '170,9 + 58'
    = 58 m after the 170.9 km post. The metres can exceed 100 near km jumps,
    which is why DB keeps the two parts separate.
    """
    if km_part is None or metres is None or pd.isna(km_part) or pd.isna(metres):
        return None
    return round(float(km_part) + float(metres) / 1000.0, 3)


def read_layer(gpkg: Path, layer: str, state: str, area) -> gpd.GeoDataFrame:
    """Read one layer: all features of `state`, or everything intersecting `area`."""
    if area is None:
        return pyogrio.read_dataframe(gpkg, layer=layer, where=f"Bundesland = '{state}'")
    df = pyogrio.read_dataframe(gpkg, layer=layer, bbox=tuple(area.bounds))
    return df[df.intersects(area)].copy()


def to_web(df: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Convert to WGS84 and round coordinates to ~10 cm to keep files small."""
    df = df.to_crs(WEB_CRS)
    df["geometry"] = shapely.set_precision(df.geometry.values, 1e-6)
    return df


def write(df: gpd.GeoDataFrame, out: Path, name: str) -> int:
    path = out / f"{name}.geojson"
    # Overwrite in place (no delete needed); null values stay null in the JSON.
    path.write_text(df.to_json(na="null", drop_id=True, ensure_ascii=False), encoding="utf-8")
    return len(df)


# ---------------------------------------------------------------------------
# one function per layer
# ---------------------------------------------------------------------------

def build_tracks(df: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Rail network ('Streckennetz').

    One row = one piece of a DB line (Strecke) over which all attributes stay the
    same (tracks, electrification, speed). A line is split into many pieces.
    'Richtung' says which geometry the piece is:
      Streckenachse       one line drawn for the whole route (most pieces)
      Richtungsgleis      the track in the direction of increasing km
      Gegenrichtungsgleis the track in the opposite direction
    Where the two tracks run apart (e.g. at stations) DB draws them separately
    instead of the axis. Drawing 'Streckenachse' + 'Richtungsgleis' gives one
    continuous line per route; 'Gegenrichtungsgleis' adds the second track.
    """
    out = gpd.GeoDataFrame(
        {
            "line_number": df["Streckennummer"],
            "line_name": df["Streckenkurzname"],
            "geometry_kind": df["Richtung"],
            "show_by_default": df["Richtung"].isin(["Streckenachse", "Richtungsgleis"]),
            "km_from": [km_value(a, b) for a, b in zip(df["km_von_km"], df["km_von_m"])],
            "km_to": [km_value(a, b) for a, b in zip(df["km_bis_km"], df["km_bis_m"])],
            "km_from_label": df["km_von_l"],
            "km_to_label": df["km_bis_l"],
            "length_km": df["Länge"],
            "tracks": df["Gleisanzahl"],
            "electrification": df["Elektrifizierung"],
            "max_speed": df["Geschwindigkeit"],
            # numeric version for colouring; non-numeric codes such as 'SKVerb' become null
            "max_speed_kmh": pd.to_numeric(df["Geschwindigkeit"].str.extract(r"(\d+)")[0], errors="coerce"),
            "construction_state": df["Bauzustand"],
            "operator_status": df["DB Betrieb"],
            "federal_state": df["Bundesland"],
            "district": df["Kreis"],
        },
        geometry=df.geometry,
        crs=df.crs,
    )
    return out


def build_operating_points(df: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Operational facilities ('Betriebsstellen').

    One row = one operating point ON ONE LINE. A station on several lines appears
    once per line (Magdeburg Hbf: 8 rows), each with its km position on that line.
    For the map we keep ONE point per DS100 code and list all its lines and km.
    """
    df = df.copy()
    df["km"] = [km_value(a, b) for a, b in zip(df["km_lage_km"], df["km_lage_m"])]
    df["line_km"] = df.apply(
        lambda r: f"{r['Streckennummer']}" + (f" @ km {r['km']:.3f}" if r["km"] is not None else ""),
        axis=1,
    )

    def category(art: str) -> str:
        if art in STATION_TYPES:
            return "station"
        if art in STOP_TYPES:
            return "stop"
        return "technical"

    grouped = []
    for code, g in df.groupby("Kürzel", sort=False):
        first = g.iloc[0]
        grouped.append(
            {
                "ds100": code,
                "name": first["Bezeichnung"],
                "type_code": first["Art"],
                "type": first["Art lang"],
                "category": category(first["Art"]),
                "status": first["Betriebszustand"],
                "lines": ", ".join(sorted(set(g["Streckennummer"].astype(str)))),
                "line_positions": "; ".join(g["line_km"]),
                "federal_state": first["Bundesland"],
                "district": first["Kreis"],
                "geometry": first.geometry,
            }
        )
    return gpd.GeoDataFrame(grouped, geometry="geometry", crs=df.crs)


def build_level_crossings(df: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Level crossings ('Bahnübergänge'): one row = one crossing of road and rail."""
    return gpd.GeoDataFrame(
        {
            "name": df["Bezeichnung"],
            "line_number": df["Streckennummer"],
            "km": [km_value(a, b) for a, b in zip(df["km_von_km"], df["km_von_m"])],
            "road_type": df["Straßenart"],
            "protection": df["Technische Sicherung"],
            "district": df["Kreis"],
        },
        geometry=df.geometry,
        crs=df.crs,
    )


def build_bridges(df: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Railway bridges ('Eisenbahnbrücken'): one row = one bridge carrying a track.

    'EÜ' = Eisenbahnüberführung (the railway goes over something);
    'Kreuzungsart' says what it crosses (road, river, other tracks...).
    """
    return gpd.GeoDataFrame(
        {
            "name": df["Bezeichnung"],
            "crosses": df["Kreuzungsart"],
            "length_m": df["Länge"],
            "line_number": df["Streckennummer"],
            "district": df["Kreis"],
        },
        geometry=df.geometry,
        crs=df.crs,
    )


def build_tunnels(df: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """Tunnels: one row = one tunnel (per track direction where drawn separately)."""
    return gpd.GeoDataFrame(
        {
            "name": df["Bezeichnung"],
            "line_number": df["Streckennummer"],
            "length_m": df["Länge"],
            "geometry_kind": df["Richtung"],
            "district": df["Kreis"],
        },
        geometry=df.geometry,
        crs=df.crs,
    )


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main() -> None:
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--gpkg", type=Path, default=here.parent.parent / "Infrasturcture" / "Infrastrukturdaten.gpkg")
    parser.add_argument("--out", type=Path, default=here / "data")
    parser.add_argument("--state", default="Sachsen-Anhalt")
    parser.add_argument("--buffer-km", type=float, default=0.0, help="also include features within this distance of the state")
    parser.add_argument("--data-status", default=None, help="DB release date ('Stand'), e.g. 2026-04-20")
    args = parser.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)

    area = None
    if args.buffer_km > 0:
        # The GeoPackage has no state outline, so the area is built from the state's own
        # rail features: everything within buffer_km of any track or operating point.
        state_tracks = read_layer(args.gpkg, "M1 Streckennetz", args.state, None)
        state_points = read_layer(args.gpkg, "M1 Betriebsstellen", args.state, None)
        core = shapely.union_all(list(state_tracks.geometry) + list(state_points.geometry))
        area = core.buffer(args.buffer_km * 1000)

    counts = {}
    counts["tracks"] = write(to_web(build_tracks(read_layer(args.gpkg, "M1 Streckennetz", args.state, area))), args.out, "tracks")
    counts["operating_points"] = write(
        to_web(build_operating_points(read_layer(args.gpkg, "M1 Betriebsstellen", args.state, area))), args.out, "operating_points"
    )
    counts["level_crossings"] = write(
        to_web(build_level_crossings(read_layer(args.gpkg, "M1 Bahnübergänge", args.state, area))), args.out, "level_crossings"
    )
    counts["bridges"] = write(to_web(build_bridges(read_layer(args.gpkg, "M1 Eisenbahnbrücken", args.state, area))), args.out, "bridges")
    counts["tunnels"] = write(to_web(build_tunnels(read_layer(args.gpkg, "M1 Tunnel", args.state, area))), args.out, "tunnels")

    meta = {
        "source": "DB InfraGO AG, Infrastrukturdaten (Open Data)",
        "source_file": args.gpkg.name,
        "data_status": args.data_status
        or datetime.fromtimestamp(args.gpkg.stat().st_mtime, tz=UTC).date().isoformat(),
        "state": args.state,
        "buffer_km": args.buffer_km,
        "built_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "counts": counts,
    }
    (args.out / "metadata.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
