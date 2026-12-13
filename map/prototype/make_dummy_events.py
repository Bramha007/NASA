"""Build the DUMMY disruption events for the Phase 3 prototype (map/prototype.html).

Everything here is invented to show the design. The events follow the formats of real emails, but no
event, time, train or email text below is real.

What the file shows is the shape the real pipeline will deliver later:
    one EVENT (Phase 2: all emails about the same incident, linked)
      -> several REPORTS (one per email: initial, update, final), each with
           - its v2.3 JSON (enriched, compacted: nulls removed)
           - the anonymised email text
      -> geometry built by code from DB InfraGO data:
           - a point (station, or route + track km)
           - the affected stretch, cut out of the DB track between two stations on the same route

The geometry part is a first sketch of the real "geometry builder": route number + km, or two stations
on the same route, gives a piece of track.

Usage (from the repo root, after map/build_layers.py has run):
    python map/prototype/make_dummy_events.py
Writes map/prototype/dummy_events.json
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

import shapely
from shapely.geometry import LineString, MultiLineString, Point, shape
from shapely.ops import linemerge, substring

HERE = Path(__file__).resolve().parent
DATA = HERE.parent / "data"
GPKG = HERE.parents[2] / "Infrasturcture" / "Infrastrukturdaten.gpkg"

# ---------------------------------------------------------------------------
# DB data: stations and tracks
# ---------------------------------------------------------------------------
points = json.loads((DATA / "operating_points.geojson").read_text(encoding="utf-8"))["features"]
tracks = json.loads((DATA / "tracks.geojson").read_text(encoding="utf-8"))["features"]
STATIONS = {f["properties"]["ds100"]: f for f in points}


def city_of(name: str, district: str | None) -> str:
    """Enriched field `city` (a guess: the DB file has no municipality column).
    1. The district is a Kreisfreie Stadt (a city that is its own district): that city.
       Magdeburg-Herrenkrug -> Magdeburg, Halle-Trotha -> Halle (Saale).
    2. Otherwise the station name without railway additions (Hbf, Hauptbahnhof, Bf, bracket notes).
       Stendal Hauptbahnhof -> Stendal, Burg (b Magdeburg) -> Burg, Güsen (Kr Genthin) -> Güsen."""
    if district and district.startswith("Kreisfreie Stadt "):
        return district.removeprefix("Kreisfreie Stadt ")
    town = re.sub(r"\s*\((?:b|Kr|bei)\s[^)]*\)", "", name)
    town = re.sub(r"\s+(Hbf|Hauptbahnhof|Bf|Pbf)\b.*$", "", town)
    return town.strip()


def station(code: str) -> dict:
    """Station object as the enriched v2.3 JSON writes it (code, name, lat, lon, state, district, city)."""
    if code in STATIONS:
        f = STATIONS[code]
        lon, lat = f["geometry"]["coordinates"]
        p = f["properties"]
        name, state, district = p["name"], p["federal_state"], p.get("district")
    else:
        # outside Saxony-Anhalt: not in our map files, so read it from the full DB file
        c = sqlite3.connect(GPKG)
        name, state, district, lon, lat = c.execute(
            'select Bezeichnung, Bundesland, Kreis, "Geographische Länge (EPSG 4326)", "Geographische Breite (EPSG 4326)" '
            'from "M1 Betriebsstellen" where "Kürzel" = ? limit 1', (code,)).fetchone()
    return {"code": code, "name": name, "lat": round(lat, 4), "lon": round(lon, 4), "state": state,
            "district": district, "city": city_of(name, district)}


def km_on_route(code: str, route: str) -> float | None:
    """Position of a station on a route, from the 'line_positions' text ('6110 @ km 136.680; ...')."""
    m = re.search(rf"\b{route} @ km (-?[\d.]+)", STATIONS[code]["properties"]["line_positions"])
    return float(m.group(1)) if m else None


def route_pieces(route: str):
    return [f for f in tracks if str(f["properties"]["line_number"]) == route and f["properties"]["show_by_default"]]


def point_at_km(route: str, km: float) -> list[float]:
    """Linear referencing: the spot at `km` on `route` (interpolated inside the track piece)."""
    for f in route_pieces(route):
        p = f["properties"]
        if p["km_from"] is not None and min(p["km_from"], p["km_to"]) <= km <= max(p["km_from"], p["km_to"]):
            line = linemerge(shape(f["geometry"]))
            line = max(line.geoms, key=lambda g: g.length) if isinstance(line, MultiLineString) else line
            frac = (km - p["km_from"]) / (p["km_to"] - p["km_from"]) if p["km_to"] != p["km_from"] else 0
            pt = line.interpolate(frac, normalized=True)
            return [round(pt.x, 6), round(pt.y, 6)]
    raise ValueError(f"km {km} not found on route {route}")


def stretch(route: str, a: str, b: str) -> list[list[float]]:
    """The track between stations a and b on `route`, as a list of [lon, lat]."""
    ka, kb = km_on_route(a, route), km_on_route(b, route)
    pieces = route_pieces(route)
    if ka is not None and kb is not None:  # keep only the pieces between the two km (plus a margin)
        lo, hi = min(ka, kb) - 0.5, max(ka, kb) + 0.5
        pieces = [f for f in pieces if f["properties"]["km_from"] is not None
                  and max(f["properties"]["km_from"], f["properties"]["km_to"]) >= lo
                  and min(f["properties"]["km_from"], f["properties"]["km_to"]) <= hi]
    merged = linemerge(shapely.union_all([shape(f["geometry"]) for f in pieces]))
    parts = list(merged.geoms) if isinstance(merged, MultiLineString) else [merged]
    pa, pb = (Point(STATIONS[c]["geometry"]["coordinates"]) for c in (a, b))
    best = min(parts, key=lambda g: g.distance(pa) + g.distance(pb))
    d1, d2 = sorted((best.project(pa), best.project(pb)))
    cut = substring(best, d1, d2)
    return [[round(x, 6), round(y, 6)] for x, y in cut.coords]


# ---------------------------------------------------------------------------
# helpers to write v2.3 JSON (enriched, compact: no null / empty values)
# ---------------------------------------------------------------------------

def compact(v):
    if isinstance(v, dict):
        out = {k: compact(x) for k, x in v.items()}
        return {k: x for k, x in out.items() if x not in (None, [], {}, "")}
    if isinstance(v, list):
        return [compact(x) for x in v if compact(x) not in (None, [], {}, "")]
    return v


def train(number, effect, a=None, b=None, line=None, delay=None, date="2026-10-08"):
    return {"train_number": number, "line": line, "date": date, "effect": effect,
            "from": station(a) if a else None, "to": station(b) if b else None, "delay_minutes": delay}


def section(a, b, effect, line=None):
    return {"line": line, "from": station(a), "to": station(b), "effect": effect}


def report(email_id, received, subject, category, stage, summary, operator, network, case_id, disruption,
           email_text, has_attachments=False, attachments=None):
    js = {
        "schema_version": "2.3",
        "email": {"email_id": email_id, "received_at": received, "subject": subject,
                  "has_attachments": has_attachments, "subject_category": category},
        "email_type": "planned_works" if disruption.get("planned") else "disruption_report",
        "summary": summary, "operator": operator, "network": network, "case_id": case_id,
        "report_stage": stage, "disruptions": [disruption], "attachments": attachments or [],
    }
    return {"email_id": email_id, "received_at": received, "report_stage": stage, "summary": summary,
            "email_text": email_text.strip("\n"), "json": compact(js)}


def disruption(**kw):
    d = {"source": "body", "planned": False, "end_kind": "unknown", "lines": [], "affected_sections": [],
         "trains": [], "replacement_services": [], "notes": []}
    d.update(kw)
    loc = d.get("location")
    d["in_saxony_anhalt"] = bool(loc and loc.get("state") == "Sachsen-Anhalt") or any(
        s["from"]["state"] == "Sachsen-Anhalt" or s["to"]["state"] == "Sachsen-Anhalt" for s in d["affected_sections"])
    if d.get("trains"):
        d.setdefault("trains_affected_count", len(d["trains"]))
    if d.get("start_time") and d.get("end_time") and d.get("start_date") == d.get("end_date"):
        h1, m1 = map(int, d["start_time"].split(":"))
        h2, m2 = map(int, d["end_time"].split(":"))
        d["duration_minutes"] = (h2 * 60 + m2) - (h1 * 60 + m1)
    order = ["source", "planned", "start_date", "start_time", "end_date", "end_time", "end_kind", "time_pattern",
             "duration_minutes", "location", "track_km", "in_saxony_anhalt", "lines", "affected_sections", "cause",
             "impact_summary", "trains", "trains_affected_count", "vehicles", "replacement_services", "notes"]
    return {k: d[k] for k in order if k in d}   # same key order as the v2.3 field definitions


SIGN_DB = "\nMit freundlichen Grüßen\n[NAME]\nZentrale Leitstelle Leipzig\nTel. [PHONE]"

# ---------------------------------------------------------------------------
# the dummy events
# ---------------------------------------------------------------------------
events = []

# 1 -- Magdeburg-Herrenkrug - Biederitz: line closed after a strong impact (based on the v2.3 example email)
loc = station("LMHR")
base = {"start_date": "2026-10-08", "start_time": "13:40", "location": loc, "track_km": "135,4", "lines": ["RB40", "RE13"],
        "cause": {"text": "16421 meldet zwischen LMHR und LBZ einen starken Schlag km 135,4", "short": "Strong impact felt on track"}}
t2 = [train("16423", "partially_cancelled", "LM", "LBU"), train("16422", "partially_cancelled", "LBU", "LM")]
t6 = t2 + [train("16425", "partially_cancelled", "LM", "LBU"), train("16424", "partially_cancelled", "LBU", "LM"),
           train("16122", "partially_cancelled", "LGO", "LM"), train("16123", "partially_cancelled", "LM", "LGO")]
bus = [{"type": "bus", "type_original": "BNV", "from": station("LGO"), "to": station("LMN"), "start_time": "16:00", "status": "ordered"}]
events.append({
    "event_id": "EV-0001", "kind": "unplanned",
    "geometry": {"point": point_at_km("6110", 135.4), "point_how": "route 6110, track km 135.4",
                 "stretch": stretch("6110", "LMHR", "LBZ"), "stretch_how": "route 6110 between LMHR and LBZ"},
    "reports": [
        report("d1-0001", "2026-10-08T13:52:00+02:00", "NASA-Meldung der Zentralen Leitstelle Leipzig zu Behinderungen im Regionalverkehr der DB Regio Südost",
               "A1 DB Leitstelle Leipzig", "initial", "Strong impact felt on the track between Magdeburg-Herrenkrug and Biederitz; line closed for inspection.",
               "DB Regio Südost", "MDSB II", None,
               disruption(**base, affected_sections=[section("LMHR", "LBZ", "closed")], trains=t2, end_kind="unknown"),
               """RSO Meldung an Aufgabenträger MDSB 2 Region Südost
