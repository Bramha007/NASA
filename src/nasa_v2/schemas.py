"""German ``3.0-de`` Pydantic v2 schema and cleanup helpers for ``nasa_v2``.

The LLM fills ``LLMEmailExtraction`` only. Python normalizes values, computes
``missing_fields``, and wraps the result in ``FullExtractionEnvelope`` so every
record maps cleanly into PostgreSQL ``v2.email_extractions`` and
``v2.extracted_disruptions``.
"""

import re
from collections.abc import Iterable
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIME_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
_WHITESPACE_RE = re.compile(r"\s+")
_MUST_HAVE = ("start_date", "start_time", "end_time", "location", "lines", "cause_raw")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class EmailType(StrEnum):
    STOERUNGSMELDUNG = "Störungsmeldung"
    BAUARBEITEN = "Bauarbeiten"
    TAGESMELDUNG = "Tagesmeldung"
    MONATSBERICHT = "Monatsbericht"
    IT_MELDUNG = "IT_Meldung"
    SONSTIGES = "Sonstiges"


class ReportStage(StrEnum):
    ERSTMELDUNG = "Erstmeldung"
    ZWISCHENMELDUNG = "Zwischenmeldung"
    ABSCHLUSSMELDUNG = "Abschlussmeldung"
    EINZELMELDUNG = "Einzelmeldung"
    UNBEKANNT = "Unbekannt"


class EndKind(StrEnum):
    VORAUSSICHTLICH = "Voraussichtlich"
    TATSAECHLICH = "Tatsächlich"
    UNBEKANNT = "Unbekannt"


class CauseCategory(StrEnum):
    INFRASTRUKTUR = "Infrastruktur"
    FAHRZEUG = "Fahrzeug"
    PERSONAL = "Personal"
    WETTER = "Wetter"
    BEHOERDLICHE_MASSNAHME = "Behördliche Maßnahme"
    BAUARBEITEN = "Bauarbeiten"
    BETRIEBLICH = "Betrieblich"
    SONSTIGES = "Sonstiges"
    UNBEKANNT = "Unbekannt"


class EffectType(StrEnum):
    STRECKENSPERRUNG = "Streckensperrung"
    ZUGAUSFALL = "Zugausfall"
    TEILAUSFALL = "Teilausfall"
    VERSPAETUNG = "Verspätung"
    UMLEITUNG = "Umleitung"
    EINGLEISIGKEIT = "Eingleisigkeit"
    LANGSAMFAHRSTELLE = "Langsamfahrstelle"
    HALTAUSFALL = "Haltausfall"
    SONSTIGES = "Sonstiges"


class ReplacementType(StrEnum):
    SEV_BUS = "SEV_Bus"
    TAXI = "Taxi"
    ERSATZZUG = "Ersatzzug"
    OEPNV = "ÖPNV"
    KEIN_ERSATZ = "Kein_Ersatz"
    UNBEKANNT = "Unbekannt"


class ReplacementStatus(StrEnum):
    BESTELLT = "Bestellt"
    BESTAETIGT = "Bestätigt"
    AKTIV = "Aktiv"
    ENTFAELLT = "Entfällt"
    NICHT_MOEGLICH = "Nicht_möglich"
    UNBEKANNT = "Unbekannt"


class AffectedSection(_Strict):
    from_code: str | None = None
    from_name: str | None = None
    to_code: str | None = None
    to_name: str | None = None
    effect: EffectType


class ReplacementInfo(_Strict):
    type: ReplacementType
    status: ReplacementStatus
    details: str | None = None


