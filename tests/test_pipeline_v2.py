"""Unit tests for the body-only nasa_v2 pipeline, analyzer, schemas, LLM client, and storage."""

from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID

import nasa_v2.pipeline as pipeline_mod
from nasa_v2.analyzer import analyze_email
from nasa_v2.config import V2Settings
from nasa_v2.llm_client import extract_email_with_llm
from nasa_v2.msg_ingest import IngestedAttachment, IngestedEmail
from nasa_v2.pipeline import (
    IGNORED_ATTACHMENT_PARSER,
    IGNORED_ATTACHMENT_REASON,
    process_msg_file,
)
from nasa_v2.schemas import (
    CauseCategory,
    DisruptionItem,
    EffectType,
    EmailAttachmentRef,
    EmailHeaderMeta,
    EmailType,
    EndKind,
    ExtractionMeta,
    FullExtractionEnvelope,
    LLMEmailExtraction,
    ReportStage,
    normalize_extraction,
)
from nasa_v2.storage import _apply_attachment_ids, sanitize_filename


class _SpyLLM:
    def __init__(self, response: LLMEmailExtraction) -> None:
        self._response = response
        self.calls = 0
        self.prompts: list[str] = []

    def with_structured_output(self, _schema, **_kwargs):
        return self

    def invoke(self, messages):
        self.calls += 1
        self.prompts.append(str(messages[-1].content))
        return {"raw": None, "parsed": self._response, "parsing_error": None}