Erstmeldung an Aufgabenträger
Datum/Uhrzeit: 08.10.2026 / 13:40 Uhr
Ort: Magdeburg-Herrenkrug
Hergang/Ursache: 16421 meldet zwischen LMHR und LBZ einen starken Schlag km 135,4
Betroffene Züge: RB40, RE13
Vsl. Dauer der Einschränkung: offen
Auswirkungen und Maßnahmen: Sperrung LMHR - LBZ, Notfallmanager unterwegs
TA 16423 LM - LBU / TA 16422 LBU - LM""" + SIGN_DB),
        report("d1-0002", "2026-10-08T14:41:00+02:00", "NASA-Meldung der Zentralen Leitstelle Leipzig zu Behinderungen im Regionalverkehr der DB Regio Südost",
               "A1 DB Leitstelle Leipzig", "update", "Line Magdeburg-Herrenkrug - Biederitz still closed; six trains partially cancelled, replacement bus ordered.",
               "DB Regio Südost", "MDSB II", None,
               disruption(**base, end_date="2026-10-08", end_time="16:05", end_kind="expected",
                          affected_sections=[section("LMHR", "LBZ", "closed")], trains=t6, replacement_services=bus),
               """RSO Meldung an Aufgabenträger MDSB 2 Region Südost
Zwischenmeldung an Aufgabenträger
Datum/Uhrzeit: 08.10.2026 / 13:40 Uhr
Ort: Magdeburg-Herrenkrug
Hergang/Ursache: 16421 meldet zwischen LMHR und LBZ einen starken Schlag km 135,4
Betroffene Züge: RB40, RE13
Vsl. Dauer der Einschränkung: bis ca. 16:05 Uhr
Auswirkungen und Maßnahmen: Sperrung LMHR - LBZ besteht weiter, Begehung durch Notfallmanager
TA 16423 LM - LBU / TA 16422 LBU - LM / TA 16425 LM - LBU / TA 16424 LBU - LM
TA 16122 LGO - LM / TA 16123 LM - LGO
BNV LGO - LMN ab 16:00 Uhr bestellt""" + SIGN_DB),
        report("d1-0003", "2026-10-08T16:12:00+02:00", "NASA-Meldung der Zentralen Leitstelle Leipzig zu Behinderungen im Regionalverkehr der DB Regio Südost",
               "A1 DB Leitstelle Leipzig", "final", "Track Magdeburg-Herrenkrug - Biederitz inspected, no damage found; line reopened at 16:05.",
               "DB Regio Südost", "MDSB II", None,
               disruption(**base, end_date="2026-10-08", end_time="16:05", end_kind="actual",
                          affected_sections=[section("LMHR", "LBZ", "closed")], trains=t6, replacement_services=bus,
                          impact_summary="Track inspected by the emergency manager, no visible damage"),
               """RSO Meldung an Aufgabenträger MDSB 2 Region Südost
