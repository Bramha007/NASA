"""Non-skipping email pre-analyzer for ``nasa_v2`` (replaces v1's Bucket C pre-router).

Every email goes to the LLM — nothing is skipped or bucketed here.
This module simply collects reliable deterministic context (operator, network,
report stage, and attachment content mode) to pass into the prompt and
post-processing.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from nasa_v2.attachments import ParsedAttachment

_SHARED_GATEWAY = "rz.etc-consult.de"

# Dedicated operator domains (checked BEFORE body text so a cause like
# "Betriebliches Personal DB" in a Länderbahn email never overrides the sender).
DOMAIN_OPERATORS: dict[str, str] = {
    "deutschebahn.com": "DB Regio",
    "abellio.de": "Abellio",
    "laenderbahn.com": "Länderbahn",
    "hsb-wr.de": "HSB",
    "hans-eisenbahn.de": "HANS",
    "odeg.de": "ODEG",
    "erfurter-bahn.de": "Erfurter Bahn",
    "eb-stb.de": "Erfurter Bahn",
    "vbb.de": "VBB",
    "desag-holding.de": "HANS",
}

# Text fallback used for shared gateways (rz.etc-consult.de) or unknown domains.
TEXT_OPERATORS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bODEG\b|Ostdeutsche Eisenbahn", re.IGNORECASE), "ODEG"),
    (re.compile(r"\bHANS\b|HANSeatische", re.IGNORECASE), "HANS"),
    (re.compile(r"DB Regio|Deutsche Bahn", re.IGNORECASE), "DB Regio"),
    (re.compile(r"\bAbellio\b", re.IGNORECASE), "Abellio"),
    (re.compile(r"Länderbahn|Laenderbahn|\bDLB\b", re.IGNORECASE), "Länderbahn"),
    (re.compile(r"\bHSB\b|Harzer Schmalspurbahnen", re.IGNORECASE), "HSB"),
    (re.compile(r"Erfurter Bahn", re.IGNORECASE), "Erfurter Bahn"),
    (re.compile(r"\bVBB\b", re.IGNORECASE), "VBB"),
)

_NETWORK_RE = re.compile(r"\bNetz\s+([A-Z][A-Z0-9]{1,7})\b")
_PLANNED_RE = re.compile(
    r"fahrgastinformation|bauarbeit|baumaßnahme|baufahrplan|fahrplanänderung|fplo",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class EmailContext:
    """Deterministic hints attached to an email before calling Qwen."""

    content_mode: str  # "body_only" | "body_with_docs" | "body_with_tabular" | "mixed"
    operator_hint: str | None
    network_hint: str | None
    report_stage_hint: str | None
    has_planned_signal: bool
    kept_doc_names: list[str]
    kept_tabular_names: list[str]
    skipped_attachments: list[str]


def analyze_email(
    *,
    subject: str | None,
    body_clean: str | None,
    sender_domain: str | None,
    parsed_attachments: Sequence[ParsedAttachment] = (),
) -> EmailContext:
    """Inspect headers, cleaned body, and parsed attachments without skipping any email."""
    subj = subject or ""
    body = body_clean or ""

    kept_docs: list[str] = []
    kept_tabular: list[str] = []
    skipped: list[str] = []

    for item in parsed_attachments:
        if item.parsed_markdown:
            if item.is_tabular:
                kept_tabular.append(item.attachment.filename)
            else:
                kept_docs.append(item.attachment.filename)
        elif item.parser_used.startswith("skipped_"):
            detail = item.date_filter_reason or item.parser_used
            skipped.append(f"{item.attachment.filename} ({detail})")

    if kept_docs and kept_tabular:
        mode = "mixed"
    elif kept_tabular:
        mode = "body_with_tabular"
    elif kept_docs:
        mode = "body_with_docs"
    else:
        mode = "body_only"

    return EmailContext(
        content_mode=mode,
        operator_hint=_detect_operator(subj, body, sender_domain),
        network_hint=_detect_network(subj, body),
        report_stage_hint=_detect_report_stage(subj),
        has_planned_signal=bool(_PLANNED_RE.search(f"{subj}\n{body}")),
        kept_doc_names=kept_docs,
        kept_tabular_names=kept_tabular,
        skipped_attachments=skipped,
    )


def _detect_operator(subject: str, body: str, sender_domain: str | None) -> str | None:
    domain = (sender_domain or "").strip().lower()
    if domain and domain != _SHARED_GATEWAY and domain in DOMAIN_OPERATORS:
        return DOMAIN_OPERATORS[domain]
    for text in (subject, body):
        for pattern, name in TEXT_OPERATORS:
            if pattern.search(text):
                return name
    return None


def _detect_network(subject: str, body: str) -> str | None:
    for text in (subject, body):
        match = _NETWORK_RE.search(text)
        if match:
            return match.group(1)
    return None


def _detect_report_stage(subject: str) -> str | None:
    lowered = subject.lower()
    if "abschlussmeldung" in lowered or "abschlußmeldung" in lowered:
        return "Abschlussmeldung"
    if "zwischenmeldung" in lowered or lowered.startswith("aktualisierung"):
        return "Zwischenmeldung"
    if "erstmeldung" in lowered:
        return "Erstmeldung"
    return None
