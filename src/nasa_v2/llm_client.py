"""Shared Academic Cloud SAIA (Qwen) client with retries, backoff, and table chunking."""

import json
import logging
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from pydantic import ValidationError

from nasa_v2.analyzer import EmailContext
from nasa_v2.attachments import ParsedAttachment, chunk_table_markdown, slice_for_llm
from nasa_v2.config import V2Settings
from nasa_v2.prompts import SYSTEM_PROMPT, build_user_prompt
from nasa_v2.schemas import DisruptionItem, LLMEmailExtraction, coerce_llm_dict

logger = logging.getLogger(__name__)

_MAX_VALIDATION_RETRIES = 2
_TRANSIENT_BACKOFF_SECONDS = (5, 10)
_MAX_TABULAR_CHUNK_CHARS = 4000
_MIN_SPLIT_CHUNK_CHARS = 800
_STATUS_RE = re.compile(r"error code:\s*(\d{3})\b", re.IGNORECASE)


@dataclass(frozen=True)
class LlmExtractionResult:
    """Merged extraction result plus total tokens, latency, retries, and chunk count."""

    extraction: LLMEmailExtraction
    structured_output_method: str
    chunks_processed: int
    validation_retries: int
    tokens_input: int
    tokens_output: int
    latency_ms: int


def build_llm_client(settings: V2Settings) -> ChatOpenAI:
    """Create one shared Qwen client pointed at Academic Cloud SAIA.

    ``max_retries=0`` avoids nested retry multiplication with ``_invoke_with_backoff``.
    """
    return ChatOpenAI(
        base_url=settings.saia_base_url,
        api_key=settings.saia_api_key.get_secret_value() or "not-set",
        model=settings.llm_model or "unset",
        temperature=0,
        max_tokens=8192,
        timeout=settings.llm_timeout_seconds,
        max_retries=0,
    )