Endmeldung an Aufgabenträger
Datum/Uhrzeit: 08.10.2026 / 13:40 Uhr
Ort: Magdeburg-Herrenkrug
Hergang/Ursache: 16421 meldet zwischen LMHR und LBZ einen starken Schlag km 135,4
Betroffene Züge: RB40, RE13
Vsl. Dauer der Einschränkung: beendet 16:05 Uhr
Auswirkungen und Maßnahmen: Begehung ohne Befund, Strecke ab 16:05 Uhr wieder frei
TA 16423 LM - LBU / TA 16422 LBU - LM / TA 16425 LM - LBU / TA 16424 LBU - LM
TA 16122 LGO - LM / TA 16123 LM - LGO""" + SIGN_DB),
    ]})

# 2 -- Halle (Saale) Hbf - Halle-Trotha: signal box fault, S5 delays (two single notices linked in Phase 2)
c2 = {"text": "Stellwerksstörung", "short": "Signal box fault", "category_original": "Störung an Stellwerk"}
events.append({
    "event_id": "EV-0002", "kind": "unplanned",
    "geometry": {"stretch": stretch("6344", "LH", "LHT"), "stretch_how": "route 6344 between LH and LHT",
                 "point": None, "point_how": "middle of the affected stretch (no place given)"},
    "reports": [
        report("d2-0001", "2026-10-08T14:12:00+02:00", "Verspätungsmeldung Linie S5 Netz MDSB", "A5 Länderbahn", "single",
               "S5 train 26931 about 20 minutes late between Halle (Saale) Hbf and Halle-Trotha after a signal box fault.",
               "Die Länderbahn", "MDSB", None,
               disruption(start_date="2026-10-08", start_time="14:05", lines=["S5"], cause=c2,
                          affected_sections=[section("LH", "LHT", "delayed", "S5")],
                          trains=[train("26931", "delayed", "LH", "LHT", "S5", 20)]),
               """Sehr geehrte Damen und Herren,
