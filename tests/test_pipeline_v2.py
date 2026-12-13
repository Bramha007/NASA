"""Unit tests for analyzer, schemas, chunk-merging LLM client, and storage helpers."""

from nasa_v2.analyzer import analyze_email
from nasa_v2.attachments import ParsedAttachment
from nasa_v2.config import V2Settings
from nasa_v2.llm_client import extract_email_with_llm
from nasa_v2.msg_ingest import IngestedAttachment
from nasa_v2.schemas import (
    CauseCategory,
    DisruptionItem,
    EffectType,
    EmailType,
    EndKind,
    LLMEmailExtraction,
    ReportStage,
    normalize_extraction,
)
from nasa_v2.storage import sanitize_filename


class _ScriptedLLM:
    def __init__(self, responses: list[LLMEmailExtraction]) -> None:
        self._responses = list(responses)
        self.calls = 0

    def with_structured_output(self, _schema, **_kwargs):
        return self

    def invoke(self, _messages):
        self.calls += 1
        return {"raw": None, "parsed": self._responses.pop(0), "parsing_error": None}


def _sample_extraction(train_no: str) -> LLMEmailExtraction:
    return LLMEmailExtraction(
        email_type=EmailType.STOERUNGSMELDUNG,
        operator=None,
        network=None,
        case_id="3779316",
        report_stage=ReportStage.ZWISCHENMELDUNG,
        summary="Teilausfall S5.",
        disruptions=[
            DisruptionItem(
                sources=["body"],
                planned=False,
                start_date="2026-10-06",
                start_time="11:02:00",
                end_kind=EndKind.VORAUSSICHTLICH,
                lines=["S 5"],
                train_numbers=[train_no],
                cause_category=CauseCategory.PERSONAL,
                cause_raw="Betriebliches Personal DB",
                effect_primary=EffectType.TEILAUSFALL,
                impact_summary="Zug fällt aus.",
            )
        ],
    )


def test_analyzer_never_skips_and_prefers_dedicated_domain_operator() -> None:
    ctx = analyze_email(
        subject="Aktualisierung: Ausfallmeldung Linie S5 Netz MDSB",
        body_clean="Ursache: Betriebliches Personal DB",
        sender_domain="laenderbahn.com",
    )

    assert ctx.operator_hint == "Länderbahn"
    assert ctx.network_hint == "MDSB"
    assert ctx.report_stage_hint == "Zwischenmeldung"
    assert ctx.content_mode == "body_only"


def test_normalize_extraction_cleans_lines_and_fills_hints() -> None:
    raw = _sample_extraction("26936")
    # Seconds trimmed by validator
    assert raw.disruptions[0].start_time == "11:02"

    norm = normalize_extraction(raw, operator_hint="Länderbahn", network_hint="MDSB")

    assert norm.operator == "Länderbahn"
    assert norm.network == "MDSB"
    assert norm.disruptions[0].lines == ["S5"]


def test_llm_client_merges_multiple_tabular_chunks() -> None:
    rows = [f"| 06.10.2026 | {70000 + i} | RE15 | Ausfall |" for i in range(30)]
    big_md = "| Datum | Zugnr | Linie | Effekt |\n| --- | --- | --- | --- |\n" + "\n".join(rows)
    dummy_att = IngestedAttachment(
        filename="ausfaelle.csv",
        extension=".csv",
        mime_type="text/csv",
        content_id=None,
        size_bytes=len(big_md),
        sha256_hash="a" * 64,
        blob_path="sha256/aa/test.csv",
        is_ignored=False,
        ignore_reason=None,
    )
    parsed = ParsedAttachment(
        attachment=dummy_att,
        parser_used="pandas_csv",
        parsed_markdown=big_md,
        is_tabular=True,
    )

    settings = V2Settings(
        _env_file=None,
        max_attachment_chars=450,
        llm_model="qwen3-30b-a3b-instruct-2507",
    )
    scripted = _ScriptedLLM([_sample_extraction(f"7000{i}") for i in range(10)])

    result = extract_email_with_llm(
        settings=settings,
        subject="Ausfälle 06.10.2026",
        received_at="2026-10-06T10:00:00+02:00",
        sender_domain="abellio.de",
        body_clean="Siehe Anhang.",
        parsed_attachments=[parsed],
        llm_client=scripted,
    )

    assert result.chunks_processed > 1
    assert scripted.calls == result.chunks_processed
    assert len(result.extraction.disruptions) == result.chunks_processed


