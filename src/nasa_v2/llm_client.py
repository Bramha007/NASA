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

    doc_blocks: list[tuple[str, str]] = []
    tabular_chunks: list[tuple[str, str, str]] = []  # (filename, chunk_label, markdown)

    for item in parsed_attachments:
        if not item.parsed_markdown:
            continue
        if item.is_tabular:
            chunks = chunk_table_markdown(item.parsed_markdown, max_chars=max_chars)
            for idx, chunk in enumerate(chunks, start=1):
                label = f"{item.attachment.filename} ({idx}/{len(chunks)})" if len(chunks) > 1 else ""
                tabular_chunks.append((item.attachment.filename, label, chunk))
        else:
            doc_blocks.append(
                (item.attachment.filename, slice_for_llm(item.parsed_markdown, max_chars=max_chars))
            )

    # Single-call path when there are 0 or 1 total tabular chunks.
    if len(tabular_chunks) <= 1:
        blocks = list(doc_blocks)
        if tabular_chunks:
            blocks.append((tabular_chunks[0][0], tabular_chunks[0][2]))
        return _call_llm_once(
            client=client,
            settings=settings,
            user_prompt=build_user_prompt(
                subject=subject,
                received_at=received_at,
                sender_domain=sender_domain,
                body_clean=body_clean,
                context=context,
                attachments_blocks=blocks,
            ),
            debug_prompt_path=debug_prompt_path,
        )

    # Multi-chunk path for large CSV/Excel tables: extract each chunk and merge disruptions.
    total_in = total_out = total_ms = total_retries = 0
    method_used = settings.llm_structured_method
    base_extraction: LLMEmailExtraction | None = None
    merged_disruptions: list[DisruptionItem] = []

    for idx, (fname, label, chunk_md) in enumerate(tabular_chunks):
        blocks = (list(doc_blocks) if idx == 0 else []) + [(fname, chunk_md)]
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
                chunk_label=label,
            ),
            debug_prompt_path=debug_prompt_path if idx == 0 else None,
        )
        total_in += res.tokens_input
        total_out += res.tokens_output
        total_ms += res.latency_ms
        total_retries += res.validation_retries
        method_used = res.structured_output_method

        if base_extraction is None:
            base_extraction = res.extraction
        merged_disruptions.extend(res.extraction.disruptions)

    assert base_extraction is not None
    combined = base_extraction.model_copy(update={"disruptions": merged_disruptions})
    return LlmExtractionResult(
        extraction=combined,
        structured_output_method=method_used,
        chunks_processed=len(tabular_chunks),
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
    debug_prompt_path: Path | None = None,
) -> LlmExtractionResult:
    """Invoke Qwen with transient backoff, schema fallback, and up to 2 validation retries."""
    messages: list[BaseMessage] = [
        SystemMessage(content=SYSTEM_PROMPT),
        HumanMessage(content=user_prompt),
    ]
    if debug_prompt_path is not None:
        _dump_prompt(debug_prompt_path, settings.llm_model, user_prompt)

    method = settings.llm_structured_method
    fell_back = False
    validation_retries = tokens_in = tokens_out = latency_ms = 0

    while True:
        started = time.perf_counter()
        try:
            result = _invoke_with_backoff(client, method, messages, max_retries=settings.llm_max_retries)
        except Exception as exc:
            latency_ms += int((time.perf_counter() - started) * 1000)
            if method == "json_schema" and not fell_back:
                if _is_timeout(exc):
                    logger.warning("json_schema timed out on SAIA; falling back to json_mode")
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
            logger.warning("Transient LLM error (%s); retrying in %ss", type(exc).__name__, wait)
            time.sleep(wait)
    raise RuntimeError("Backoff retries exhausted")


def _is_timeout(exc: BaseException) -> bool:
    name = type(exc).__name__.lower()
    return "timeout" in name or "timed out" in str(exc).lower()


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