wir geben Ihnen Kenntnis von einer Störung der aktuellen Betriebslage im Netz MDSB
auf der Linie S5
►► Störungstag: 08.10.2026, ab 14:05 Uhr
Ursache: Störung an Stellwerk
Beim Zug 26931 zwischen dem Bahnhof LH (Halle(Saale)Hbf) und dem Bahnhof LHT (Halle-Trotha)
kommt es zu Verspätungen von 20 Minuten.
Beeinträchtigungen/Maßnahmen: --
◄◄ Ende der Störung:
Mit freundlichen Grüßen
[NAME]"""),
        report("d2-0002", "2026-10-08T14:47:00+02:00", "Verspätungsmeldung Linie S5 Netz MDSB", "A5 Länderbahn", "single",
               "S5 train 26935 about 25 minutes late between Halle (Saale) Hbf and Halle-Trotha; signal box fault continues.",
               "Die Länderbahn", "MDSB", None,
               disruption(start_date="2026-10-08", start_time="14:05", lines=["S5"], cause=c2,
                          affected_sections=[section("LH", "LHT", "delayed", "S5")],
                          trains=[train("26935", "delayed", "LH", "LHT", "S5", 25)]),
               """Sehr geehrte Damen und Herren,
wir geben Ihnen Kenntnis von einer Störung der aktuellen Betriebslage im Netz MDSB
auf der Linie S5
►► Störungstag: 08.10.2026, ab 14:05 Uhr
Ursache: Störung an Stellwerk
Beim Zug 26935 zwischen dem Bahnhof LH (Halle(Saale)Hbf) und dem Bahnhof LHT (Halle-Trotha)
kommt es zu Verspätungen von 25 Minuten.
Beeinträchtigungen/Maßnahmen: --
◄◄ Ende der Störung:
Mit freundlichen Grüßen
[NAME]"""),
    ]})

# 3 -- Sangerhausen - Lutherstadt Eisleben: persons on the track, line closed (Abellio thread)
c3 = {"text": "Personen im Gleis", "short": "Persons on the track", "category_original": "Sonstige Einwirkungen Dritter"}
sev3 = [{"type": "bus", "type_original": "SEV", "line": "RE9", "from": station("USG"), "to": station("LEL"), "status": "ordered"}]
events.append({
    "event_id": "EV-0003", "kind": "unplanned",
    "geometry": {"stretch": stretch("6343", "USG", "LEL"), "stretch_how": "route 6343 between USG and LEL",
                 "point": None, "point_how": "middle of the affected stretch (no place given)"},
    "reports": [
        report("d3-0001", "2026-10-08T15:18:00+02:00", "LB-ABRMD: 10531-1 Erstmeldung", "A3 Abellio", "initial",
               "Line Sangerhausen - Lutherstadt Eisleben closed because of persons on the track; RE9 trains end early.",
               "Abellio Rail Mitteldeutschland", "STS", "10531",
               disruption(start_date="2026-10-08", start_time="15:10", end_date="2026-10-08", end_time="16:30", end_kind="expected",
                          lines=["RE9"], cause=c3, affected_sections=[section("USG", "LEL", "closed", "RE9")],
                          trains=[train("74622", "partially_cancelled", "LEL", "USG", "RE9"),
                                  train("74627", "partially_cancelled", "USG", "LEL", "RE9")]),
               """Sehr geehrte Damen und Herren,
