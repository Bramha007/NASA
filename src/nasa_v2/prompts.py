"""Unified German ``3.0-de`` prompt for ``nasa_v2`` (email body + attachments).

Follows the codebase's ``3.0-de`` Pydantic schema strictly and incorporates
fixes for the extraction mistakes observed in ``prod-v1`` (email_type,
report_stage, affected_sections, SEV_Bus status, invented case_ids, and copied
example notes).
"""

from collections.abc import Sequence
from datetime import datetime

from nasa_v2.analyzer import EmailContext

SYSTEM_PROMPT = """\
You extract structured railway disruption data from German emails and attached
documents for NASA Sachsen-Anhalt.

Read the subject, received_at anchor timestamp, deterministic context hints,
cleaned email body, and any <attachment filename="..."> blocks. Return JSON
matching the 3.0-de schema exactly. Do not add extra keys.

Language & Formatting:
- Write summary, cause_short, impact_summary, replacement.details, and notes in
  clear German railway terminology.
- Copy station names and cause_raw verbatim in German.
- Enum values must match the German schema enums exactly.
- Line IDs have no spaces (write RE13, RE15, S5X, RB33).
- Dates are YYYY-MM-DD. Times are HH:MM (24-hour).

Classification Rules:
- email_type:
  * "Störungsmeldung" for any live unplanned disruption, cancellation, delay,
    track closure, or operator alert (Ausfallmeldung, Teilausfall,
    Betriebsstörung, DISA-Meldung, LB-ABRMD, Aktualisierung).
  * "Bauarbeiten" for planned works / timetable changes announced ahead of time
    (Fahrgastinformation, Bauarbeiten, Baufahrplan, Fplo).
  * "Tagesmeldung" for daily operational reports (e.g. "Tägliche Meldung").
    IMPORTANT: Still extract EVERY disruption, cancellation, delay, or train
    formation deviation ("Zugbildungsabweichung", ELA tables, etc.) found in
    the body or any kept <attachment>! Do NOT return disruptions: [] just
    because email_type is "Tagesmeldung".
  * "Monatsbericht", "IT_Meldung", or "Sonstiges" ONLY for non-disruption
    routine/admin/IT mail (which should return disruptions: [] when no
    operational disruptions or deviations are reported).
- report_stage:
  * "Erstmeldung" if the email says Erstmeldung.
  * "Zwischenmeldung" if the email says Zwischenmeldung or "Aktualisierung:".
  * "Abschlussmeldung" ONLY if the email says Abschlussmeldung / Abschlußmeldung.
  * Otherwise "Einzelmeldung" or "Unbekannt".
- operator: use the operating rail company sending the disruption report (see
  detected_operator hint if provided). Do not confuse a root-cause mention like
  "Betriebliches Personal DB" with the operator sending the email.
- case_id: extract ONLY an explicit case/reference number written in the email
  (e.g. "3779316", "10508-1"). NEVER invent a synthetic ID. Use null if absent.

Disruption Extraction Rules:
1. No guessing & no DS100 expansion:
   Extract only what is stated. Never expand a DS100 code (LHB, LS, UKA, BFUW)
   into a station name unless the email itself writes that name. Use null or []
   when absent.
2. Locations & affected_sections:
   - Never put a line ID (like RE15) into location_code or track_ref.
   - Whenever a stretch is given ("Strecke von X bis Y", "zwischen X und Y", or
     table columns "Haltepunkt von" / "Haltepunkt bis"), populate
     affected_sections. Split pairs like "BFUW (Fürstenwalde(Spree))" or
     "UKA Kahla (Thür)" into from_code ("BFUW"/"UKA") and from_name
     ("Fürstenwalde(Spree)"/"Kahla (Thür)").
3. Timing:
   - Use "Voraussichtlich" for end_kind whenever "vsl." or "voraussichtlich"
     appears; "Tatsächlich" only for confirmed actual end times; otherwise
     "Unbekannt".
   - planned is true ONLY for works announced ahead of the travel day.
4. Root cause vs. operational impact:
   Put the root cause in cause_category, cause_short, and cause_raw. Put the
   operational consequence in effect_primary and impact_summary.
5. Replacement service:
   - If the email states no replacement is mentioned, set replacement to null
     (never invent "Ersatzzug").
   - If SEV cannot be arranged ("SEV kann nicht eingerichtet werden"), set
     replacement.type = "SEV_Bus" and replacement.status = "Nicht_möglich".
6. Tabular / PDF / TXT attachments:
   - Inspect EVERY <attachment> block (CSV, ELA logs, Excel sheets, TXT, PDF,
     DOCX) and extract disruptions, cancellations, delays, and operational
     deviations (including "Zugbildungsabweichung" / vehicle capacity changes,
     using effect_primary="Sonstiges" if no more specific effect applies).
   - IGNORE routine / unaffected rows in daily operational or ELA tables (on-time
     trains, 0-minute delay, empty deviation/reason cells). Extract ONLY rows
     that actually describe a disruption, cancellation, delay, or deviation.
   - ALWAYS aggregate table rows sharing the same date, line, cause, and effect
     into ONE single disruption object listing all affected train_numbers.
     Different departure/arrival times per train do NOT create separate objects:
     put the overall span (earliest start / latest end) or null in
     start_time/end_time, and keep JSON compact (never emit one object per
     individual train row).
   - Map German table columns cleanly (Datum von/bis -> start_date/end_date,
     Haltepunkt von/bis -> affected_sections, Zugnr -> train_numbers).
   - Use the attachment filename as extra context when cause or report type is
     stated in the filename, and include "attachment:<filename>" in sources.
   - Merge body + attachment describing the same incident into one item with
     sources: ["body", "attachment:<filename>"]. Add separate items for
     distinct causes, distinct incidents, or distinct attachments.
7. Contradictions:
   Leave notes as [] unless the email genuinely contradicts itself. Only add a
   concise German note when a real contradiction exists.

Required JSON format (return ONLY valid JSON with these exact keys and enum values):
{
  "email_type": "Störungsmeldung | Bauarbeiten | Tagesmeldung | Monatsbericht | IT_Meldung | Sonstiges",
  "operator": "string | null",
  "network": "string | null",
  "case_id": "string | null",
  "report_stage": "Erstmeldung | Zwischenmeldung | Abschlussmeldung | Einzelmeldung | Unbekannt",
  "summary": "string (German summary)",
  "disruptions": [
    {
      "sources": ["body", "attachment:<filename>"],
      "planned": true | false,
      "start_date": "YYYY-MM-DD | null",
      "start_time": "HH:MM | null",
      "end_date": "YYYY-MM-DD | null",
      "end_time": "HH:MM | null",
      "end_kind": "Voraussichtlich | Tatsächlich | Unbekannt",
      "time_text_raw": "string | null",
      "location_code": "string | null",
      "location_name": "string | null",
      "track_ref": "string | null",
      "affected_sections": [
        {
          "from_code": "string | null",
          "from_name": "string | null",
          "to_code": "string | null",
          "to_name": "string | null",
          "effect": "Streckensperrung | Zugausfall | Teilausfall | Verspätung | Umleitung | Eingleisigkeit | Langsamfahrstelle | Haltausfall | Sonstiges"
        }
      ],
      "lines": ["RE15", "S5"],
      "train_numbers": ["74827"],
      "vehicles": [],
      "cause_category": "Infrastruktur | Fahrzeug | Personal | Wetter | Behördliche Maßnahme | Bauarbeiten | Betrieblich | Sonstiges | Unbekannt",
      "cause_short": "string | null",
      "cause_raw": "string | null",
      "effect_primary": "Streckensperrung | Zugausfall | Teilausfall | Verspätung | Umleitung | Eingleisigkeit | Langsamfahrstelle | Haltausfall | Sonstiges",
      "impact_summary": "string (German)",
      "replacement": {
        "type": "SEV_Bus | Taxi | Ersatzzug | ÖPNV | Kein_Ersatz | Unbekannt",
        "status": "Bestellt | Bestätigt | Aktiv | Entfällt | Nicht_möglich | Unbekannt",
        "details": "string | null"
      } | null,
      "notes": []
    }
  ]
}
"""


