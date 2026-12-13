"""Where did the disruptions in NASA's emails happen?

One-off analysis for Phase 3 (not part of the pipeline). For every alert email it finds the
place WHERE THE DISRUPTION HAPPENED, using the one structured field each sender always fills in,
and looks that place up in DB's operating points (M1 Betriebsstellen) to get its federal state.

Only the "where it happened" field counts. Places that are only mentioned (the end stations of
cancelled train runs, replacement trains, the sender's address) are ignored, because a train from
Magdeburg to Wolfsburg says nothing about where the problem was.

Sender (subject rule)          Field used                                     Kind
-----------------------------  ---------------------------------------------  -------
DB Leitstelle Leipzig          "Ort: Halberstadt"                             point
DB Berlin-Lichtenberg          "Ereignisort: Stralsund Hbf"                   point
ODEG                           "Strecke von BGD N (...) bis BCHB (...)"       stretch
                               or "Ort: ..."                                  point
Abellio (single incident)      "Strecke/Ort: LDBG (...) bis LL (...)"         stretch
Abellio (disruption report)    table "Betroffener Abschnitt / Bahnhof"        stretch(es)
Länderbahn                     "zwischen dem Bahnhof LHT (...) und ... DGZ"   stretch
HANS Elbe-Altmark              "von Betriebsstelle: LTM" / "nach ...: LS"     stretch

Verdict per email (states of its event places):
    inside Saxony-Anhalt   every place is in Saxony-Anhalt
    crosses the border     a stretch (or several places) with one end inside and one outside
    outside only           no place in Saxony-Anhalt
    not found              the field was empty or could not be matched to a DB place

Usage (from the repo root, venv active):
    python scripts/email_locations_by_state.py
    python scripts/email_locations_by_state.py --emails ../Störmeldungen/Störmeldungen --gpkg ../Infrasturcture/Infrastrukturdaten.gpkg

Writes into data/analysis/:
    email_locations.csv     one row per email: sender, network, lines, field text, places, states, verdict
    locations.csv           one row per event place: code, name, state, lon/lat, number of emails
    event_places.geojson    the same places as map points (for a coverage map)
    check_sample.csv        50 random alerts with an empty 'correct?' column, for checking by hand
    summary.json            all counts
Needs only extract-msg (already a project dependency).
"""

from __future__ import annotations

import argparse
import csv
import difflib
import json
import random
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

import extract_msg

TARGET_STATE = "Sachsen-Anhalt"
SIGNATURE = re.compile(
    r"\n\s*(Mit freundlichen Grüßen|Freundliche Grüße|Viele Grüße|Diese Nachricht wurde elektronisch)", re.IGNORECASE
)
CODE = r"[A-Z][A-Z]{0,4}(?: [A-Z0-9]{1,2})?"  # DS100 code, e.g. LM, LH B, BGD N

# ---------------------------------------------------------------------------
# sender categories (subject / file name rules, same as the subject analysis)
# ---------------------------------------------------------------------------
CATEGORIES = [
    ("Alert: DB Leitstelle Leipzig", r"DISA-Meldung|NASA-Meldung|MDSB 1_ Meldung|MDSB II_ Meldung|Meldung an Aufgabenträger|Besonderheiten zur aktuellen Betriebslage"),
    ("Alert: DB Berlin-Lichtenberg", r"Lst\+ Berlin|Ergänzungsmeldung"),
    ("Alert: Abellio", r"LB-ABRMD"),
    ("Alert: ODEG", r"ODEG (Teilausfall|Verspätung|Ausfall)"),
    ("Alert: Länderbahn", r"(Ausfall|Verspätungs)meldung Linie S5"),
    ("Alert: HANS Elbe-Altmark", r"SPNV \(Elbe-Altmark\)"),
    ("Planned works", r"Fahrgastinformation|Baumaßnahme|Fplo"),
    ("Daily / monthly reports", r"Zugausfälle|Meldung|Tagesbericht|Pünktlichkeit|PAD |Zugbildung|bericht|Statusbericht|Kontrollergebnisse|Fahrzeuglage|Importdateien"),
]


def categorise(filename: str) -> str:
    for name, pattern in CATEGORIES:
        if re.search(pattern, filename):
            return name
    return "Other"