hiermit informieren wir Sie über eine Betriebsstörung im Bereich der Abellio Rail Mitteldeutschland:
Störung am: 08.10.2026 15:10:00
Bezeichnung: Personen im Gleis
(vsl.) Dauer der Störung bis: 08.10.2026 16:30:00
Betriebsstörung:
Aufgrund einer Störung im Betriebsablauf kommt es auf den genannten Streckenabschnitten zu Abweichungen vom Fahrplan.
Betroffener Abschnitt / Bahnhof: Linie | Strecke von | Strecke nach
RE9 | Abellio operativ | USG Sangerhausen | LEL Lutherstadt Eisleben
Mit freundlichen Grüßen
[NAME]"""),
        report("d3-0002", "2026-10-08T15:58:00+02:00", "LB-ABRMD: 10531-2 Zwischenmeldung", "A3 Abellio", "update",
               "Closure Sangerhausen - Lutherstadt Eisleben extended to about 17:15; replacement buses ordered.",
               "Abellio Rail Mitteldeutschland", "STS", "10531",
               disruption(start_date="2026-10-08", start_time="15:10", end_date="2026-10-08", end_time="17:15", end_kind="expected",
                          lines=["RE9"], cause=c3, affected_sections=[section("USG", "LEL", "closed", "RE9")],
                          trains=[train("74622", "partially_cancelled", "LEL", "USG", "RE9"),
                                  train("74627", "partially_cancelled", "USG", "LEL", "RE9"),
                                  train("74624", "partially_cancelled", "LEL", "USG", "RE9")],
                          replacement_services=sev3),
               """Sehr geehrte Damen und Herren,
