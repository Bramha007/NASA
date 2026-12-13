"""Direct Outlook ``.msg`` unpacking, SHA-256 blob archiving, and attachment triage.

This module is intentionally database-independent so the exact same ingestion
logic runs in ``--redact-only``, ``--no-db``, and full PostgreSQL modes.
"""

import hashlib
import logging
import mimetypes
import os
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import extract_msg

from nasa_v2.cleaner import clean_email_body, strip_html

logger = logging.getLogger(__name__)

BERLIN = ZoneInfo("Europe/Berlin")

DOCUMENT_EXTENSIONS = frozenset({".pdf", ".docx", ".txt"})
TABULAR_EXTENSIONS = frozenset({".xlsx", ".xls", ".csv", ".pkt", ".zip", ".aus"})
KEPT_EXTENSIONS = DOCUMENT_EXTENSIONS | TABULAR_EXTENSIONS
_SIGNATURE_EXTENSIONS = frozenset({".p7s", ".vcf", ".ics"})
_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".svg"})
_SMALL_IMAGE_BYTES = 25_000
_IMAGE_MAGICS = (
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"GIF87a",
    b"GIF89a",
)
_SENDER_DOMAIN_RE = re.compile(r"@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")


@dataclass(frozen=True)
class IngestedAttachment:
    """One attachment archived to the v2 blob store with its triage status."""

    filename: str
    extension: str | None
    mime_type: str | None
    content_id: str | None
    size_bytes: int
    sha256_hash: str
    blob_path: str
    is_ignored: bool
    ignore_reason: str | None


@dataclass(frozen=True)
class IngestedEmail:
    """Self-contained parsed ``.msg`` record ready for date filtering and extraction."""

    email_id: str
    rfc_message_id: str | None
    in_reply_to: str | None
    references_hdr: list[str] | None
    original_filename: str
    raw_blob_path: str
    sender_domain: str | None
    received_at: datetime
    received_date: date
    subject: str | None
    body_raw: str
    body_clean: str
    attachments: list[IngestedAttachment]


def save_blob(raw_bytes: bytes, extension: str, base_dir: Path) -> tuple[str, str]:
    """Store ``raw_bytes`` once by SHA-256 and return ``(sha256_hash, relative_path)``.

    Files land at ``<base_dir>/sha256/<first2>/<sha256><ext>``. Atomic exclusive
    creation ensures duplicate files are deduplicated safely without overwrites.
    """
    payload = bytes(raw_bytes)
    digest = hashlib.sha256(payload).hexdigest()
    suffix = _normalize_blob_extension(extension)
    relative = f"sha256/{digest[:2]}/{digest}{suffix}"
    target = Path(base_dir) / "sha256" / digest[:2] / f"{digest}{suffix}"
    target.parent.mkdir(parents=True, exist_ok=True)

    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    try:
        fd = os.open(target, flags)
    except FileExistsError:
        return digest, relative

    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return digest, relative


def attachment_ignore_reason(
    extension: str | None,
    content_id: str | None,
    raw: bytes,
    size_bytes: int,
) -> str | None:
    """Return why an attachment is inline junk/metadata, or ``None`` if kept.

    Document and tabular extensions are never marked as inline junk.
    """
    ext = _normalized_extension(extension)
    if ext in KEPT_EXTENSIONS:
        return None
    if ext in _SIGNATURE_EXTENSIONS:
        return "signature_or_metadata_file"
    if ext not in _IMAGE_EXTENSIONS and ext != "":
        return None
    if content_id:
        return "inline_cid_asset"
    looks_like_image = ext in _IMAGE_EXTENSIONS or raw.startswith(_IMAGE_MAGICS)
    if looks_like_image and size_bytes < _SMALL_IMAGE_BYTES:
        return "small_inline_image"
    return None