def _sample_extraction(
    train_no: str,
    *,
    email_type: EmailType = EmailType.STOERUNGSMELDUNG,
    planned: bool = False,
) -> LLMEmailExtraction:
    return LLMEmailExtraction(
        email_type=email_type,
        operator=None,
        network=None,
        case_id="3779316",
        report_stage=ReportStage.ZWISCHENMELDUNG,
        summary="Teilausfall S5.",
        disruptions=[
            DisruptionItem(
                sources=["body"],
                planned=planned,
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


def _sample_attachment(filename: str, *, is_ignored: bool = False) -> IngestedAttachment:
    ext = Path(filename).suffix.lower() or None
    return IngestedAttachment(
        filename=filename,
        extension=ext,
        mime_type="application/octet-stream",
        content_id="cid:logo" if is_ignored else None,
        size_bytes=1024,
        sha256_hash="a" * 64,
        blob_path=f"sha256/aa/{'a' * 64}{ext or ''}",
        is_ignored=is_ignored,
        ignore_reason="inline_cid_asset" if is_ignored else None,
    )


def _sample_email(body_clean: str, attachments: list[IngestedAttachment] | None = None) -> IngestedEmail:
    return IngestedEmail(
        email_id="e" * 64,
        rfc_message_id="<msg-1@example.de>",
        in_reply_to=None,
        references_hdr=None,
        original_filename="sample.msg",
        raw_blob_path="sha256/ee/sample.msg",
        sender_domain="laenderbahn.com",
        received_at=datetime(2026, 10, 6, 10, 0, tzinfo=UTC),
        received_date=date(2026, 10, 6),
        subject="Aktualisierung: Ausfallmeldung Linie S5 Netz MDSB",
        body_raw=body_clean,
        body_clean=body_clean,
        attachments=attachments or [],
    )


def test_analyzer_prefers_dedicated_domain_and_flags_empty_body() -> None:
    atts = [_sample_attachment("261006 ELA.csv"), _sample_attachment("logo.png", is_ignored=True)]
    ctx = analyze_email(
        subject="Aktualisierung: Ausfallmeldung Linie S5 Netz MDSB",
        body_clean="Ursache: Betriebliches Personal DB",
        sender_domain="laenderbahn.com",
        attachments=atts,
    )

    assert ctx.operator_hint == "Länderbahn"
    assert ctx.network_hint == "MDSB"
    assert ctx.report_stage_hint == "Zwischenmeldung"
    assert ctx.content_mode == "body_only"
    assert ctx.ignored_attachments == ["261006 ELA.csv"]

    empty_ctx = analyze_email(
        subject="Tägliche Meldung",
        body_clean="   \n  ",
        sender_domain="hans-eisenbahn.de",
        attachments=atts,
    )
    assert empty_ctx.content_mode == "empty_body"


def test_normalize_extraction_cleans_lines_and_fills_hints() -> None:
    raw = _sample_extraction("26936")
    # Seconds trimmed by validator
    assert raw.disruptions[0].start_time == "11:02"

    norm = normalize_extraction(raw, operator_hint="Länderbahn", network_hint="MDSB")

    assert norm.operator == "Länderbahn"
    assert norm.network == "MDSB"
    assert norm.disruptions[0].lines == ["S5"]


def test_process_msg_file_skips_empty_body_at_zero_tokens(monkeypatch, tmp_path: Path) -> None:
    email = _sample_email(
        body_clean="   ",
        attachments=[
            _sample_attachment("261006 ELA.csv"),
            _sample_attachment("signature.png", is_ignored=True),
        ],
    )
    monkeypatch.setattr(pipeline_mod, "ingest_msg_file", lambda _path, _blob: email)

    spy = _SpyLLM(_sample_extraction("26936"))
    settings = V2Settings(_env_file=None, llm_model="qwen3-30b-a3b-instruct-2507")

    outcome = process_msg_file(
        tmp_path / "empty.msg",
        settings=settings,
        blob_dir=tmp_path,
        llm_client=spy,
    )

    assert spy.calls == 0
    assert outcome.envelope is not None
    assert outcome.envelope.extraction.routing_method == "skipped:empty_body"
    assert outcome.envelope.extraction.tokens_input == 0
    assert outcome.envelope.extraction.tokens_output == 0
    assert outcome.envelope.llm.disruptions == []
    assert len(outcome.envelope.email.attachments) == 1
    assert outcome.envelope.email.attachments[0].filename == "261006 ELA.csv"
    assert outcome.envelope.email.attachments[0].parser_used == IGNORED_ATTACHMENT_PARSER
    assert outcome.envelope.email.attachments[0].date_filter_reason == IGNORED_ATTACHMENT_REASON


def test_process_msg_file_body_only_ignores_attachments_and_extracts_body(
    monkeypatch, tmp_path: Path
) -> None:
    email = _sample_email(
        body_clean="Geplante Bauarbeiten auf Linie S5 am 06.10.2026, Zug 26936 fällt aus.",
        attachments=[_sample_attachment("Baufahrplan.pdf")],
    )
    monkeypatch.setattr(pipeline_mod, "ingest_msg_file", lambda _path, _blob: email)

    spy = _SpyLLM(_sample_extraction("26936", email_type=EmailType.BAUARBEITEN, planned=True))
    settings = V2Settings(_env_file=None, llm_model="qwen3-30b-a3b-instruct-2507")

    outcome = process_msg_file(
        tmp_path / "planned.msg",
        settings=settings,
        blob_dir=tmp_path,
        llm_client=spy,
    )

    assert spy.calls == 1
    assert "<attachment" not in spy.prompts[0]
    assert "Baufahrplan.pdf" not in spy.prompts[0]
    assert "Geplante Bauarbeiten" in spy.prompts[0]
    assert outcome.envelope is not None
    assert outcome.envelope.extraction.routing_method == "llm:body_only"
    assert outcome.envelope.llm.email_type == EmailType.BAUARBEITEN
    assert outcome.envelope.llm.disruptions[0].planned is True
    assert outcome.envelope.email.attachments[0].parser_used == IGNORED_ATTACHMENT_PARSER


def test_llm_client_falls_back_to_json_mode_on_json_schema_length_error() -> None:
    class LengthFinishReasonError(Exception):
        pass

    class _FallbackLLM:
        def __init__(self) -> None:
            self.methods: list[str] = []

        def with_structured_output(self, _schema, **kwargs):
            method = str(kwargs.get("method", ""))
            self.methods.append(method)

            class _Runner:
                def invoke(self, _messages):
                    if method == "json_schema":
                        raise LengthFinishReasonError("length limit was reached")
                    return {"raw": None, "parsed": _sample_extraction("12345"), "parsing_error": None}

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
    att_id = UUID("11111111-1111-1111-1111-111111111111")
    envelope = FullExtractionEnvelope(
        schema_version="3.0-de",
        email=EmailHeaderMeta(
            email_id="a" * 64,
            subject="test",
            attachments=[
                EmailAttachmentRef(filename="plan.pdf", parser_used=IGNORED_ATTACHMENT_PARSER),
                EmailAttachmentRef(filename="notes.txt", parser_used=IGNORED_ATTACHMENT_PARSER),
            ],
        ),
        extraction=ExtractionMeta(routing_method="llm:body_only", prompt_version="v3.1-de-v2"),
        llm=_sample_extraction("26936"),
    )

    assert _apply_attachment_ids(envelope, [("plan.pdf", att_id)])
    assert envelope.email.attachments[0].attachment_id == att_id
    assert envelope.email.attachments[1].attachment_id is None
    assert envelope.model_dump(mode="json")["email"]["attachments"][0]["attachment_id"] == str(att_id)
    assert _apply_attachment_ids(envelope, [("plan.pdf", att_id)]) is False