hiermit informieren wir Sie über eine Betriebsstörung im Bereich der Abellio Rail Mitteldeutschland:
Störung am: 08.10.2026 15:10:00
Bezeichnung: Personen im Gleis
(vsl.) Dauer der Störung bis: 08.10.2026 17:15:00
Betriebsstörung:
Polizeieinsatz dauert an. SEV zwischen Sangerhausen und Lutherstadt Eisleben ist bestellt.
Betroffener Abschnitt / Bahnhof: Linie | Strecke von | Strecke nach
RE9 | Abellio operativ | USG Sangerhausen | LEL Lutherstadt Eisleben
Mit freundlichen Grüßen
[NAME]"""),
    ]})

# 4 -- Stendal - Tangermünde: trains cancelled for lack of staff (HANS, evening)
c4 = {"text": "Personal (EVU)", "short": "Staff shortage", "category_original": "Personal (EVU)"}
events.append({
    "event_id": "EV-0004", "kind": "unplanned",
    "geometry": {"stretch": stretch("6894", "LS", "LTM"), "stretch_how": "route 6894 between LS and LTM",
                 "point": None, "point_how": "middle of the affected stretch (no place given)"},
    "reports": [
        report("d4-0001", "2026-10-08T20:58:00+02:00", "SPNV (Elbe-Altmark) Zugnummer: 76456: Zugausfall aufgrund von Personal (EVU)",
               "A6 HANS Elbe-Altmark", "single", "Train 76456 Tangermünde - Stendal cancelled because no staff is available.",
               "HANSeatische Eisenbahn", "Elbe-Altmark", "679805",
               disruption(start_date="2026-10-08", start_time="21:09", cause=c4,
                          affected_sections=[section("LTM", "LS", "cancelled")],
                          trains=[train("76456", "cancelled", "LTM", "LS")]),
               """Sehr geehrte Damen und Herren,
anbei erhalten Sie folgende Nachricht aus dem Lagebericht der HANSeatischen Eisenbahn GmbH.
Vorgang: 679805
Kategorie: Zugausfall
Zugnummer: 76456
Datum / Uhrzeit des Ereignisses: 08.10.2026 / 21:09
von Betriebsstelle: LTM (Tangermünde)
nach Betriebsstelle: LS (Stendal Hbf)
Ersatzverkehr von: kann nicht eingerichtet werden
Ersatzverkehr bis: kann nicht eingerichtet werden
Maßnahme / Prognose: --"""),
        report("d4-0002", "2026-10-08T21:20:00+02:00", "SPNV (Elbe-Altmark) Zugnummer: 76459: Zugausfall aufgrund von Personal (EVU)",
               "A6 HANS Elbe-Altmark", "single", "Train 76459 Stendal - Tangermünde cancelled because no staff is available.",
               "HANSeatische Eisenbahn", "Elbe-Altmark", "679806",
               disruption(start_date="2026-10-08", start_time="21:37", end_date="2026-10-08", end_time="22:15", end_kind="expected",
                          cause=c4, affected_sections=[section("LS", "LTM", "cancelled")],
                          trains=[train("76459", "cancelled", "LS", "LTM")]),
               """Sehr geehrte Damen und Herren,