class DisruptionItem(_Strict):
    sources: list[str] = Field(default_factory=list)
    planned: bool
    start_date: str | None = None
    start_time: str | None = None
    end_date: str | None = None
    end_time: str | None = None
    end_kind: EndKind
    time_text_raw: str | None = None
    location_code: str | None = None
    location_name: str | None = None
    track_ref: str | None = None
    affected_sections: list[AffectedSection] = Field(default_factory=list)
    lines: list[str] = Field(default_factory=list)
    train_numbers: list[str] = Field(default_factory=list)
    vehicles: list[str] = Field(default_factory=list)
    cause_category: CauseCategory
    cause_short: str | None = None
    cause_raw: str | None = None
    effect_primary: EffectType
    impact_summary: str
    replacement: ReplacementInfo | None = None
    notes: list[str] = Field(default_factory=list)

    @field_validator("start_date", "end_date", mode="before")
    @classmethod
    def _validate_date(cls, value: object) -> str | None:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        if not isinstance(value, str):
            raise ValueError("date must be YYYY-MM-DD")  # noqa: TRY004
        text = value.strip()
        if not _DATE_RE.fullmatch(text):
            raise ValueError("date must be YYYY-MM-DD")
        datetime.strptime(text, "%Y-%m-%d")
        return text

    @field_validator("start_time", "end_time", mode="before")
    @classmethod
    def _validate_time(cls, value: object) -> str | None:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        if not isinstance(value, str):
            raise ValueError("time must be HH:MM")  # noqa: TRY004
        text = value.strip()
        if len(text) == 8 and text[2] == ":" and text[5] == ":":
            text = text[:5]  # Trim seconds (e.g. "11:02:00" -> "11:02")
        if not _TIME_RE.fullmatch(text):
            raise ValueError("time must be HH:MM")
        return text


class LLMEmailExtraction(_Strict):
    """Exact payload returned by Qwen."""

    email_type: EmailType
    operator: str | None = None
    network: str | None = None
    case_id: str | None = None
    report_stage: ReportStage
    summary: str
    disruptions: list[DisruptionItem] = Field(default_factory=list)


class EmailAttachmentRef(_Strict):
    attachment_id: UUID | None = None
    filename: str
    parser_used: str | None = None
    date_filter_reason: str | None = None


class EmailHeaderMeta(_Strict):
    email_id: str
    subject: str | None = None
    sender_domain: str | None = None
    received_at: datetime | None = None
    attachments: list[EmailAttachmentRef] = Field(default_factory=list)


class ExtractionMeta(_Strict):
    routing_method: str
    model_name: str | None = None
    prompt_version: str
    structured_output_method: str | None = None
    chunks_processed: int = 1
    validation_retries: int = 0
    tokens_input: int = 0
    tokens_output: int = 0
    latency_ms: int = 0


class FullExtractionEnvelope(_Strict):
    """Stored document: Python metadata + normalized Qwen payload."""

    schema_version: str
    email: EmailHeaderMeta
    missing_fields: list[str] = Field(default_factory=list)
    extraction: ExtractionMeta
    llm: LLMEmailExtraction


# --- Normalization, missing-field check, and JSON-mode coercion --------------


def normalize_extraction(
    extraction: LLMEmailExtraction,
    *,
    operator_hint: str | None = None,
    network_hint: str | None = None,
) -> LLMEmailExtraction:
    """Clean strings, normalize line codes (``RE 15`` -> ``RE15``), and dedupe lists."""
    data = extraction.model_dump()
    data["operator"] = _blank(data.get("operator")) or operator_hint
    data["network"] = _blank(data.get("network")) or network_hint
    data["case_id"] = _blank(data.get("case_id"))
    data["summary"] = (data.get("summary") or "").strip()

    cleaned_items = []
    for item in data.get("disruptions") or []:
        for key in (
            "start_date",
            "start_time",
            "end_date",
            "end_time",
            "time_text_raw",
            "location_code",
            "location_name",
            "track_ref",
            "cause_short",
            "cause_raw",
        ):
            item[key] = _blank(item.get(key))
        item["impact_summary"] = (item.get("impact_summary") or "").strip()
        item["lines"] = _dedupe(_WHITESPACE_RE.sub("", v).upper() for v in item.get("lines") or [])
        item["train_numbers"] = _dedupe(v.strip() for v in item.get("train_numbers") or [])
        item["vehicles"] = _dedupe(v.strip() for v in item.get("vehicles") or [])
        item["sources"] = _dedupe(v.strip() for v in item.get("sources") or [])
        item["notes"] = [n.strip() for n in item.get("notes") or [] if n and n.strip()]
        for section in item.get("affected_sections") or []:
            for key in ("from_code", "from_name", "to_code", "to_name"):
                section[key] = _blank(section.get(key))
        if item.get("replacement") is not None:
            item["replacement"]["details"] = _blank(item["replacement"].get("details"))
        cleaned_items.append(item)

    data["disruptions"] = cleaned_items
    return LLMEmailExtraction.model_validate(data)


