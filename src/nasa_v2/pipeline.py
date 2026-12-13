"""End-to-end ``nasa_v2`` pipeline orchestrator (body-only extraction).

Flow per email:
  1. ingest_msg_file       -> unpack .msg, archive SHA-256 blobs, clean & redact body
  2. analyze_email         -> deterministic hints (operator, network, stage, empty check)
  3. empty-body gate       -> if body_clean is empty, return a 0-token skipped envelope
  4. extract_email_with_llm -> Qwen 3.0-de extraction from email body only
  5. normalize + envelope  -> clean line codes, compute missing_fields, wrap metadata
  6. persist               -> optional Postgres schema ``v2.*`` (attachments logged as ignored)
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from nasa_v2.analyzer import EmailContext, analyze_email
from nasa_v2.config import V2Settings
from nasa_v2.llm_client import build_llm_client, extract_email_with_llm
from nasa_v2.msg_ingest import IngestedEmail, ingest_msg_file
from nasa_v2.schemas import (
    EmailAttachmentRef,
    EmailHeaderMeta,
    EmailType,
    ExtractionMeta,
    FullExtractionEnvelope,
    LLMEmailExtraction,
    ReportStage,
    compute_missing_fields,
    normalize_extraction,
)
from nasa_v2.storage import V2Database

IGNORED_ATTACHMENT_PARSER = "skipped_attachments_disabled"
IGNORED_ATTACHMENT_REASON = "attachments_ignored_body_only"


@dataclass(frozen=True)
class PipelineOutcome:
    """Result of running one ``.msg`` file through ``nasa_v2``."""

    email: IngestedEmail
    context: EmailContext
    envelope: FullExtractionEnvelope | None
    from_cache: bool = False


def process_msg_file(
    msg_path: Path,
    *,
    settings: V2Settings,
    blob_dir: Path | None = None,
    db: V2Database | None = None,
    run_id: UUID | None = None,
    llm_client: Any | None = None,
    redact_only: bool = False,
    skip_existing: bool = False,
    debug_prompt_path: Path | None = None,
) -> PipelineOutcome:
    """Run one ``.msg`` file cleanly through the body-only ``nasa_v2`` pipeline."""
    storage_dir = blob_dir if blob_dir is not None else settings.resolved_blob_dir()

    # 1. Unpack .msg, archive SHA-256 blobs, clean & redact PII
    email = ingest_msg_file(msg_path, storage_dir)

    # Check if already extracted for this run in Postgres v2.*
    if not redact_only and db is not None and run_id is not None:
        existing = db.get_existing_envelope(run_id, email.email_id)
        if existing is not None:
            return PipelineOutcome(
                email=email,
                context=analyze_email(
                    subject=email.subject,
                    body_clean=email.body_clean,
                    sender_domain=email.sender_domain,
                    attachments=email.attachments,
                ),
                envelope=None if skip_existing else existing,
                from_cache=True,
            )

    # 2. Deterministic context analysis (body-only; attachments are never parsed)
    context = analyze_email(
        subject=email.subject,
        body_clean=email.body_clean,
        sender_domain=email.sender_domain,
        attachments=email.attachments,
    )

    if redact_only:
        return PipelineOutcome(
            email=email,
            context=context,
            envelope=None,
        )

    att_refs = [
        EmailAttachmentRef(
            filename=att.filename,
            parser_used=IGNORED_ATTACHMENT_PARSER,
            date_filter_reason=IGNORED_ATTACHMENT_REASON,
        )
        for att in email.attachments
        if not att.is_ignored
    ]

    # 3. Empty-body short-circuit: skip LLM completely at 0 tokens
    if not email.body_clean.strip():
        skipped_llm = LLMEmailExtraction(
            email_type=EmailType.SONSTIGES,
            operator=context.operator_hint,
            network=context.network_hint,
            case_id=None,
            report_stage=ReportStage.UNBEKANNT,
            summary="Kein auswertbarer Text im E-Mail-Body (Anhänge werden ignoriert).",
            disruptions=[],
        )
        envelope = FullExtractionEnvelope(
            schema_version=settings.schema_version,
            email=EmailHeaderMeta(
                email_id=email.email_id,
                subject=email.subject,
                sender_domain=email.sender_domain,
                received_at=email.received_at,
                attachments=att_refs,
            ),
            missing_fields=[],
            extraction=ExtractionMeta(
                routing_method="skipped:empty_body",
                model_name=None,
                prompt_version=settings.prompt_version,
                structured_output_method=None,
                chunks_processed=0,
                validation_retries=0,
                tokens_input=0,
                tokens_output=0,
                latency_ms=0,
            ),
            llm=skipped_llm,
        )
    else:
        # 4. Call Qwen for body-only 3.0-de extraction
        shared_client = llm_client
        if shared_client is None and settings.has_llm_credentials():
            shared_client = build_llm_client(settings)

        llm_result = extract_email_with_llm(
            settings=settings,
            subject=email.subject,
            received_at=email.received_at,
            sender_domain=email.sender_domain,
            body_clean=email.body_clean,
            context=context,
            llm_client=shared_client,
            debug_prompt_path=debug_prompt_path,
        )

        # 5. Normalize & assemble FullExtractionEnvelope
        normalized = normalize_extraction(
            llm_result.extraction,
            operator_hint=context.operator_hint,
            network_hint=context.network_hint,
        )
        envelope = FullExtractionEnvelope(
            schema_version=settings.schema_version,
            email=EmailHeaderMeta(
                email_id=email.email_id,
                subject=email.subject,
                sender_domain=email.sender_domain,
                received_at=email.received_at,
                attachments=att_refs,
            ),
            missing_fields=compute_missing_fields(normalized),
            extraction=ExtractionMeta(
                routing_method="llm:body_only",
                model_name=settings.llm_model or None,
                prompt_version=settings.prompt_version,
                structured_output_method=llm_result.structured_output_method,
                chunks_processed=llm_result.chunks_processed,
                validation_retries=llm_result.validation_retries,
                tokens_input=llm_result.tokens_input,
                tokens_output=llm_result.tokens_output,
                latency_ms=llm_result.latency_ms,
            ),
            llm=normalized,
        )

    # 6. Persist to isolated Postgres schema v2.* if DB is enabled
    if db is not None and run_id is not None:
        db.save_email_and_extraction(
            run_id=run_id,
            email=email,
            envelope=envelope,
        )

    return PipelineOutcome(
        email=email,
        context=context,
        envelope=envelope,
    )