def extract_email_with_llm(
    *,
    settings: V2Settings,
    subject: str | None,
    received_at: datetime | str | None,
    sender_domain: str | None,
    body_clean: str | None,
    parsed_attachments: Sequence[ParsedAttachment] = (),
    context: EmailContext | None = None,
    llm_client: Any | None = None,
    debug_prompt_path: Path | None = None,
) -> LlmExtractionResult:
    """Extract structured ``3.0-de`` data, chunking large CSV/Excel tables if needed.

    - Small/normal emails (body + PDF/DOCX/TXT + small CSV/Excel) run in **1 call**.
    - Large kept CSV/Excel Markdown tables (> ``max_attachment_chars``) are split
      into header-preserving chunks, extracted per chunk, and merged into one
      ``LLMEmailExtraction``.
    """
    client = llm_client if llm_client is not None else build_llm_client(settings)
    max_chars = settings.max_attachment_chars
    tabular_chunk_chars = min(max_chars, _MAX_TABULAR_CHUNK_CHARS)

    doc_blocks: list[tuple[str, str]] = []
    tabular_chunks: list[tuple[str, str, str]] = []  # (filename, chunk_label, markdown)

    for item in parsed_attachments:
        if not item.parsed_markdown:
            continue
        if item.is_tabular:
            chunks = chunk_table_markdown(item.parsed_markdown, max_chars=tabular_chunk_chars)
            for idx, chunk in enumerate(chunks, start=1):
                label = f"{item.attachment.filename} ({idx}/{len(chunks)})" if len(chunks) > 1 else ""
                tabular_chunks.append((item.attachment.filename, label, chunk))
        else:
            doc_blocks.append(
                (item.attachment.filename, slice_for_llm(item.parsed_markdown, max_chars=max_chars))
            )

    # Single-call path when there are 0 tabular chunks (body / PDF / DOCX / TXT only).
    if not tabular_chunks:
        return _call_llm_once(
            client=client,
            settings=settings,
            user_prompt=build_user_prompt(
                subject=subject,
                received_at=received_at,
                sender_domain=sender_domain,
                body_clean=body_clean,
                context=context,
                attachments_blocks=doc_blocks,
            ),
            debug_prompt_path=debug_prompt_path,
        )

    # Tabular path (1 or more chunks): extract each chunk, auto-splitting in half if
    # the LLM ever hits its output length limit, and merge all disruptions cleanly.
    total_in = total_out = total_ms = total_retries = chunks_done = 0
    method_used = settings.llm_structured_method
    base_extraction: LLMEmailExtraction | None = None
    merged_disruptions: list[DisruptionItem] = []
    chunk_summaries: list[str] = []

    pending: list[tuple[str, str, str, bool]] = [
        (fname, label, chunk_md, idx == 0)
        for idx, (fname, label, chunk_md) in enumerate(tabular_chunks)
    ]

    while pending:
        fname, label, chunk_md, include_docs = pending.pop(0)
        blocks = (list(doc_blocks) if include_docs else []) + [(fname, chunk_md)]
        try:
            res = _call_llm_once(
                client=client,
                settings=settings,
                user_prompt=build_user_prompt(
                    subject=subject,
                    received_at=received_at,
                    sender_domain=sender_domain,
                    body_clean=body_clean,
                    context=context,
                    attachments_blocks=blocks,
                    chunk_label=label or None,
                ),
                method_override=method_used,
                chunk_label=label or fname,
                debug_prompt_path=debug_prompt_path if chunks_done == 0 else None,
            )
        except Exception as exc:
            if _is_length_error(exc) and len(chunk_md) > _MIN_SPLIT_CHUNK_CHARS:
                sub_chunks = chunk_table_markdown(chunk_md, max_chars=max(_MIN_SPLIT_CHUNK_CHARS, len(chunk_md) // 2))
                if len(sub_chunks) > 1:
                    logger.warning(
                        "Output length limit reached on %s; splitting into %d smaller chunks",
                        label or fname,
                        len(sub_chunks),
                    )
                    split_items = [
                        (
                            fname,
                            f"{label or fname} part {sub_idx}/{len(sub_chunks)}",
                            sub_md,
                            include_docs and sub_idx == 1,
                        )
                        for sub_idx, sub_md in enumerate(sub_chunks, start=1)
                    ]
                    pending = split_items + pending
                    continue
            raise

        chunks_done += 1
        total_in += res.tokens_input
        total_out += res.tokens_output
        total_ms += res.latency_ms
        total_retries += res.validation_retries
        method_used = res.structured_output_method

        if base_extraction is None:
            base_extraction = res.extraction
        if res.extraction.disruptions:
            merged_disruptions.extend(res.extraction.disruptions)
            summary = res.extraction.summary.strip()
            if summary and summary not in chunk_summaries:
                chunk_summaries.append(summary)

    assert base_extraction is not None
    combined_summary = " ".join(chunk_summaries) if chunk_summaries else base_extraction.summary
    combined = base_extraction.model_copy(
        update={"disruptions": merged_disruptions, "summary": combined_summary}
    )
    return LlmExtractionResult(
        extraction=combined,
        structured_output_method=method_used,
        chunks_processed=chunks_done,
        validation_retries=total_retries,
        tokens_input=total_in,
        tokens_output=total_out,
        latency_ms=total_ms,
    )


def _call_llm_once(
    *,
    client: Any,
    settings: V2Settings,
    user_prompt: str,
    method_override: str | None = None,
    chunk_label: str = "",
    debug_prompt_path: Path | None = None,
) -> LlmExtractionResult:
    """Invoke Qwen with transient backoff, schema fallback, and up to 2 validation retries."""
    messages: list[BaseMessage] = [
        SystemMessage(content=SYSTEM_PROMPT),
        HumanMessage(content=user_prompt),
    ]
    if debug_prompt_path is not None:
        _dump_prompt(debug_prompt_path, settings.llm_model, user_prompt)

    method = method_override or settings.llm_structured_method
    fell_back = method != "json_schema"
    validation_retries = tokens_in = tokens_out = latency_ms = 0
    ctx_tag = f" [{chunk_label}]" if chunk_label else ""

    while True:
        started = time.perf_counter()
        try:
            result = _invoke_with_backoff(
                client,
                method,
                messages,
                max_retries=settings.llm_max_retries,
                ctx_tag=ctx_tag,
            )
        except Exception as exc:
            latency_ms += int((time.perf_counter() - started) * 1000)
            if method == "json_schema" and not fell_back:
                if _is_timeout(exc) or _is_length_error(exc):
                    logger.warning(
                        "json_schema failed (%s) on SAIA%s; falling back to json_mode",
                        type(exc).__name__,
                        ctx_tag,
                    )
                    method = "json_mode"
                    fell_back = True
                    continue
                if _status_code(exc) in {400, 422}:
                    method = "function_calling"
                    fell_back = True
                    continue
            raise
        latency_ms += int((time.perf_counter() - started) * 1000)

        raw, parsed, error = _unpack_result(result)
        in_tok, out_tok = _token_counts(raw)
        tokens_in += in_tok
        tokens_out += out_tok

        if isinstance(parsed, LLMEmailExtraction) and not error:
            return LlmExtractionResult(
                extraction=parsed,
                structured_output_method=method,
                chunks_processed=1,
                validation_retries=validation_retries,
                tokens_input=tokens_in,
                tokens_output=tokens_out,
                latency_ms=latency_ms,
            )

        if validation_retries >= _MAX_VALIDATION_RETRIES:
            raise RuntimeError(f"Extraction failed validation after {validation_retries} retries: {error}")

        validation_retries += 1
        if isinstance(raw, BaseMessage):
            messages.append(raw)
        messages.append(
            HumanMessage(
                content=f"The previous response failed validation:\n{error}\nReturn corrected JSON only."
            )
        )


def _invoke_with_backoff(
    client: Any,
    method: str,
    messages: list[BaseMessage],
    *,
    max_retries: int = 2,
    ctx_tag: str = "",
) -> Any:
    """Retry transient SAIA 429 / 5xx / timeouts with backoff.

    On ``json_schema`` timeout we fail fast (0 retries) so ``_call_llm_once``
    can immediately fall back to fast ``json_mode`` instead of stalling again.
    """
    runnable = client.with_structured_output(LLMEmailExtraction, method=method, include_raw=True)
    attempts = min(max_retries, len(_TRANSIENT_BACKOFF_SECONDS)) + 1
    for attempt in range(attempts):
        try:
            return runnable.invoke(messages)
        except Exception as exc:
            if method == "json_schema" and _is_timeout(exc):
                raise
            is_transient = _status_code(exc) in {429, 500, 502, 503, 504} or _is_timeout(exc)
            if not is_transient or attempt >= attempts - 1:
                raise
            wait = _TRANSIENT_BACKOFF_SECONDS[attempt]
            logger.warning("Transient LLM error (%s)%s; retrying in %ss", type(exc).__name__, ctx_tag, wait)
            time.sleep(wait)
    raise RuntimeError("Backoff retries exhausted")


def _is_timeout(exc: BaseException) -> bool:
    name = type(exc).__name__.lower()
    return "timeout" in name or "timed out" in str(exc).lower()


def _is_length_error(exc: BaseException) -> bool:
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    return "lengthfinishreason" in name or "length limit was reached" in msg


def _unpack_result(result: object) -> tuple[Any, LLMEmailExtraction | None, Any]:
    if isinstance(result, LLMEmailExtraction):
        return None, result, None
    if not isinstance(result, dict):
        return None, None, f"Unexpected output type: {type(result).__name__}"
    raw, parsed, error = result.get("raw"), result.get("parsed"), result.get("parsing_error")
    recovered = _try_recover(parsed) or _try_recover(_extract_json_dict(raw))
    if recovered is not None:
        return raw, recovered, None
    return raw, None, error or "Response did not match 3.0-de schema"


def _try_recover(payload: object) -> LLMEmailExtraction | None:
    if isinstance(payload, LLMEmailExtraction):
        return payload
    if not isinstance(payload, dict):
        return None
    try:
        return LLMEmailExtraction.model_validate(coerce_llm_dict(payload))
    except ValidationError:
        return None


def _extract_json_dict(raw: Any) -> dict | None:
    content = getattr(raw, "content", None)
    text = content.strip() if isinstance(content, str) else ""
    if not text:
        return None
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            return None
        try:
            obj = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            return None
    return obj if isinstance(obj, dict) else None


def _token_counts(raw: Any) -> tuple[int, int]:
    if raw is None:
        return 0, 0
    usage = getattr(raw, "usage_metadata", None)
    if isinstance(usage, dict):
        return int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)
    meta = getattr(raw, "response_metadata", None)
    if isinstance(meta, dict) and isinstance(meta.get("token_usage"), dict):
        tu = meta["token_usage"]
        return int(tu.get("prompt_tokens") or 0), int(tu.get("completion_tokens") or 0)
    return 0, 0


def _status_code(exc: BaseException) -> int | None:
    for obj in (exc, getattr(exc, "response", None)):
        code = getattr(obj, "status_code", None)
        if isinstance(code, int):
            return code
    match = _STATUS_RE.search(str(exc))
    return int(match.group(1)) if match else None


def _dump_prompt(path: Path, model: str, user_prompt: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        now = datetime.now(UTC).isoformat()
        text = f"timestamp_utc: {now}\nmodel: {model}\n\n=== SYSTEM ===\n{SYSTEM_PROMPT}\n\n=== USER ===\n{user_prompt}\n"
        path.write_text(text, encoding="utf-8")
    except OSError:
        logger.warning("Could not write debug prompt to %s", path, exc_info=True)