# Networks (Verkehrsverträge) as the emails name them. NASA's own contract list (nasa.de punctuality
# report): Dieselnetz Sachsen-Anhalt, Elektronetz Nord, MDSB I/II, Saale-Thüringen-Südharz, NES I/II,
# Elster-Geiseltal, HSB, Dieselnetz Ostthüringen, Netz Nord-Süd, Elbe-Altmark II.
NETWORKS = {
    "MDSB": r"MDSB|Mitteldeutsche[sn]? S-Bahn",
    "DISA": r"\bDISA\b|Dieselnetz Sachsen-Anhalt",
    "NES": r"\bNES\b|Elbe-Spree",
    "STS": r"\bSTS\b|Saale-Th[üu]ringen-S[üu]dharz",
    "Elbe-Altmark": r"Elbe-Altmark",
    "Elektronetz Nord": r"Elektronetz[- ]?(Netz[- ])?Nord|\bENN\b",
    "Elster-Geiseltal": r"Elster-Geiseltal",
    "HSB": r"\bHSB\b|Schmalspur",
    "Nordthüringen (NTN)": r"\bNTN\b|Nordth[üu]ringen",
}
NASA_NETWORKS = {"MDSB", "DISA", "NES", "STS", "Elbe-Altmark", "Elektronetz Nord", "Elster-Geiseltal", "HSB"}

# Tie-break for names that exist in several states: prefer Saxony-Anhalt and its neighbours,
# where all our senders work ('Halle' -> Halle (Saale), not Halle (Westf)).
NEIGHBOURHOOD = {"Sachsen-Anhalt", "Sachsen", "Thüringen", "Brandenburg", "Berlin", "Niedersachsen"}

# Spellings in the emails that DB writes differently (normalised form -> name to look up).
ALIASES = {
    "heiligenstadt": "Heilbad Heiligenstadt",
    "halle hnw": "Halle (Saale) Hbf",
    "großraum magdeburg": "Magdeburg Hbf",
    "strecken im zulauf magdeburg": "Magdeburg Hbf",
}
LINE = re.compile(r"\b(RE|RB|S|HEX)\s?(\d{1,3}X?)\b")


# ---------------------------------------------------------------------------
# DB operating points: code and name lookup
# ---------------------------------------------------------------------------

def norm(s: str, drop_brackets: bool = False) -> str:
    s = unicodedata.normalize("NFC", s).lower().strip()
    s = s.replace("halle/saale", "halle (saale)").replace("halle/s", "halle (saale)")
    s = s.replace("-", " ").replace("(", " (")
    if drop_brackets:
        s = re.sub(r"\([^)]*\)", " ", s)
    return re.sub(r"\s+", " ", s).strip()