anbei erhalten Sie folgende Nachricht aus dem Lagebericht der HANSeatischen Eisenbahn GmbH.
Vorgang: 679806
Kategorie: Zugausfall
Zugnummer: 76459
Datum / Uhrzeit des Ereignisses: 08.10.2026 / 21:37
von Betriebsstelle: LS (Stendal Hbf)
nach Betriebsstelle: LTM (Tangermünde)
Ersatzverkehr von: kann nicht eingerichtet werden
Ersatzverkehr bis: kann nicht eingerichtet werden
Maßnahme / Prognose: --"""),
    ]})

# 5 -- Burg - Güsen: planned track works, single-track operation on the RE1 (announced a week earlier)
events.append({
    "event_id": "EV-0005", "kind": "planned",
    "geometry": {"stretch": stretch("6110", "LBU", "LGSN"), "stretch_how": "route 6110 between LBU and LGSN",
                 "point": None, "point_how": "middle of the affected stretch (no place given)"},
    "reports": [
        report("d5-0001", "2026-10-01T10:30:00+02:00", "ODEG Fahrgastinformation RE1 Bauarbeiten Burg - Güsen",
               "B1 Planned works", "single", "Planned track works between Burg and Güsen: single-track operation, RE1 trains 5 to 10 minutes late.",
               "ODEG", "NES", None,
               disruption(source="attachment:Fahrgastinformation_RE1_Burg_Guesen.pdf", planned=True,
                          start_date="2026-10-07", start_time="20:00", end_date="2026-10-09", end_time="04:00", end_kind="expected",
                          lines=["RE1"], cause={"text": "Gleisbauarbeiten", "short": "Track works"},
                          affected_sections=[section("LBU", "LGSN", "single_track", "RE1")],
                          impact_summary="RE1 trains run 5 to 10 minutes later in both directions"),
               """Sehr geehrte Damen und Herren,
anbei erhalten Sie die Fahrgastinformation zu Bauarbeiten auf der Linie RE1.
Zeitraum: 07.10.2026, 20:00 Uhr bis 09.10.2026, 04:00 Uhr
Abschnitt: Burg (b Magdeburg) - Güsen
Wegen Gleisbauarbeiten ist der Abschnitt nur eingleisig befahrbar. Die Züge der Linie RE1 verkehren
in beiden Richtungen 5 bis 10 Minuten später. Details entnehmen Sie bitte der angehängten PDF-Datei.
Mit freundlichen Grüßen
[NAME]
ODEG Fahrgastinformation""", has_attachments=True,
               attachments=[{"filename": "Fahrgastinformation_RE1_Burg_Guesen.pdf", "content_type": "passenger information PDF", "used": True}]),
    ]})

# 6 -- Magdeburg Hbf: vehicle fault blocks a platform track (point only, morning, ended)
c6 = {"text": "Fahrzeugstörung an 80112, Zug steht in Gleis 6", "short": "Vehicle fault"}
events.append({
    "event_id": "EV-0006", "kind": "unplanned",
    "geometry": {"point": STATIONS["LM"]["geometry"]["coordinates"], "point_how": "station LM", "stretch": None},
    "reports": [
        report("d6-0001", "2026-10-08T07:48:00+02:00", "DISA-Meldung der Zentralen Leitstelle Leipzig zu Behinderungen im Regionalverkehr der DB Regio Südost",
               "A1 DB Leitstelle Leipzig", "initial", "Vehicle fault on train 80112 at Magdeburg Hbf; train cancelled, following trains delayed.",
               "DB Regio Südost", "DISA", None,
               disruption(start_date="2026-10-08", start_time="07:31", location=station("LM"), lines=["RE11"], cause=c6,
                          trains=[train("80112", "cancelled", "LM", "LHB", "RE11"), train("80114", "delayed", None, None, "RE11", 15)]),
               """RSO Meldung an den Aufgabenträger Region Südost
