"""End-to-end ``nasa_v2`` pipeline orchestrator for one ``.msg`` file.

Flow per email:
  1. ingest_msg_file       -> unpack .msg, archive SHA-256 blobs, clean & redact body
  2. parse_attachments     -> Stage 1 Qwen filename check (all docs) + Stage 2 content
                              date filter (CSV/Excel/TXT) + parse kept files
  3. analyze_email         -> deterministic hints (operator, network, stage, content_mode)
  4. extract_email_with_llm -> Qwen 3.0-de extraction (chunking large CSV/Excel tables)
  5. normalize + envelope  -> clean line codes, compute missing_fields, wrap metadata
  6. persist               -> optional Postgres schema ``v2.*`` + local inspection files
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from nasa_v2.analyzer import EmailContext, analyze_email
from nasa_v2.attachments import ParsedAttachment, parse_attachments
from nasa_v2.config import V2Settings
from nasa_v2.llm_client import build_llm_client, extract_email_with_llm
from nasa_v2.msg_ingest import IngestedEmail, ingest_msg_file
from nasa_v2.schemas import (
    EmailAttachmentRef,
    EmailHeaderMeta,
    ExtractionMeta,
    FullExtractionEnvelope,
    compute_missing_fields,
    normalize_extraction,
)
from nasa_v2.storage import V2Database


@dataclass(frozen=True)
class PipelineOutcome:
    """Result of running one ``.msg`` file through ``nasa_v2``."""

    email: IngestedEmail
    parsed_attachments: list[ParsedAttachment]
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
    """Run one ``.msg`` file cleanly through the entire ``nasa_v2`` pipeline."""
    storage_dir = blob_dir if blob_dir is not None else settings.resolved_blob_dir()

    # 1. Unpack .msg, archive SHA-256 blobs, clean & redact PII
    email = ingest_msg_file(msg_path, storage_dir)

    # Check if already extracted for this run in Postgres v2.*
    if not redact_only and db is not None and run_id is not None:
        existing = db.get_existing_envelope(run_id, email.email_id)
        if existing is not None:
            return PipelineOutcome(
                email=email,
                parsed_attachments=[],
                context=analyze_email(
                    subject=email.subject,
                    body_clean=email.body_clean,
                    sender_domain=email.sender_domain,
                ),
                envelope=None if skip_existing else existing,
                from_cache=True,
            )

    # Reuse one shared Qwen client for Stage 1 filename checks AND main extraction.
    shared_client = llm_client
    if shared_client is None and not redact_only and settings.has_llm_credentials():
        shared_client = build_llm_client(settings)

    # 2. Parse attachments (Stage 1 filename check on all files + Stage 2 content date gate)
    cache_lookup = db.lookup_cached_markdown if db is not None else None
    parsed_attachments = parse_attachments(
        email.attachments,
        storage_dir,
        email.received_date,
        subject=email.subject or "",
        llm_client=None if redact_only else shared_client,
        cache_lookup=cache_lookup,
        max_tabular_mb=settings.max_tabular_file_mb,
    )

    # 3. Deterministic non-skipping context analysis
    context = analyze_email(
        subject=email.subject,
        body_clean=email.body_clean,
        sender_domain=email.sender_domain,
        parsed_attachments=parsed_attachments,
    )

    if redact_only:
        return PipelineOutcome(
            email=email,
            parsed_attachments=parsed_attachments,
            context=context,
            envelope=None,
        )

    # 4. Call Qwen for 3.0-de extraction (row-chunking large CSV/Excel tables automatically)
    llm_result = extract_email_with_llm(
        settings=settings,
        subject=email.subject,
        received_at=email.received_at,
        sender_domain=email.sender_domain,
        body_clean=email.body_clean,
        parsed_attachments=parsed_attachments,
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
    att_refs = [
        EmailAttachmentRef(
            filename=item.attachment.filename,
            parser_used=item.parser_used,
            date_filter_reason=item.date_filter_reason,
        )
        for item in parsed_attachments
        if not item.attachment.is_ignored
    ]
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
            routing_method=f"llm:{context.content_mode}",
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
            parsed_attachments=parsed_attachments,
            envelope=envelope,
        )

    return PipelineOutcome(
        email=email,
        parsed_attachments=parsed_attachments,
        context=context,
        envelope=envelope,
    )
