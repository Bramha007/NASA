"""Parse email attachments for ``nasa_v2`` (PDF, DOCX, TXT, CSV, Excel).

- Stage 1 (all parseable files: PDF, DOCX, TXT, CSV, Excel): fast Qwen filename
  check to skip obvious past/rolling/multi-date files before reading disk.
- Stage 2 (CSV, Excel, TXT): content date check (keep only 1 date >= received_date,
  or 0 dates). PDF and DOCX parsing itself stays unchanged from v1.
- Large Markdown tables can be split with ``chunk_table_markdown`` (repeating
  the header row on every chunk) so no spreadsheet rows are dropped.
"""

import csv
import io
import logging
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import pymupdf4llm

from nasa_v2.date_filter import (
    check_filename_with_llm,
    check_table_dates,
    check_text_dates,
)
from nasa_v2.msg_ingest import IngestedAttachment

logger = logging.getLogger(__name__)

TABULAR_PARSE_EXTS = {".csv", ".xlsx", ".xls"}
DOC_PARSE_EXTS = {".pdf", ".docx", ".txt"}
ALL_PARSE_EXTS = TABULAR_PARSE_EXTS | DOC_PARSE_EXTS
_TRUNCATION_MARKER = "\n\n[... Text gekürzt, vollständiger Text liegt in der Datenbank ...]"


@dataclass(frozen=True)
class ParsedAttachment:
    """Result of parsing (or skipping) one attachment."""

    attachment: IngestedAttachment
    parser_used: str
    parsed_markdown: str | None
    date_filter_reason: str | None = None
    is_tabular: bool = False


CacheLookup = Callable[[str], str | None]


def parse_attachments(
    attachments: list[IngestedAttachment],
    blob_dir: Path,
    received_date: date,
    *,
    subject: str = "",
    llm_client: Any | None = None,
    cache_lookup: CacheLookup | None = None,
    max_tabular_mb: int = 20,
) -> list[ParsedAttachment]:
    """Parse all attachments of one email, applying the date gate to CSV/Excel/TXT."""
    results: list[ParsedAttachment] = []
    for att in attachments:
        results.append(
            parse_one_attachment(
                att,
                blob_dir,
                received_date,
                subject=subject,
                llm_client=llm_client,
                cache_lookup=cache_lookup,
                max_tabular_mb=max_tabular_mb,
            )
        )
    return results


