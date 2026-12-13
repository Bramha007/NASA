"""Unit tests for the 2-stage attachment date filter in nasa_v2."""

from datetime import date, datetime

from nasa_v2.date_filter import (
    FilenameCheck,
    check_filename_with_llm,
    check_table_dates,
    check_text_dates,
    decide_from_dates,
    parse_cell_date,
    should_date_filter,
)


class _FakeLLM:
    def __init__(self, keep: bool, reason: str) -> None:
        self._result = FilenameCheck(keep=keep, reason=reason)
        self.prompts: list[object] = []

    def with_structured_output(self, _schema, **_kwargs):
        return self

    def invoke(self, messages):
        self.prompts.append(messages)
        return self._result


def test_should_date_filter_only_csv_excel_txt() -> None:
    assert should_date_filter(".csv") is True
    assert should_date_filter(".xlsx") is True
    assert should_date_filter(".xls") is True
    assert should_date_filter(".txt") is True
    assert should_date_filter(".pdf") is False
    assert should_date_filter(".docx") is False


def test_parse_cell_date_handles_formats_and_ignores_train_numbers() -> None:
    import pandas as pd

    assert parse_cell_date("06.10.2026") == date(2026, 10, 6)
    assert parse_cell_date("06.10.2026 11:02:00") == date(2026, 10, 6)
    assert parse_cell_date("2026-10-06") == date(2026, 10, 6)
    assert parse_cell_date("06.10.26") == date(2026, 10, 6)
    assert parse_cell_date(datetime(2026, 10, 6, 9, 30)) == date(2026, 10, 6)
    assert parse_cell_date(pd.Timestamp("2026-10-06 09:30:00")) == date(2026, 10, 6)
    assert parse_cell_date(date(2026, 10, 6)) == date(2026, 10, 6)
    # Empty Excel datetime cells (pd.NaT) and Excel 1899 time-only epochs must be ignored
    assert parse_cell_date(pd.NaT) is None
    assert parse_cell_date(datetime(1899, 12, 30, 14, 30)) is None
    assert parse_cell_date(74827) is None
    assert parse_cell_date("74827") is None
    assert parse_cell_date("RE15") is None


def test_decide_from_dates_core_rules() -> None:
    today = date(2026, 10, 28)

    # Single current date -> KEEP
    keep, reason = decide_from_dates({date(2026, 10, 28)}, today)
    assert keep is True
    assert "single_date" in reason

    # Single future date -> KEEP
    keep, reason = decide_from_dates({date(2026, 11, 16)}, today)
    assert keep is True
    assert "single_date" in reason

    # Single past date (e.g. yesterday's daily correction) -> KEEP
    keep, reason = decide_from_dates({date(2026, 10, 27)}, today)
    assert keep is True
    assert "single_date" in reason

    # Planned range from current to future (e.g. Oct 28 -> Nov 1) -> KEEP
    keep, reason = decide_from_dates({date(2026, 10, 28), date(2026, 11, 1)}, today)
    assert keep is True
    assert "future_date_range" in reason

    # Ongoing disruption extending into future (received Oct 29, Oct 28 -> Nov 1) -> KEEP
    keep, reason = decide_from_dates({date(2026, 10, 28), date(2026, 11, 1)}, date(2026, 10, 29))
    assert keep is True
    assert "future_date_range" in reason

    # Pure future planned range -> KEEP
    keep, reason = decide_from_dates({date(2026, 11, 2), date(2026, 11, 5)}, today)
    assert keep is True
    assert "future_date_range" in reason

    # Rolling historical log up to today (1st..28th) -> SKIP
    keep, reason = decide_from_dates({date(2026, 10, 1), date(2026, 10, 28)}, today)
    assert keep is False
    assert "historical_multiple_dates" in reason

    # Historical past range (9th..11th received 28th) -> SKIP
    keep, reason = decide_from_dates({date(2026, 10, 9), date(2026, 10, 11)}, today)
    assert keep is False
    assert "historical_multiple_dates" in reason

    # No dates -> KEEP
    keep, _ = decide_from_dates(set(), today)
    assert keep is True


def test_check_table_dates_keeps_future_ranges_and_skips_rolling_logs() -> None:
    today = date(2026, 10, 28)

    same_day_rows = [
        ("Datum", "Zugnr", "Linie"),
        ("28.10.2026", "74827", "RE15"),
        ("28.10.2026", "74828", "RE15"),
    ]
    keep, _ = check_table_dates(same_day_rows, today)
    assert keep is True

    # Current-to-future planned table -> KEEP (must scan past row 2!)
    planned_future_rows = [
        ("Datum", "Zugnr"),
        ("28.10.2026", "74827"),
        ("29.10.2026", "74828"),
        ("01.11.2026", "74829"),
    ]
    keep, reason = check_table_dates(planned_future_rows, today)
    assert keep is True
    assert "future_date_range" in reason

    rolling_rows = [
        ("Datum", "Zugnr"),
        ("28.10.2026", "74827"),
        ("27.10.2026", "74820"),
        ("01.10.2026", "74810"),
    ]
    keep, reason = check_table_dates(rolling_rows, today)
    assert keep is False
    assert "historical_multiple_dates" in reason


def test_check_text_dates() -> None:
    today = date(2026, 10, 28)
    keep, _ = check_text_dates("Ausfall am 28.10.2026 auf Linie S5.", today)
    assert keep is True

    # Planned disruption from today into future -> KEEP
    keep, reason = check_text_dates("Bauarbeiten vom 28.10.2026 bis 01.11.2026 auf Linie RE15.", today)
    assert keep is True
    assert "future_date_range" in reason

    # Historical rolling range -> SKIP
    keep, reason = check_text_dates("Bericht 01.10.2026 bis 28.10.2026", today)
    assert keep is False
    assert "historical_multiple_dates" in reason


def test_check_filename_with_llm() -> None:
    today = date(2026, 10, 28)

    # Offline fallback keeps so Stage 2 runs
    keep, _ = check_filename_with_llm("Oktober.xlsx", today, llm_client=None)
    assert keep is True

    # LLM skips explicit historical multi-date range and receives received_date in prompt
    fake_skip = _FakeLLM(keep=False, reason="historical range 09.10-11.10")
    keep, reason = check_filename_with_llm(
        "operative Zugausfälle 09.10.26-11.10.26.csv", today, llm_client=fake_skip
    )
    assert keep is False
    assert "historical" in reason
    assert len(fake_skip.prompts) == 1
    assert "received_date: 2026-10-28" in str(fake_skip.prompts[0][1].content)
