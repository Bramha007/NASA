# Phase 3 – Rail network map

A first map of the DB rail network in Saxony-Anhalt, built from the
DB InfraGO open infrastructure data (`Infrastrukturdaten.gpkg`).
Disruptions are shown only in a prototype with dummy data (`prototype.html`, see section 3).

## 1. Build the map layers (once per DB data release)

```powershell
pip install -e ".[map]"        # geopandas, pyogrio, shapely, pyproj (optional "map" group in pyproject.toml)
python map/build_layers.py --data-status 2026-04-20
```

Reads `../Infrasturcture/Infrastrukturdaten.gpkg`, i.e. the folder next to the repo (change with `--gpkg`), and writes
`map/data/*.geojson` + `metadata.json`. `map/data/` is gitignored: rebuild it, do not commit it. Options:

- `--state Sachsen-Anhalt` – which federal state to keep (default)
- `--buffer-km 30` – also keep everything within 30 km of that state's rail network
- `--data-status` – the release date printed on the map ("Stand" on DB's data description)

When DB publishes a new release: replace the GeoPackage, run the script again, reload the map.

## 2. Open the map

Browsers do not let a page load local data files directly, so start a small local web server
from the repo root (port 8080, because the FastAPI server already uses 8000):

```powershell
python -m http.server 8080
```

then open <http://localhost:8080/map/base_map.html>.

## Layers

| Layer | Source table | One feature = |
| --- | --- | --- |
| Track lines | M1 Streckennetz | one piece of a DB line with the same attributes |
| Second track | M1 Streckennetz (`Gegenrichtungsgleis`) | the opposite-direction track where DB draws it separately |
| Stations / stops / junctions | M1 Betriebsstellen | one operating point (DS100 code), merged across lines |
| Level crossings | M1 Bahnübergänge | one road–rail crossing |
| Bridges | M1 Eisenbahnbrücken | one railway bridge |
| Tunnels | M1 Tunnel | one tunnel (per direction where drawn separately) |

## 3. Disruption prototype (dummy data)

`prototype.html` shows how active disruptions will look on the map. **All events, times, trains and
email texts in it are invented**; real events will come from the Phase 1 + 2 pipeline later.

```bash
python map/prototype/make_dummy_events.py   # builds map/prototype/dummy_events.json from the dummy events + DB tracks
python -m http.server 8080                  # from the repo root
```

then open <http://localhost:8080/map/prototype.html>.

What it shows:

- live mode: each email that arrives shows a notice, a ring on the map and (after "Sound on") a short tone;
  the demo replays Thu 8 Oct 2026 from 13:30 at 60x or 300x speed
- look back: a slider to see the map as it was earlier (it cannot go past the live clock)
- end rules: a final email or a stated end closes an event; without one, it is assumed ended 1 h after
  its expected end, or 4 h after the last email when no end was given (values to agree with NASA)
- ended events stay visible for the last 24 hours or 7 days
- the affected stretch drawn on the DB track (route number + two stations, or route + km) and a circle where it happened
- colour by effect: no service, reduced service, delays; dashed for planned works; grey once ended
- a list of disruptions next to the map, filtered by active / planned upcoming / ended
- a detail panel: place, time, lines, operator, network, trains, replacement buses, and the history of all linked emails (or a note that only one email exists)
- each email as anonymised text and as its v2.3 JSON
- optional layer: the places named in the real alert emails (from `scripts/email_locations_by_state.py`)

## 4. Where the emails' disruptions happened (analysis)

`scripts/email_locations_by_state.py` reads the real emails (`../Störmeldungen/Störmeldungen`, top folder only) and the
GeoPackage, finds each sender's "where" field and decides whether the place is in Saxony-Anhalt. About 20 seconds.

```powershell
python scripts/email_locations_by_state.py
```

Writes `data/analysis/` (gitignored): `email_locations.csv`, `locations.csv`, `event_places.geojson`
(the optional layer in `prototype.html`), `check_sample.csv` (50 alerts to check by hand) and `summary.json`.
Running it again overwrites `check_sample.csv`, so save a filled-in copy under another name first.