def compute_email_id(
    received_at: datetime,
    subject: str | None,
    body_raw: str,
    attachments: list[IngestedAttachment],
) -> str:
    """SHA-256 of timestamp, subject, raw body, and sorted non-ignored attachment hashes."""
    real_hashes = sorted(att.sha256_hash for att in attachments if not att.is_ignored)
    material = f"{received_at.isoformat()}|{subject or ''}|{body_raw}|{'|'.join(real_hashes)}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def ingest_msg_file(msg_path: Path, blob_dir: Path) -> IngestedEmail:
    """Read one ``.msg`` file, archive its blobs, clean its body, and return ``IngestedEmail``."""
    path = Path(msg_path)
    storage = Path(blob_dir)
    raw_msg = path.read_bytes()
    _digest, raw_blob_path = save_blob(raw_msg, ".msg", storage)

    with extract_msg.openMsg(str(path)) as msg:
        return _parse_open_message(
            msg,
            original_filename=path.name,
            raw_blob_path=raw_blob_path,
            blob_dir=storage,
        )


def _parse_open_message(
    msg: object,
    *,
    original_filename: str,
    raw_blob_path: str,
    blob_dir: Path,
) -> IngestedEmail:
    received_at = _received_at(msg, original_filename)
    received_date = received_at.astimezone(BERLIN).date()

    # Read messageId/inReplyTo before header so extract-msg uses the native MAPI streams.
    rfc_message_id = _optional_text(msg, "messageId")
    in_reply_to = _optional_text(msg, "inReplyTo")
    header = _safe_header(msg, original_filename)
    references_hdr = _references(header)

    sender = _optional_text(msg, "sender")
    if sender is None or "@" not in sender:
        from_header = _header_get(header, "From") or _header_get(header, "from")
        if from_header:
            sender = from_header

    subject = _optional_text(msg, "subject")
    body_raw = _body_text(msg)
    sender_domain = _sender_domain(sender)
    attachments = _extract_attachments(msg, original_filename, blob_dir)

    return IngestedEmail(
        email_id=compute_email_id(received_at, subject, body_raw, attachments),
        rfc_message_id=rfc_message_id,
        in_reply_to=in_reply_to,
        references_hdr=references_hdr,
        original_filename=original_filename,
        raw_blob_path=raw_blob_path,
        sender_domain=sender_domain,
        received_at=received_at,
        received_date=received_date,
        subject=subject,
        body_raw=body_raw,
        body_clean=clean_email_body(body_raw, sender_domain or ""),
        attachments=attachments,
    )


def _received_at(msg: object, original_filename: str) -> datetime:
    try:
        value = getattr(msg, "date", None)
    except Exception as exc:
        raise ValueError(f"{original_filename} has no usable date") from exc
    if value is None:
        raise ValueError(f"{original_filename} has no usable date")
    if not isinstance(value, datetime):
        raise TypeError(f"{original_filename} has no usable date")
    if value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        return value.replace(tzinfo=BERLIN)
    return value


def _body_text(msg: object) -> str:
    """Return plain body text, falling back to stripped HTML when plain body is empty."""
    try:
        body = getattr(msg, "body", None)
    except Exception:
        logger.warning("Plain message body could not be read", exc_info=True)
        body = None
    if isinstance(body, str) and body.strip():
        return body

    try:
        html_body = getattr(msg, "htmlBody", None)
    except Exception:
        logger.warning("HTML message body could not be read", exc_info=True)
        html_body = None
    if isinstance(html_body, bytes):
        html_body = html_body.decode("utf-8", errors="replace")
    if isinstance(html_body, str) and html_body.strip():
        return strip_html(html_body)
    return body if isinstance(body, str) else ""