def parse_one_attachment(
    att: IngestedAttachment,
    blob_dir: Path,
    received_date: date,
    *,
    subject: str = "",
    llm_client: Any | None = None,
    cache_lookup: CacheLookup | None = None,
    max_tabular_mb: int = 20,
) -> ParsedAttachment:
    """Parse or skip a single attachment."""
    if att.is_ignored:
        return ParsedAttachment(att, parser_used="ignored_inline", parsed_markdown=None)

    ext = _norm_ext(att.extension)
    if ext not in ALL_PARSE_EXTS:
        return ParsedAttachment(att, parser_used="skipped_unsupported", parsed_markdown=None)

    is_tabular = ext in TABULAR_PARSE_EXTS
    file_path = Path(blob_dir) / att.blob_path

    # Stage 1 (all parseable files, including PDF/DOCX): fast Qwen filename check.
    keep_name, name_reason = check_filename_with_llm(
        att.filename, received_date, llm_client, subject=subject
    )
    if not keep_name:
        return ParsedAttachment(
            att,
            parser_used="skipped_date_filter",
            parsed_markdown=None,
            date_filter_reason=name_reason,
            is_tabular=is_tabular,
        )

    if is_tabular and att.size_bytes > max_tabular_mb * 1024 * 1024:
        return ParsedAttachment(
            att,
            parser_used="skipped_too_large",
            parsed_markdown=None,
            date_filter_reason=f"exceeds_{max_tabular_mb}mb_limit",
            is_tabular=True,
        )

    # PDF and DOCX: unchanged parsing from v1 (cache hit -> parse directly).
    if ext in {".pdf", ".docx"}:
        cached = cache_lookup(att.sha256_hash) if cache_lookup else None
        if cached is not None:
            return ParsedAttachment(
                att,
                parser_used="cache_hit",
                parsed_markdown=cached,
                date_filter_reason=name_reason,
            )
        try:
            if ext == ".pdf":
                return ParsedAttachment(
                    att,
                    parser_used="pymupdf4llm",
                    parsed_markdown=pymupdf4llm.to_markdown(str(file_path)),
                    date_filter_reason=name_reason,
                )
            return ParsedAttachment(
                att,
                parser_used="docx_xml",
                parsed_markdown=_read_docx(file_path),
                date_filter_reason=name_reason,
            )
        except Exception as exc:
            logger.warning("Failed to parse %s: %s", att.filename, exc, exc_info=True)
            return ParsedAttachment(
                att, parser_used="parse_error", parsed_markdown=None, date_filter_reason=str(exc)
            )

    # TXT: decode -> Stage 2 content date check.
    if ext == ".txt":
        text = _read_text(file_path)
        keep, reason = check_text_dates(text, received_date)
        if not keep:
            return ParsedAttachment(
                att, parser_used="skipped_date_filter", parsed_markdown=None, date_filter_reason=reason
            )
        return ParsedAttachment(
            att, parser_used="plain_text", parsed_markdown=text, date_filter_reason=reason
        )

    # CSV / Excel: read sheets with pandas -> Stage 2 content date check -> Markdown table.
    try:
        sheets = _read_csv_sheets(file_path) if ext == ".csv" else _read_excel_sheets(file_path)
    except Exception as exc:
        logger.warning("Failed to read tabular file %s: %s", att.filename, exc, exc_info=True)
        return ParsedAttachment(
            att,
            parser_used="parse_error",
            parsed_markdown=None,
            date_filter_reason=str(exc),
            is_tabular=True,
        )

    all_rows = (row for _sheet, df in sheets for row in df.itertuples(index=False, name=None))
    keep, reason = check_table_dates(all_rows, received_date)
    if not keep:
        return ParsedAttachment(
            att,
            parser_used="skipped_date_filter",
            parsed_markdown=None,
            date_filter_reason=reason,
            is_tabular=True,
        )

    markdown = _sheets_to_markdown(sheets)
    parser_name = "pandas_csv" if ext == ".csv" else "pandas_excel"
    return ParsedAttachment(
        att,
        parser_used=parser_name,
        parsed_markdown=markdown or None,
        date_filter_reason=reason,
        is_tabular=True,
    )


def slice_for_llm(text: str, max_chars: int = 8000) -> str:
    """Trim free-text documents (PDF/DOCX/TXT) cleanly to ``max_chars``."""
    if len(text) <= max_chars:
        return text
    budget = max(0, max_chars - len(_TRUNCATION_MARKER))
    window = text[:budget]
    cut = window.rfind(" ")
    snippet = window[:cut].rstrip() if cut > budget // 2 else window.rstrip()
    return snippet + _TRUNCATION_MARKER


def chunk_table_markdown(markdown: str, max_chars: int = 8000) -> list[str]:
    """Split a large Markdown table into chunks <= ``max_chars``, repeating headers."""
    text = (markdown or "").strip()
    if not text or len(text) <= max_chars:
        return [text] if text else []

    lines = text.splitlines()
    # Keep header + separator lines (or sheet title + header + separator) on every chunk.
    header_end = 0
    for idx, line in enumerate(lines[:5]):
        if line.startswith("| ---"):
            header_end = idx + 1
            break
    header = lines[:header_end]
    body_lines = lines[header_end:] if header_end else lines

    chunks: list[str] = []
    current = list(header)
    current_len = sum(len(line) + 1 for line in current)

    for line in body_lines:
        if current_len + len(line) + 1 > max_chars and len(current) > len(header):
            chunks.append("\n".join(current))
            current = list(header)
            current_len = sum(len(line) + 1 for line in current)
        current.append(line)
        current_len += len(line) + 1

    if len(current) > len(header) or not chunks:
        chunks.append("\n".join(current))
    return chunks


# --- Tabular readers (pandas) ------------------------------------------------


