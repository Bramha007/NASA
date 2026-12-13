"""Body-only German ``3.0-de`` prompt for ``nasa_v2``.

Extracts both live unplanned disruptions (``Störungsmeldung``) and planned
works (``Bauarbeiten``) strictly from the email subject and cleaned body text.
Attachments are completely ignored.
"""

from datetime import datetime

from nasa_v2.analyzer import EmailContext

SYSTEM_PROMPT = """\
You extract structured railway disruption data from German emails for NASA
Sachsen-Anhalt using ONLY the email subject and cleaned body text.

Attachments are completely ignored in this pipeline. Read the subject,
received_at anchor timestamp, deterministic context hints, and cleaned email
body. Return JSON matching the 3.0-de schema exactly. Do not add extra keys.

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
  * "Tagesmeldung", "Monatsbericht", "IT_Meldung", or "Sonstiges" for routine,
    admin, IT, or attachment-only cover emails that describe no disruption in
    the body text (return disruptions: []).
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
1. Body-only & no guessing:
   - Extract ONLY disruptions explicitly stated in the email body (and subject).
   - If the body only refers to an attachment (e.g. "Anbei erhalten Sie...",
     "Siehe Anhang") without concrete disruption details in the body, return
     disruptions: [].
   - Always set sources to ["body"]. Never output "attachment:..." sources.
   - Never expand a DS100 code (LHB, LS, UKA, BFUW) into a station name unless
     the email itself writes that name. Use null or [] when absent.
2. Locations & affected_sections:
   - Never put a line ID (like RE15) into location_code or track_ref.
   - Whenever a stretch is given ("Strecke von X bis Y", "zwischen X und Y"),
     populate affected_sections. Split pairs like "BFUW (Fürstenwalde(Spree))"
     or "UKA Kahla (Thür)" into from_code ("BFUW"/"UKA") and from_name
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
6. Contradictions:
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
      "sources": ["body"],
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
) -> str:
    """Assemble the body-only user message with deterministic context hints."""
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

    lines.extend(["", "Body:", body_clean or ""])
    return "\n".join(lines)