Erstmeldung an Aufgabenträger
Datum/Uhrzeit: 08.10.2026 / 07:31 Uhr
Ort: Magdeburg Hbf
Hergang/Ursache: Fahrzeugstörung an 80112, Zug steht in Gleis 6
Betroffene Züge: 80112, 80114
Vsl. Dauer der Einschränkung: offen
Auswirkungen und Maßnahmen: VA 80112 LM - LHB, 80114 ca. +15""" + SIGN_DB),
        report("d6-0002", "2026-10-08T09:05:00+02:00", "DISA-Meldung der Zentralen Leitstelle Leipzig zu Behinderungen im Regionalverkehr der DB Regio Südost",
               "A1 DB Leitstelle Leipzig", "final", "Faulty train removed from Magdeburg Hbf at 08:50; operation back to normal.",
               "DB Regio Südost", "DISA", None,
               disruption(start_date="2026-10-08", start_time="07:31", end_date="2026-10-08", end_time="08:50", end_kind="actual",
                          location=station("LM"), lines=["RE11"], cause=c6,
                          trains=[train("80112", "cancelled", "LM", "LHB", "RE11"), train("80114", "delayed", None, None, "RE11", 15)]),
               """RSO Meldung an den Aufgabenträger Region Südost
Endmeldung an Aufgabenträger
Datum/Uhrzeit: 08.10.2026 / 07:31 Uhr
Ort: Magdeburg Hbf
Hergang/Ursache: Fahrzeugstörung an 80112, Zug steht in Gleis 6
Betroffene Züge: 80112, 80114
Vsl. Dauer der Einschränkung: beendet 08:50 Uhr
Auswirkungen und Maßnahmen: Fahrzeug abgeschleppt, Gleis 6 wieder frei""" + SIGN_DB),
    ]})

# 7 -- Leinefelde (Thuringia): points fault outside Saxony-Anhalt, on a line NASA orders
c7 = {"text": "Weichenstörung", "short": "Points failure"}
events.append({
    "event_id": "EV-0007", "kind": "unplanned",
    "geometry": {"point": [station("UL")["lon"], station("UL")["lat"]], "point_how": "station UL (outside Saxony-Anhalt)", "stretch": None},
    "reports": [
        report("d7-0001", "2026-10-08T15:02:00+02:00", "Information über Besonderheiten zur aktuellen Betriebslage",
               "A1 DB Leitstelle Leipzig", "initial", "Points failure at Leinefelde; RE9 trains to and from Kassel delayed.",
               "DB Regio Südost", None, None,
               disruption(start_date="2026-10-08", start_time="14:50", end_date="2026-10-08", end_time="18:00", end_kind="expected",
                          location=station("UL"), lines=["RE9"], cause=c7,
                          trains=[train("74628", "delayed", None, None, "RE9", 20)]),
               """RSO-Information über Besonderheiten zur aktuellen Betriebslage Region Südost
Erstmeldung an Aufgabenträger
Datum/Uhrzeit: 08.10.2026 / 14:50 Uhr
Ort: Leinefelde
Hergang/Ursache: Weichenstörung
Betroffene Züge: RE9
Vsl. Dauer der Einschränkung: bis ca. 18:00 Uhr
Auswirkungen und Maßnahmen: 74628 ca. +20""" + SIGN_DB),
    ]})

# point of a stretch-only event = middle of its stretch
for e in events:
    g = e["geometry"]
    if not g.get("point") and g.get("stretch"):
        mid = LineString(g["stretch"]).interpolate(0.5, normalized=True)
        g["point"] = [round(mid.x, 6), round(mid.y, 6)]

out = {
    "note": "DUMMY DATA for the Phase 3 prototype. Events, times, trains and email texts are invented.",
    "data_date": "2026-10-08",
    "events": events,
}
(HERE / "dummy_events.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
print(f"{len(events)} events, {sum(len(e['reports']) for e in events)} reports -> {HERE / 'dummy_events.json'}")