def _extract_attachments(
    msg: object,
    original_filename: str,
    blob_dir: Path,
) -> list[IngestedAttachment]:
    try:
        raw_attachments = list(getattr(msg, "attachments", None) or [])
    except Exception:
        logger.warning("Attachment list could not be read for %s", original_filename, exc_info=True)
        return []

    parsed: list[IngestedAttachment] = []
    for att in raw_attachments:
        filename = _attachment_filename(att)
        try:
            data = att.data
        except Exception:
            logger.warning(
                "Skipping attachment %s in %s: data could not be read",
                filename,
                original_filename,
                exc_info=True,
            )
            continue
        if isinstance(data, bytearray):
            data = bytes(data)
        elif isinstance(data, str):
            data = data.encode("utf-8")
        if not isinstance(data, bytes):
            logger.warning(
                "Skipping attachment %s in %s: data is %s, not bytes",
                filename,
                original_filename,
                type(data).__name__,
            )
            continue

        extension = _filename_extension(filename)
        content_id = _content_id(att)
        mime_type = _mime_type(att, filename)
        size_bytes = len(data)
        digest, blob_path = save_blob(data, extension or "", blob_dir)
        reason = attachment_ignore_reason(extension, content_id, data, size_bytes)
        parsed.append(
            IngestedAttachment(
                filename=filename,
                extension=extension,
                mime_type=mime_type,
                content_id=content_id,
                size_bytes=size_bytes,
                sha256_hash=digest,
                blob_path=blob_path,
                is_ignored=reason is not None,
                ignore_reason=reason,
            )
        )
    return parsed


def _attachment_filename(att: object) -> str:
    for attr in ("longFilename", "shortFilename", "name"):
        try:
            value = getattr(att, attr, None)
        except Exception:
            logger.warning("Could not read attachment attribute %s", attr, exc_info=True)
            continue
        if isinstance(value, str):
            cleaned = value.replace("\x00", "").strip()
            if cleaned:
                return cleaned
    return "unnamed"


def _filename_extension(filename: str) -> str | None:
    suffix = Path(filename).suffix.lower().strip()
    return suffix or None


def _normalized_extension(extension: str | None) -> str:
    if not extension:
        return ""
    suffix = Path(extension).suffix.lower().strip()
    if suffix:
        return suffix
    text = extension.lower().strip()
    if text.startswith(".") and "." not in text[1:]:
        return text
    return ""


def _normalize_blob_extension(extension: str) -> str:
    cleaned = (extension or "").strip().lower().replace("\\", "").replace("/", "").lstrip(".")
    return f".{cleaned}" if cleaned else ""


def _content_id(att: object) -> str | None:
    try:
        value = getattr(att, "cid", None)
    except Exception:
        logger.warning("Could not read attachment content id", exc_info=True)
        return None
    if isinstance(value, str):
        return value.strip() or None
    if value:
        text = str(value).strip()
        return text or None
    return None


def _mime_type(att: object, filename: str) -> str | None:
    try:
        value = getattr(att, "mimetype", None)
    except Exception:
        logger.warning("Could not read attachment mime type", exc_info=True)
        value = None
    if isinstance(value, str) and value.strip():
        return value.strip()
    guessed, _encoding = mimetypes.guess_type(filename)
    return guessed


def _sender_domain(sender: str | None) -> str | None:
    if not sender:
        return None
    match = _SENDER_DOMAIN_RE.search(sender)
    return match.group(1).lower().rstrip(".") if match else None


def _optional_text(msg: object, attr: str) -> str | None:
    try:
        value = getattr(msg, attr, None)
    except Exception:
        logger.warning("Could not read message attribute %s", attr, exc_info=True)
        return None
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


def _safe_header(msg: object, original_filename: str) -> object | None:
    try:
        return getattr(msg, "header", None)
    except Exception:
        logger.warning("Could not read headers from %s", original_filename, exc_info=True)
        return None


def _header_get(header: object | None, name: str) -> str | None:
    if header is None:
        return None
    value = None
    getter = getattr(header, "get", None)
    if callable(getter):
        try:
            value = getter(name)
        except Exception:
            logger.warning("Could not read header field %s", name, exc_info=True)
            value = None
    if value is None:
        try:
            value = header[name]  # type: ignore[index]
        except (KeyError, IndexError, TypeError):
            return None
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _references(header: object | None) -> list[str] | None:
    raw = _header_get(header, "References") or _header_get(header, "references")
    if raw is None:
        return None
    parts = [part for part in raw.split() if part]
    return parts or None