class Stations:
    def __init__(self, gpkg: Path):
        c = sqlite3.connect(gpkg)
        self.code: dict[str, tuple] = {}  # DS100 code -> (name, state, lon, lat)
        self.byname: dict[str, set] = defaultdict(set)
        rows = c.execute(
            'select "Kürzel", Bezeichnung, Bundesland, '
            '"Geographische Länge (EPSG 4326)", "Geographische Breite (EPSG 4326)" from "M1 Betriebsstellen"'
        )
        for k, name, state, lon, lat in rows:
            if not k:
                continue
            self.code.setdefault(k, (name, state, lon, lat))
            self.byname[norm(name)].add(k)
            self.byname[norm(name, drop_brackets=True)].add(k)
        self.names = sorted(self.byname)
        # spelling fixes are only tried against stations in NASA's neighbourhood ('Vieren' must not become Viersen)
        self.near_names = [m for m in self.names if self._states_of([m]) & NEIGHBOURHOOD]

    def place(self, code: str, how: str) -> dict:
        name, state, lon, lat = self.code[code]
        return {"code": code, "name": name, "state": state, "lon": lon, "lat": lat, "how": how}

    def from_code_text(self, text: str, how: str) -> dict | None:
        """'LTM (Tangermünde)', 'LDBG (RE 15|Bad Dürrenberg)', 'LWAN Wansleben am See' or just 'LM'."""
        text = text.strip()
        m = re.match(rf"({CODE})(?=\s*\(|\s|$)", text)
        if m:
            for cand in (m.group(1), m.group(1).split(" ")[0]):
                if cand in self.code:
                    return self.place(cand, how)
        inner = re.search(r"\(([^)]*\|)?([^)|]+)\)", text)  # fall back to the name in brackets
        return self.from_name(inner.group(2) if inner else text, how + " (by name)")

    def _states_of(self, names) -> set:
        return {self.code[k][1] for m in names for k in self.byname[m]}

    def _pick(self, cands: list[str], state: str, n: str) -> str:
        """Among candidate names in one state, take the most likely station: exact name, then '<name> Hbf',
        then the shortest name ('Leipzig' -> Leipzig Hbf, not Leipzig-Wiederitzsch)."""
        codes = [(m, k) for m in cands for k in sorted(self.byname[m]) if self.code[k][1] == state]
        for want in (n, n + " hbf", n + " hauptbahnhof"):
            for m, k in codes:
                if m == want:
                    return k
        return min(codes, key=lambda mk: (len(mk[0]), mk[1]))[1]

    def _decide(self, cands: list[str], n: str, how: str, context: set | None) -> dict | None:
        states = self._states_of(cands)
        if len(states) > 1 and context:          # 1) other stations named in the same email
            states = (states & context) or states
        if len(states) > 1:                      # 2) NASA's own surroundings
            states = (states & NEIGHBOURHOOD) or states
        if len(states) == 1:
            state = states.pop()
            return self.place(self._pick(cands, state, n), how)
        if len(states) > 1:
            return {"code": None, "name": n, "state": None, "lon": None, "lat": None, "how": how + " (ambiguous)"}
        return None

    def from_name(self, raw: str, how: str, context: set | None = None) -> dict | None:
        """Free-text place name -> place.

        Tries, in order: the full name, the name with trailing words dropped ('Eilenburg Gleis 40' ->
        'Eilenburg'), names that start with it ('Borsdorf' -> 'Borsdorf (Sachs)'), names that contain it as
        a district ('Mölkau' -> 'Leipzig-Mölkau'), and finally a close spelling ('Magdbeurg' -> 'Magdeburg').
        A name found in several states ('Halle') is decided by the other stations in the same email, then
        by NASA's neighbourhood (Saxony-Anhalt and the states around it).
        """
        raw = ALIASES.get(norm(raw), raw)
        words = norm(raw).split(" ")
        for cut in range(len(words), 0, -1):
            n = " ".join(words[:cut])
            # exact name plus every name that continues it ('Landsberg' -> 'Landsberg (Lech)' AND
            # 'Landsberg (b Halle/Saale)'), so a name used in two states is never decided by accident
            cands = [n] if n in self.byname else []
            if len(n) >= 4:
                cands += [m for m in self.names if m.startswith(n) and len(m) > len(n) and m[len(n)] in " ("]
            if cands:
                return self._decide(cands, n, how, context)
        n = norm(raw)
        if len(n) >= 5:
            cands = [m for m in self.names if re.search(rf"(^| ){re.escape(n)}( |$)", m)]
            if cands:
                return self._decide(cands, n, how + " (district)", context)
            close = difflib.get_close_matches(n, self.near_names, n=1, cutoff=0.88)
            if close:
                return self._decide(close, close[0], how + " (spelling)", context)
        return None


# ---------------------------------------------------------------------------
# the "where it happened" field of each sender
# ---------------------------------------------------------------------------

def split_free_text(value: str) -> list[str]:
    value = re.sub(r"Halle\s*/\s*S(?:aale)?\b", "Halle (Saale)", value)
    parts = re.split(r"\s+-\s+|\s*/\s*|,\s*|;\s*|\s+und\s+|\s+u\.\s+|\bzw(?:\.|ischen)\s+", value)
    return [p.strip() for p in parts if p and p.strip() and p.strip() not in {"-", "--"}]


def context_states(text: str, st: Stations) -> set:
    """States of the stations the email names in clear code patterns: cancellation lines
    ('TA 16491 LD - LF') and 'CODE (Name)'. Used ONLY to decide ambiguous names, never counted."""
    found = set()
    for m in re.finditer(rf"\b(?:TA|VA)\s*\d{{3,6}}\s+({CODE})\s*-\s*({CODE})\b", text):
        found |= {st.code[k][1] for k in m.groups() if k in st.code}
    for m in re.finditer(rf"\b({CODE})\s*\(", text):
        if m.group(1) in st.code and len(m.group(1)) >= 2:
            found.add(st.code[m.group(1)][1])
    return found