def compute_missing_fields(extraction: LLMEmailExtraction) -> list[str]:
    """List key disruption fields missing from at least one extracted item."""
    if not extraction.disruptions:
        return []
    missing: list[str] = []
    for field_name in _MUST_HAVE:
        if any(_lacks(item, field_name) for item in extraction.disruptions):
            missing.append(field_name)
    return missing


def coerce_llm_dict(payload: dict) -> dict:
    """Fix common near-miss keys/enums when the LLM responds in loose JSON mode."""
    data = {k: v for k, v in payload.items() if k in LLMEmailExtraction.model_fields}
    _snap(data, "email_type", EmailType, EmailType.SONSTIGES)
    _snap(data, "report_stage", ReportStage, ReportStage.UNBEKANNT)

    if isinstance(data.get("disruptions"), list):
        fixed = []
        for raw in data["disruptions"]:
            if not isinstance(raw, dict):
                continue
            item = dict(raw)
            if "lines" not in item:
                for alt in ("line_id", "line"):
                    if alt in item and item[alt] is not None:
                        val = item.pop(alt)
                        item["lines"] = [val] if isinstance(val, str) else val
                        break
            if "start_date" not in item and "date" in item:
                item["start_date"] = item.pop("date")
            item = {k: v for k, v in item.items() if k in DisruptionItem.model_fields}
            _snap(item, "end_kind", EndKind, EndKind.UNBEKANNT)
            _snap(item, "cause_category", CauseCategory, CauseCategory.UNBEKANNT)
            _snap(item, "effect_primary", EffectType, EffectType.SONSTIGES)
            if isinstance(item.get("affected_sections"), list):
                sections = []
                for sec in item["affected_sections"]:
                    if isinstance(sec, dict):
                        s = {k: v for k, v in sec.items() if k in AffectedSection.model_fields}
                        _snap(s, "effect", EffectType, EffectType.SONSTIGES)
                        sections.append(s)
                item["affected_sections"] = sections
            if isinstance(item.get("replacement"), dict):
                rep = {
                    k: v
                    for k, v in item["replacement"].items()
                    if k in ReplacementInfo.model_fields
                }
                _snap(rep, "type", ReplacementType, ReplacementType.UNBEKANNT)
                _snap(rep, "status", ReplacementStatus, ReplacementStatus.UNBEKANNT)
                item["replacement"] = rep
            fixed.append(item)
        data["disruptions"] = fixed
    return data


def _snap(data: dict, key: str, enum_cls: type[StrEnum], fallback: StrEnum) -> None:
    if key not in data:
        return
    val = data[key]
    if isinstance(val, str):
        text = val.strip()
        folded = {m.value.casefold(): m.value for m in enum_cls}
        for candidate in (text, text.replace(" ", "_"), text.replace("_", " ")):
            if candidate.casefold() in folded:
                data[key] = folded[candidate.casefold()]
                return
    data[key] = fallback.value


def _lacks(item: DisruptionItem, field_name: str) -> bool:
    if field_name == "location":
        return not (item.location_name or item.location_code or item.affected_sections)
    if field_name == "lines":
        return not any(line.strip() for line in item.lines)
    val = getattr(item, field_name)
    return not (isinstance(val, str) and val.strip())


def _blank(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _dedupe(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for v in values:
        if v and v not in seen:
            seen.add(v)
            out.append(v)
    return out
