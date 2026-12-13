"""Simple 2-step date filter for email attachments.

Step 1: ``check_filename_with_llm`` — ask Qwen if the filename clearly covers a
        HISTORICAL / ROLLING multi-day period ending on or before ``received_date``
        (skip immediately if so). Single dates (past, today, or future), ranges
        extending into the future (e.g. planned/ongoing ``28.10.-01.11.``), and
        month-only or dateless names proceed to Step 2.
Step 2: ``check_table_dates`` / ``check_text_dates`` — read dates inside
        CSV/Excel/TXT files:
          - 0 dates -> KEEP
          - 1 date (past, today, or future) -> KEEP
          - >1 dates with max(dates) > received_date (extends into future) -> KEEP
          - >1 dates all <= received_date (historical/rolling log) -> SKIP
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
    "%d/%m/%Y",
    "%Y/%m/%d",
    "%d.%m.%Y %H:%M",
    "%d.%m.%Y %H:%M:%S",
    "%d.%m.%y %H:%M",
    "%d.%m.%y %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d %H:%M:%S",
)

# Used only for free-text .txt files
TEXT_DATE_RE = re.compile(
    r"(?<!\d)(\d{1,2}[./]\d{1,2}[./]\d{2,4}|\d{4}[-/]\d{2}[-/]\d{2})(?!\d)"
)

FILENAME_PROMPT = """\
Decide if a PDF/DOCX email attachment should be kept or skipped based on its
filename and the email's received_date.

DEFAULT IS KEEP (keep=true). Return keep=true when ANY of these apply:
1. The filename shows a SINGLE date — past, today, or future
   (e.g. "261028_Meldung.pdf", "20261007.docx").
2. The filename shows a MULTI-DAY RANGE that extends INTO THE FUTURE after
   received_date (e.g. received_date=2026-10-28 and filename "28.10.-01.11.2026.pdf",
   "bis 01.11.2026", "02.11.-05.11.2026" — planned or ongoing disruptions).
3. The filename has NO date, OR only names a month/year (e.g. "Oktober.pdf",
   "3a_Tägliche Zugbildungsabweichung_Oktober.pdf"). NEVER skip a file just
   because it has no date or only a month name.

Return keep=false ONLY when the filename EXPLICITLY contains:
- a HISTORICAL multi-day date range ending on or before received_date
  (e.g. received_date=2026-10-28 and "01.10.-28.10.2026.pdf", "09.10.26-11.10.26.pdf"), OR
- a past calendar week (e.g. "KW41"), OR
- the word "Monatsbericht" / monthly summary report.

When uncertain, ALWAYS return keep=true.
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

    prompt = f"received_date: {received_date.isoformat()}\nsubject: {subject}\nfilename: {filename}"
    try:
        checker = llm_client.with_structured_output(FilenameCheck, method="json_mode")
        result = checker.invoke(
            [SystemMessage(content=FILENAME_PROMPT), HumanMessage(content=prompt)]
        )
        return result.keep, f"llm_filename: {result.reason}"
    except Exception as exc:  # noqa: BLE001
        return True, f"llm_filename_error ({type(exc).__name__}), check content"


def parse_cell_date(value: object) -> date | None:
    """Turn one CSV/Excel cell into a ``date`` (returns None for numbers/text/NaT)."""
    if isinstance(value, datetime):
        # pandas.NaT is a datetime subclass whose .date() returns NaT (not a real date).
        d = value.date()
        return d if type(d) is date and 2000 <= d.year <= 2100 else None
    if type(value) is date:
        return value if 2000 <= value.year <= 2100 else None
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


def decide_from_dates(dates: set[date], received_date: date | None = None) -> tuple[bool, str]:
    """Core rule: keep 0 dates, any 1 date, or multi-date ranges extending into the future."""
    if not dates:
        return True, "no_dates_in_content"
    if len(dates) == 1:
        only_date = next(iter(dates))
        return True, f"single_date ({only_date})"

    earliest, latest = min(dates), max(dates)
    if received_date is not None and latest > received_date:
        return True, f"future_date_range ({earliest}..{latest}, {len(dates)} dates)"
    return False, f"historical_multiple_dates ({earliest}..{latest}, {len(dates)} dates)"


def check_table_dates(rows: Iterable[Sequence[object]], received_date: date) -> tuple[bool, str]:
    """Step 2 for CSV/Excel: collect unique dates across all rows and apply the rule."""
    dates: set[date] = set()
    for row in rows:
        for cell in row:
            d = parse_cell_date(cell)
            if d is not None:
                dates.add(d)
    return decide_from_dates(dates, received_date)


def check_text_dates(text: str, received_date: date) -> tuple[bool, str]:
    """Step 2 for .txt files: find common date strings and apply the rule."""
    dates: set[date] = set()
    for token in TEXT_DATE_RE.findall(text or ""):
        d = parse_cell_date(token)
        if d is not None:
            dates.add(d)
    return decide_from_dates(dates, received_date)