def event_places(category: str, subject: str, text: str, st: Stations) -> tuple[str, str, list[dict]]:
    """Return (kind, field text as written, places). kind = point | stretch | none."""
    ctx = context_states(text, st)

    def free(values, how):
        out = []
        for v in values:
            # a field that names a stretch by codes: 'im Gleis LH - LNM km 79,4'
            pairs = [m.groups() for m in re.finditer(rf"\b({CODE})\s*-\s*({CODE})\b", v)
                     if all(c in st.code and len(c) >= 2 for c in m.groups())]
            if pairs:
                out += [st.place(c, how + " (codes)") for c in pairs[0]]
                continue
            for part in split_free_text(v):
                p = st.from_code_text(part, how) if re.match(rf"^{CODE}\s*\(", part) or part in st.code else None
                p = p or st.from_name(part, how, ctx)
                if p:
                    out.append(p)
        return out

    if category == "Alert: Abellio":
        m = re.search(r"Strecke/Ort:\s*(.+?)\s+bis\s+(.+?)\s*(?:\n\s*-{3,}|\n\s*\n)", text, re.DOTALL)
        if m:
            ends = [st.from_code_text(re.sub(r"\s+", " ", e), "Strecke/Ort") for e in m.groups()]
            return "stretch", f"{m.group(1).strip()} bis {m.group(2).strip()}", [p for p in ends if p]
        m = re.search(r"Betroffener Abschnitt / Bahnhof:[^\n]*\n(.*?)(?:\n\s*-{3,}|\Z)", text, re.DOTALL)
        if m:
            places, rows = [], [r for r in m.group(1).splitlines() if r.count("|") >= 3]
            for r in rows:
                cols = [c.strip() for c in r.split("|")]
                places += [p for p in (st.from_code_text(c, "Abschnitt table") for c in cols[2:4]) if p]
            return "stretch", f"{len(rows)} section rows", places
        return "none", "", []

    if category == "Alert: ODEG":
        m = re.search(r"Strecke von (.+?) bis (.+?)\s*(?:\n|-{3,}|$)", text)
        if m:
            ends = [st.from_code_text(e, "Strecke von/bis") for e in m.groups()]
            return "stretch", f"Strecke von {m.group(1).strip()} bis {m.group(2).strip()}", [p for p in ends if p]

    if category == "Alert: Länderbahn":
        m = re.search(r"zwischen dem Bahnhof (.+?) und dem Bahnhof (.+?\))", text, re.DOTALL)
        if m:
            ends = [st.from_code_text(re.sub(r"\s+", " ", e), "zwischen dem Bahnhof") for e in m.groups()]
            return "stretch", re.sub(r"\s+", " ", m.group(0)), [p for p in ends if p]
        return "none", "", []

    if category == "Alert: HANS Elbe-Altmark":
        a = re.search(r"von Betriebsstelle:\s*(.+)", text)
        b = re.search(r"nach Betriebsstelle:\s*(.+)", text)
        ends = [st.from_code_text(x.group(1), "von/nach Betriebsstelle") for x in (a, b) if x]
        return "stretch", " / ".join(x.group(1).strip() for x in (a, b) if x), [p for p in ends if p]

    # DB Leipzig, DB Berlin-Lichtenberg, and ODEG emails that use 'Ort:'
    values = [m.group(1) for m in re.finditer(r"^\s*(?:Ereignisort|Ort)\s*:\s*(.+?)\s*$", text, re.MULTILINE)]
    if not values and category == "Alert: DB Berlin-Lichtenberg":
        s = re.search(r"//\s*(?:PROBLEM|STÖRUNG|SPERRUNG|POLIZEI)\s*//\s*(.+)$", subject or "")
        values = [s.group(1)] if s else []
    if values:
        return "point", " | ".join(values), free(values, "Ort/Ereignisort")
    return "none", "", []