def _read_csv_sheets(path: Path) -> list[tuple[str, Any]]:
    import pandas as pd

    text = _read_text(path)
    if not text.strip():
        return []
    sep = _detect_csv_delimiter(text)
    df = pd.read_csv(io.StringIO(text), sep=sep, dtype=str, keep_default_na=False)
    df = _drop_empty_rows_and_cols(df)
    return [("CSV", df)] if not df.empty else []


def _read_excel_sheets(path: Path) -> list[tuple[str, Any]]:
    import pandas as pd

    raw_sheets = pd.read_excel(path, sheet_name=None)
    cleaned: list[tuple[str, Any]] = []
    for name, df in raw_sheets.items():
        df = _drop_empty_rows_and_cols(df)
        if not df.empty:
            cleaned.append((str(name), df))
    return cleaned


def _drop_empty_rows_and_cols(df: Any) -> Any:
    df = df.dropna(how="all").dropna(axis=1, how="all")
    non_empty_rows = df.apply(lambda row: any(str(v).strip() not in {"", "nan", "None"} for v in row), axis=1)
    return df[non_empty_rows]


def _detect_csv_delimiter(sample_text: str) -> str:
    head = "\n".join(sample_text.splitlines()[:10])
    try:
        dialect = csv.Sniffer().sniff(head, delimiters=";,|\t")
        return dialect.delimiter
    except csv.Error:
        return ";" if head.count(";") > head.count(",") else ","


def _sheets_to_markdown(sheets: list[tuple[str, Any]]) -> str:
    blocks: list[str] = []
    multi = len(sheets) > 1
    for sheet_name, df in sheets:
        cols = [str(c).replace("|", "/").strip() for c in df.columns]
        lines = []
        if multi:
            lines.append(f"### Sheet: {sheet_name}")
        lines.append("| " + " | ".join(cols) + " |")
        lines.append("| " + " | ".join("---" for _ in cols) + " |")
        for row in df.itertuples(index=False, name=None):
            cells = [_format_cell(v) for v in row]
            lines.append("| " + " | ".join(cells) + " |")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _format_cell(value: object) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    if text.lower() in {"nan", "nat", "none"}:
        return ""
    return text.replace("|", "/").replace("\r\n", " ").replace("\n", " ")


# --- Text & DOCX readers (same as v1) ---------------------------------------


def _read_text(path: Path) -> str:
    payload = path.read_bytes()
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return payload.decode(encoding)
        except UnicodeDecodeError:
            continue
    return payload.decode("latin-1")


def _read_docx(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        payload = archive.read("word/document.xml")
    root = ET.fromstring(payload)
    body = next((n for n in root.iter() if n.tag.rsplit("}", 1)[-1] == "body"), None)
    if body is None:
        return ""

    blocks: list[str] = []
    for child in body:
        kind = child.tag.rsplit("}", 1)[-1]
        if kind == "p":
            text = _paragraph_text(child)
            if text:
                blocks.append(text)
        elif kind == "tbl":
            for row in child:
                if row.tag.rsplit("}", 1)[-1] != "tr":
                    continue
                cells = [
                    " ".join(
                        _paragraph_text(p)
                        for p in cell.iter()
                        if p.tag.rsplit("}", 1)[-1] == "p" and _paragraph_text(p)
                    )
                    for cell in row
                    if cell.tag.rsplit("}", 1)[-1] == "tc"
                ]
                if any(c.strip() for c in cells):
                    blocks.append(" | ".join(cells))
    return "\n\n".join(blocks)


def _paragraph_text(paragraph: ET.Element) -> str:
    parts: list[str] = []
    for node in paragraph.iter():
        name = node.tag.rsplit("}", 1)[-1]
        if name == "t" and node.text:
            parts.append(node.text)
        elif name == "tab":
            parts.append("\t")
        elif name == "br":
            parts.append("\n")
    return "".join(parts).strip()


def _norm_ext(extension: str | None) -> str:
    cleaned = (extension or "").strip().lower()
    if not cleaned or cleaned in {"no_ext", "none"}:
        return ""
    return cleaned if cleaned.startswith(".") else f".{cleaned}"
