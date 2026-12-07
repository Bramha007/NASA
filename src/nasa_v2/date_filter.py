"""Simple 2-step date filter for email attachments (multi-date skip only).

Step 1: ``check_filename_with_llm`` — ask Qwen if the filename clearly shows
        MULTIPLE dates / a multi-day range (skip immediately if so). Single
        dates (past, present, or future) and month-only names proceed to Step 2.
Step 2: ``check_table_dates`` / ``check_text_dates`` — read dates inside
        CSV/Excel/TXT files:
          - >1 distinct dates -> SKIP
          - 1 date (any date: past, today, or future) or 0 dates -> KEEP
"""

import re
from collections.abc import Iterable, Sequence
from datetime import date, datetime
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel

FILTERED_EXTENSIONS = {".csv", ".xlsx", ".xls", ".txt"}

DATE_FORMATS = (
    "%d.%m.%Y",
    "%Y-%m-%d",
    "%d.%m.%y",
    "%d.%m.%Y %H:%M",
    "%d.%m.%Y %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d %H:%M:%S",
)

# Used only for free-text .txt files
TEXT_DATE_RE = re.compile(r"(?<!\d)(\d{1,2}\.\d{1,2}\.\d{2,4}|\d{4}-\d{2}-\d{2})(?!\d)")

FILENAME_PROMPT = """\
Decide if an email attachment should be kept or skipped based ONLY on whether
its filename clearly covers MULTIPLE dates (a multi-day range) vs a SINGLE date.

- Return keep=false ONLY if the filename clearly shows MULTIPLE dates / a
  multi-day range (e.g. "09.10.26-11.10.26", "2026_10_16-18", "261023-25",
  "01.-06.10.2026", "bis 12.10.2026", "KW41", or explicit "Monatsbericht").
- Return keep=true if the filename shows a SINGLE date — regardless of whether
  that date is in the past, today, or the future (e.g. "261019", "20261007",
  "26_11_16") — OR has no date, OR only names a month/year (e.g. "Oktober.xlsx",
  "2026_10.xlsx" — we must inspect the rows inside to see if it has 1 date or many).

Return ONLY JSON: {"keep": true, "reason": "short reason"}
"""


class FilenameCheck(BaseModel):
    keep: bool
    reason: str


def should_date_filter(extension: str | None) -> bool:
    """Only filter CSV, Excel, and TXT; leave PDF and DOCX untouched."""
    ext = (extension or "").strip().lower()
    if ext and not ext.startswith("."):
        ext = f".{ext}"
    return ext in FILTERED_EXTENSIONS


def check_filename_with_llm(
    filename: str,
    received_date: date,
    llm_client: Any | None,
    subject: str = "",
) -> tuple[bool, str]:
    """Step 1: ask Qwen if the filename alone already disqualifies the file."""
    if llm_client is None:
        return True, "offline_check_content"

    prompt = f"subject: {subject}\nfilename: {filename}"
    try:
        checker = llm_client.with_structured_output(FilenameCheck, method="json_mode")
        result = checker.invoke(
            [SystemMessage(content=FILENAME_PROMPT), HumanMessage(content=prompt)]
        )
        return result.keep, f"llm_filename: {result.reason}"
    except Exception as exc:  # noqa: BLE001
        return True, f"llm_filename_error ({type(exc).__name__}), check content"


def parse_cell_date(value: object) -> date | None:
    """Turn one CSV/Excel cell into a ``date`` (returns None for numbers/text)."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None

    text = value.strip()
    if not text or len(text) > 30:
        return None
    for fmt in DATE_FORMATS:
        try:
            d = datetime.strptime(text, fmt).date()
            return d if 2000 <= d.year <= 2100 else None
        except ValueError:
            continue
    return None


def decide_from_dates(dates: set[date], _received_date: date | None = None) -> tuple[bool, str]:
    """Core rule: skip ONLY when >1 distinct dates appear; keep any single date or 0 dates."""
    if not dates:
        return True, "no_dates_in_content"
    if len(dates) > 1:
        return False, f"multiple_dates ({min(dates)}..{max(dates)}, {len(dates)} dates)"

    only_date = next(iter(dates))
    return True, f"single_date ({only_date})"


def check_table_dates(rows: Iterable[Sequence[object]], received_date: date) -> tuple[bool, str]:
    """Step 2 for CSV/Excel: collect unique dates from rows; stop early on a 2nd date."""
    dates: set[date] = set()
    for row in rows:
        for cell in row:
            d = parse_cell_date(cell)
            if d is not None:
                dates.add(d)
                if len(dates) > 1:
                    return decide_from_dates(dates, received_date)
    return decide_from_dates(dates, received_date)


def check_text_dates(text: str, received_date: date) -> tuple[bool, str]:
    """Step 2 for .txt files: find common date strings and apply the rule."""
    dates: set[date] = set()
    for token in TEXT_DATE_RE.findall(text or ""):
        d = parse_cell_date(token)
        if d is not None:
            dates.add(d)
    return decide_from_dates(dates, received_date)