def verdict(states: set) -> str:
    if not states:
        return "not found"
    if states == {TARGET_STATE}:
        return "inside Saxony-Anhalt"
    if TARGET_STATE in states:
        return "crosses the border"
    return "outside only"


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main() -> None:
    repo = Path(__file__).resolve().parent.parent
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--emails", type=Path, default=repo.parent / "Störmeldungen" / "Störmeldungen")
    ap.add_argument("--gpkg", type=Path, default=repo.parent / "Infrasturcture" / "Infrastrukturdaten.gpkg")
    ap.add_argument("--out", type=Path, default=repo / "data" / "analysis")
    ap.add_argument("--seed", type=int, default=42, help="random seed for check_sample.csv")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    st = Stations(args.gpkg)
    files = sorted(args.emails.glob("*.msg"))  # top folder only: subfolders hold copies
    print(f"{len(files)} emails, {len(st.code)} DB operating points")

    rows, places_seen = [], {}
    place_emails: dict[str, set] = defaultdict(set)
    for i, path in enumerate(files, 1):
        cat = categorise(path.name)
        row = {"file": path.name, "sender": cat}
        try:
            msg = extract_msg.Message(str(path))
            subject, body, date = msg.subject or "", msg.body or "", msg.date
            msg.close()
        except Exception as exc:  # noqa: BLE001 -- unreadable file: record and move on
            row["verdict"] = f"unreadable: {exc}"
            rows.append(row)
            continue
        text = SIGNATURE.split(body, maxsplit=1)[0]
        full = subject + "\n" + text
        nets = [n for n, p in NETWORKS.items() if re.search(p, full, re.IGNORECASE)]
        lines = sorted({a + b for a, b in LINE.findall(full)})
        row.update(subject=subject, date=str(date)[:16] if date else "", network="; ".join(nets),
                   nasa_network="yes" if set(nets) & NASA_NETWORKS else ("no" if nets else ""),
                   lines="; ".join(lines))
        if not cat.startswith("Alert"):
            row.update(kind="", field="", places="", states="", verdict="not an alert (skipped)")
            rows.append(row)
            continue
        kind, field, places = event_places(cat, subject, text, st)
        states = {p["state"] for p in places if p["state"]}
        row.update(kind=kind, field=field[:200],
                   places="; ".join(dict.fromkeys(f"{p['name']}{' [' + p['code'] + ']' if p['code'] else ''}" for p in places)),
                   how_found="; ".join(dict.fromkeys(p["how"] for p in places)),
                   states="; ".join(sorted(states)), verdict=verdict(states))
        rows.append(row)
        for p in places:
            key = p["code"] or "name:" + norm(p["name"])
            places_seen.setdefault(key, p)
            place_emails[key].add(path.name)
        if i % 300 == 0:
            print(f"  {i}/{len(files)}")

    cols = ["file", "date", "sender", "subject", "network", "nasa_network", "lines", "kind", "field", "places",
            "how_found", "states", "verdict"]
    with open(args.out / "email_locations.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)

    loc_rows = sorted(
        ({"code": p["code"] or "", "name": p["name"], "state": p["state"] or "unknown", "lon": p["lon"], "lat": p["lat"],
          "emails": len(place_emails[k])} for k, p in places_seen.items()),
        key=lambda r: (-r["emails"], r["name"]))
    with open(args.out / "locations.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["code", "name", "state", "lon", "lat", "emails"])
        w.writeheader()
        w.writerows(loc_rows)
    features = [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
                 "properties": {k: r[k] for k in ("code", "name", "state", "emails")}}
                for r in loc_rows if r["lon"] is not None]
    (args.out / "event_places.geojson").write_text(
        json.dumps({"type": "FeatureCollection", "features": features}, ensure_ascii=False), encoding="utf-8")

    alerts = [r for r in rows if r["sender"].startswith("Alert") and not r["verdict"].startswith("unreadable")]
    random.Random(args.seed).shuffle(sample := list(alerts))
    with open(args.out / "check_sample.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["file", "sender", "field", "places", "states", "verdict", "correct?", "note"],
                           extrasaction="ignore")
        w.writeheader()
        w.writerows({**r, "correct?": "", "note": ""} for r in sample[:50])

    # counts -----------------------------------------------------------------
    by_state = Counter()  # emails per state (an email whose stretch crosses a border counts in both)
    for r in alerts:
        for s in filter(None, r["states"].split("; ")):
            by_state[s] += 1
    summary = {
        "emails": len(rows),
        "alerts": len(alerts),
        "skipped_not_alerts": Counter(r["sender"] for r in rows if not r["sender"].startswith("Alert")),
        "alerts_by_verdict": Counter(r["verdict"] for r in alerts),
        "alerts_by_kind": Counter(r["kind"] for r in alerts),
        "alerts_per_state": dict(by_state.most_common()),
        "alerts_by_sender_and_verdict": {s: dict(Counter(r["verdict"] for r in alerts if r["sender"] == s))
                                         for s in sorted({r["sender"] for r in alerts})},
        "alerts_by_network_and_verdict": {n: dict(Counter(r["verdict"] for r in alerts if n in r["network"].split("; ")))
                                          for n in NETWORKS},
        "alerts_naming_a_network": sum(1 for r in alerts if r["network"]),
        "event_places": len(loc_rows),
        "event_places_by_state": dict(Counter(r["state"] for r in loc_rows).most_common()),
        "top_places_outside": [(r["name"], r["state"], r["emails"]) for r in loc_rows if r["state"] != TARGET_STATE][:15],
        "top_places_inside": [(r["name"], r["emails"]) for r in loc_rows if r["state"] == TARGET_STATE][:15],
    }
    summary = json.loads(json.dumps(summary, default=dict))
    (args.out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"\nWritten to {args.out}")


if __name__ == "__main__":
    main()