def test_llm_client_auto_splits_chunk_on_length_limit() -> None:
    class LengthFinishReasonError(Exception):
        pass

    class _SplitOnceLLM:
        def __init__(self) -> None:
            self.calls = 0

        def with_structured_output(self, _schema, **_kwargs):
            return self

        def invoke(self, _messages):
            self.calls += 1
            if self.calls == 1:
                raise LengthFinishReasonError("length limit was reached")
            return {"raw": None, "parsed": _sample_extraction(f"7100{self.calls}"), "parsing_error": None}

    rows = [f"| 28.10.2026 | {71000 + i} | RB33 | Zugbildungsabweichung |" for i in range(40)]
    big_md = "| Datum | Zugnr | Linie | Effekt |\n| --- | --- | --- | --- |\n" + "\n".join(rows)
    dummy_att = IngestedAttachment(
        filename="261028 ELA.csv",
        extension=".csv",
        mime_type="text/csv",
        content_id=None,
        size_bytes=len(big_md),
        sha256_hash="b" * 64,
        blob_path="sha256/bb/ela.csv",
        is_ignored=False,
        ignore_reason=None,
    )
    parsed = ParsedAttachment(
        attachment=dummy_att,
        parser_used="pandas_csv",
        parsed_markdown=big_md,
        is_tabular=True,
    )
    settings = V2Settings(_env_file=None, max_attachment_chars=8000, llm_model="qwen3-30b-a3b-instruct-2507")
    llm = _SplitOnceLLM()

    result = extract_email_with_llm(
        settings=settings,
        subject="Tägliche Meldung 28.10.2026",
        received_at="2026-10-29T01:14:49+01:00",
        sender_domain="hans-eisenbahn.de",
        body_clean="Siehe Anhang.",
        parsed_attachments=[parsed],
        llm_client=llm,
    )

    assert result.chunks_processed >= 2
    assert len(result.extraction.disruptions) == result.chunks_processed


def test_llm_client_falls_back_to_json_mode_on_json_schema_length_error() -> None:
    class LengthFinishReasonError(Exception):
        pass

    class _FallbackLLM:
        def __init__(self) -> None:
            self.methods: list[str] = []

        def with_structured_output(self, _schema, **kwargs):
            method = str(kwargs.get("method", ""))
            self.methods.append(method)
            outer = self

            class _Runner:
                def invoke(self, _messages):
                    if method == "json_schema":
                        raise LengthFinishReasonError("length limit was reached")
                    return {"raw": None, "parsed": _sample_extraction("12345"), "parsing_error": None}

            _ = outer
            return _Runner()

    settings = V2Settings(
        _env_file=None,
        llm_model="qwen3-30b-a3b-instruct-2507",
        llm_structured_method="json_schema",
    )
    llm = _FallbackLLM()
    result = extract_email_with_llm(
        settings=settings,
        subject="Fahrgastinformation RB10",
        received_at="2026-10-16T08:00:00+02:00",
        sender_domain="odeg.de",
        body_clean="Ausfall RB10.",
        llm_client=llm,
    )

    assert llm.methods == ["json_schema", "json_mode"]
    assert result.structured_output_method == "json_mode"
    assert result.extraction.disruptions[0].train_numbers == ["12345"]


def test_sanitize_filename_removes_illegal_windows_chars() -> None:
    assert sanitize_filename("Aktualisierung: ODEG * RE1 / Test?") == "Aktualisierung__ODEG___RE1___Test_"


def test_apply_attachment_ids_copies_uuid_into_output_json() -> None:
    from uuid import UUID

    from nasa_v2.schemas import (
        EmailAttachmentRef,
        EmailHeaderMeta,
        ExtractionMeta,
        FullExtractionEnvelope,
    )
    from nasa_v2.storage import _apply_attachment_ids

    att_id = UUID("11111111-1111-1111-1111-111111111111")
    envelope = FullExtractionEnvelope(
        schema_version="3.0-de",
        email=EmailHeaderMeta(
            email_id="a" * 64,
            subject="test",
            attachments=[
                EmailAttachmentRef(filename="plan.pdf", parser_used="pymupdf4llm"),
                EmailAttachmentRef(filename="notes.txt", parser_used="plain_text"),
            ],
        ),
        extraction=ExtractionMeta(routing_method="llm:body_with_docs", prompt_version="v3.1-de-v2"),
        llm=_sample_extraction("26936"),
    )

    assert _apply_attachment_ids(envelope, [("plan.pdf", att_id)])
    assert envelope.email.attachments[0].attachment_id == att_id
    assert envelope.email.attachments[1].attachment_id is None
    assert envelope.model_dump(mode="json")["email"]["attachments"][0]["attachment_id"] == str(att_id)
    assert _apply_attachment_ids(envelope, [("plan.pdf", att_id)]) is False
