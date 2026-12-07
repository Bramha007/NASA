"""Operator-aware plain-text cleaning and PII redaction for ``nasa_v2``.

Combines:
- Operator-safe footer/reply cutting (rescuing Länderbahn's ``Vorgangsnummer:``
  before dropping its 18-line dispatch footer)
- Expanded German (umlaut + ASCII) and English sign-off patterns
- PII/link redaction (Outlook SafeLinks, URLs, email addresses, single-line
  German phone numbers) without corrupting German dates or train numbers
- Stripping leftover Outlook inline CID placeholders (``[cid:...]``)
"""

import re

_LAENDERBAHN_DOMAIN = "laenderbahn.com"

# Substring markers matched case-insensitively anywhere in the body.
# None match digits so German timestamps like "10.10.2026 10:00" survive intact.
_FOOTER_MARKERS: tuple[str, ...] = (
    "mit freundlichen grüßen",
    "freundliche grüße",
    "schöne grüße",
    "pflichtangaben anzeigen",
    "diese e-mail enthält möglicherweise vertrauliche",
    "diese e-mail könnte vertrauliche",
    "diese e-mail enthält vertrauliche",
    ">>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>>",
)

# Line-anchored German (including ue/ss ASCII variants) and English sign-offs.
SIGNOFF_RE = re.compile(
    r"^\s*(mit freundlichen gr(ü|ue)(ß|ss)en"
    r"|freundliche gr(ü|ue)(ß|ss)e"
    r"|viele gr(ü|ue)(ß|ss)e"
    r"|im auftrag\b|i\.\s?a\.\s|gez\.\s"
    r"|best regards|kind regards|yours sincerely"
    r"|on behalf of)",
    re.IGNORECASE | re.MULTILINE,
)

SAFELINK_RE = re.compile(r"https?://\S*safelinks\.protection\.outlook\.com\S*", re.IGNORECASE)
URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
# Uses [ \t] instead of \s so matches never span across newlines, and excludes
# "." and ":" so German dates/times (e.g. 10.10.2026 10:00) stay intact.
PHONE_RE = re.compile(r"(?:\+49|\(0\)|\b0)[\d \t/()-]{7,}\d")
CID_PLACEHOLDER_RE = re.compile(r"\[cid:[^\]]+\]", re.IGNORECASE)

_UNDERSCORE_RUN = re.compile(r"_{10,}")
_OUTLOOK_REPLY = re.compile(r"(?im)^[ \t]*von:[ \t]*")
_HTML_BREAK = re.compile(r"<br\s*/?>|</p>", re.IGNORECASE)
_HTML_TAG = re.compile(r"<[^>]+>")


def strip_html(html: str) -> str:
    """Convert basic HTML email bodies into plain text."""
    text = _HTML_BREAK.sub("\n", html or "")
    return _HTML_TAG.sub(" ", text)


def redact_pii(text: str) -> str:
    """Replace SafeLinks, URLs, email addresses, phones, and ``[cid:...]`` tags."""
    cleaned = CID_PLACEHOLDER_RE.sub("", text)
    cleaned = SAFELINK_RE.sub("[LINK]", cleaned)
    cleaned = URL_RE.sub("[LINK]", cleaned)
    cleaned = EMAIL_RE.sub("[EMAIL]", cleaned)
    cleaned = PHONE_RE.sub("[PHONE]", cleaned)
    return cleaned


def redact(text: str) -> str:
    """Cut at the first ``SIGNOFF_RE`` match, redact PII/links, and collapse spacing."""
    normalized = _normalize_newlines(text or "")
    match = SIGNOFF_RE.search(normalized)
    if match:
        normalized = normalized[: match.start()]
    return _collapse(redact_pii(normalized))


def clean_email_body(body_raw: str, sender_domain: str = "") -> str:
    """Clean one email body: cut footers/replies, redact PII, and normalize spacing.

    For ``laenderbahn.com``, ``Vorgangsnummer:`` sits below the greeting and is
    preserved; everything under that line is dropped so unrelated lines in the
    dispatch footer never reach the LLM.
    """
    text = _normalize_newlines(body_raw or "")
    domain = (sender_domain or "").strip().lower()
    if domain == _LAENDERBAHN_DOMAIN:
        kept = _through_vorgangsnummer(text)
        if kept is not None:
            return _collapse(redact_pii(kept))
    return _collapse(redact_pii(_cut_footer(text)))


def _normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _collapse(text: str) -> str:
    lines = [line.rstrip() for line in text.split("\n")]
    collapsed = re.sub(r"\n{3,}", "\n\n", "\n".join(lines))
    return collapsed.strip()


def _through_vorgangsnummer(text: str) -> str | None:
    """Keep every line up to and including ``Vorgangsnummer:``."""
    lines = text.split("\n")
    for index, line in enumerate(lines):
        if line.strip().lower().startswith("vorgangsnummer:"):
            return "\n".join(lines[: index + 1])
    return None


def _cut_footer(text: str) -> str:
    """Drop text starting at the earliest sign-off, legal footer, or reply chain."""
    lowered = text.lower()
    cut_at: int | None = None

    def consider(index: int) -> None:
        nonlocal cut_at
        if index >= 0 and (cut_at is None or index < cut_at):
            cut_at = index

    for marker in _FOOTER_MARKERS:
        consider(lowered.find(marker))
    for match in SIGNOFF_RE.finditer(text):
        consider(match.start())
    for match in _UNDERSCORE_RUN.finditer(text):
        consider(match.start())
    for match in _OUTLOOK_REPLY.finditer(text):
        consider(match.start())

    if cut_at is None:
        return text
    return text[:cut_at]
