"""Unit tests for CSV, Excel, TXT parsing, date gating, and row chunking in nasa_v2."""

from datetime import date
from pathlib import Path

import pandas as pd

from nasa_v2.attachments import chunk_table_markdown, parse_one_attachment
from nasa_v2.date_filter import FilenameCheck
from nasa_v2.msg_ingest import IngestedAttachment, save_blob


class _FakeFilenameLLM:
    def __init__(self, keep: bool = True, reason: str = "ok") -> None:
        self._result = FilenameCheck(keep=keep, reason=reason)
        self.calls = 0

    def with_structured_output(self, _schema, **_kwargs):
        return self

    def invoke(self, _messages):
        self.calls += 1
        return self._result


def _make_attachment(tmp_path: Path, filename: str, raw: bytes) -> IngestedAttachment:
    ext = Path(filename).suffix.lower() or None
    sha, rel = save_blob(raw, ext or "", tmp_path)
    return IngestedAttachment(
        filename=filename,
        extension=ext,
        mime_type=None,
        content_id=None,
        size_bytes=len(raw),
        sha256_hash=sha,
        blob_path=rel,
        is_ignored=False,
        ignore_reason=None,
    )


def test_german_semicolon_csv_current_date_is_parsed_to_markdown(tmp_path: Path) -> None:
    csv_bytes = "Datum;Zugnr;Linie;Ursache\n06.10.2026;74827;RE 15;Personalmangel\n".encode("cp1252")
    att = _make_attachment(tmp_path, "Oktober_2026_Ausfaelle.csv", csv_bytes)

    parsed = parse_one_attachment(att, tmp_path, date(2026, 10, 6))

    assert parsed.parser_used == "pandas_csv"
    assert parsed.is_tabular is True
    assert parsed.parsed_markdown is not None
    assert "| Datum | Zugnr | Linie | Ursache |" in parsed.parsed_markdown
    assert "74827" in parsed.parsed_markdown


def test_excel_with_rolling_past_to_today_dates_is_skipped(tmp_path: Path) -> None:
    excel_file = tmp_path / "rolling.xlsx"
    df = pd.DataFrame(
        {
            "Datum": ["06.10.2026", "01.10.2026"],
            "Zugnr": ["74827", "74801"],
        }
    )
    df.to_excel(excel_file, index=False)
    att = _make_attachment(tmp_path, "3a_Oktober.xlsx", excel_file.read_bytes())

    parsed = parse_one_attachment(att, tmp_path, date(2026, 10, 6))

    assert parsed.parser_used == "skipped_date_filter"
    assert parsed.parsed_markdown is None
    assert parsed.date_filter_reason and "multiple_dates" in parsed.date_filter_reason


def test_excel_with_single_past_date_is_kept(tmp_path: Path) -> None:
    excel_file = tmp_path / "single_past.xlsx"
    df = pd.DataFrame(
        {
            "Datum": ["19.10.2026", "19.10.2026"],
            "Zugnr": ["74827", "74828"],
            "Linie": ["RE15", "RE15"],
        }
    )
    df.to_excel(excel_file, index=False)
    att = _make_attachment(tmp_path, "261019 Operative Zugausfaelle.xlsx", excel_file.read_bytes())

    parsed = parse_one_attachment(att, tmp_path, date(2026, 10, 21))

    assert parsed.parser_used == "pandas_excel"
    assert parsed.parsed_markdown is not None
    assert "74828" in parsed.parsed_markdown


def test_excel_named_month_only_with_single_today_date_is_kept(tmp_path: Path) -> None:
    excel_file = tmp_path / "single.xlsx"
    df = pd.DataFrame(
        {
            "Datum": ["06.10.2026", "06.10.2026"],
            "Zugnr": ["74827", "74828"],
            "Linie": ["RE15", "RE15"],
        }
    )
    df.to_excel(excel_file, index=False)
    att = _make_attachment(tmp_path, "3a_Oktober.xlsx", excel_file.read_bytes())

    parsed = parse_one_attachment(att, tmp_path, date(2026, 10, 6))

    assert parsed.parser_used == "pandas_excel"
    assert parsed.parsed_markdown is not None
    assert "74828" in parsed.parsed_markdown


def test_pdf_runs_stage1_filename_llm_check(tmp_path: Path) -> None:
    att = _make_attachment(tmp_path, "Monatsbericht_2026-09.pdf", b"%PDF-fake")
    fake_llm = _FakeFilenameLLM(keep=False, reason="past month 2026-09")

    parsed = parse_one_attachment(att, tmp_path, date(2026, 10, 6), llm_client=fake_llm)

    assert fake_llm.calls == 1
    assert parsed.parser_used == "skipped_date_filter"
    assert parsed.parsed_markdown is None


def test_chunk_table_markdown_repeats_headers() -> None:
    rows = [f"| 06.10.2026 | {70000 + i} | RE15 | Ausfall wegen Personalmangel |" for i in range(40)]
    table = "| Datum | Zugnr | Linie | Info |\n| --- | --- | --- | --- |\n" + "\n".join(rows)

    chunks = chunk_table_markdown(table, max_chars=500)

    assert len(chunks) > 1
    for chunk in chunks:
        assert len(chunk) <= 500
        assert chunk.startswith("| Datum | Zugnr | Linie | Info |\n| --- | --- | --- | --- |")
    # Every single train number survived across chunks
    joined = "\n".join(chunks)
    assert "70000" in joined
    assert "70039" in joined