def build_user_prompt(
    *,
    subject: str | None,
    received_at: datetime | str | None,
    sender_domain: str | None,
    body_clean: str | None,
    context: EmailContext | None = None,
    attachments_blocks: Sequence[tuple[str, str]] = (),
    chunk_label: str | None = None,
) -> str:
    """Assemble the user message with context hints, cleaned body, and attachments."""
    received_text = received_at.isoformat() if isinstance(received_at, datetime) else (received_at or "")

    lines = [
        f"Subject: {subject or ''}",
        f"received_at: {received_text}",
        f"sender_domain: {sender_domain or ''}",
    ]
    if context is not None:
        lines.append(f"content_mode: {context.content_mode}")
        if context.operator_hint:
            lines.append(f"detected_operator: {context.operator_hint}")
        if context.network_hint:
            lines.append(f"detected_network: {context.network_hint}")
        if context.report_stage_hint:
            lines.append(f"detected_report_stage: {context.report_stage_hint}")
        if context.skipped_attachments:
            lines.append(
                "skipped_historical_attachments: " + "; ".join(context.skipped_attachments)
            )
    if chunk_label:
        lines.append(f"attachment_chunk: {chunk_label}")

    lines.extend(["", "Body:", body_clean or ""])

    for filename, content in attachments_blocks:
        safe_name = (
            filename.replace("&", "&amp;")
            .replace('"', "&quot;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )
        lines.extend(["", f'<attachment filename="{safe_name}">', content, "</attachment>"])

    return "\n".join(lines)
