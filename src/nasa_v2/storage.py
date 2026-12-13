"""Isolated storage for ``nasa_v2``: PostgreSQL ``v2`` schema + disk outputs & metrics.

PostgreSQL tables live inside their own schema (default ``v2.*``) so v1's
``public.*`` tables are never touched. The schema and tables are auto-created
idempotently on first use — no Docker volume wipe or restart required.
"""

import json
import re
import statistics
from collections.abc import Sequence
from datetime import date, time
from pathlib import Path
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from nasa_v2.attachments import ParsedAttachment
from nasa_v2.config import V2Settings
from nasa_v2.msg_ingest import IngestedEmail
from nasa_v2.schemas import FullExtractionEnvelope


def _libpq_url(database_url: str) -> str:
    if database_url.startswith("postgresql+psycopg://"):
        return "postgresql://" + database_url.removeprefix("postgresql+psycopg://")
    return database_url


class V2Database:
    """Thin, readable psycopg3 repository scoped strictly to schema ``v2``."""

    def __init__(self, database_url: str, schema: str = "v2") -> None:
        if not database_url.strip():
            raise RuntimeError("DATABASE_URL is not configured.")
        self.database_url = _libpq_url(database_url)
        self.schema = schema

    def ensure_schema(self) -> None:
        """Create schema ``v2`` and all 10 Phase 1-4 tables if they do not exist yet."""
        s = self.schema
        ddl = f"""
        CREATE EXTENSION IF NOT EXISTS postgis;
        CREATE EXTENSION IF NOT EXISTS vector;
        CREATE EXTENSION IF NOT EXISTS pg_trgm;

        CREATE SCHEMA IF NOT EXISTS {s};

        CREATE TABLE IF NOT EXISTS {s}.reference_stations (
            ds100_code TEXT PRIMARY KEY,
            official_name TEXT NOT NULL,
            aliases TEXT[],
            federal_state TEXT,
            geom GEOMETRY(Point, 4326),
            name_embedding VECTOR(1024),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX IF NOT EXISTS {s}_ref_stations_geom_idx
            ON {s}.reference_stations USING GIST (geom);
        CREATE INDEX IF NOT EXISTS {s}_ref_stations_name_trgm_idx
            ON {s}.reference_stations USING GIN (official_name gin_trgm_ops);

        CREATE TABLE IF NOT EXISTS {s}.emails (
            email_id CHAR(64) PRIMARY KEY,
            rfc_message_id TEXT,
            in_reply_to TEXT,
            references_hdr TEXT[],
            original_filename TEXT,
            raw_blob_path TEXT,
            sender_domain TEXT,
            received_at TIMESTAMPTZ,
            subject TEXT,
            body_raw TEXT,
            body_clean TEXT,
            ingestion_status TEXT NOT NULL DEFAULT 'ingested',
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );

        CREATE TABLE IF NOT EXISTS {s}.email_attachments (
            attachment_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            email_id CHAR(64) NOT NULL REFERENCES {s}.emails (email_id) ON DELETE CASCADE,
            parent_att_id UUID REFERENCES {s}.email_attachments (attachment_id) ON DELETE SET NULL,
            filename TEXT,
            extension TEXT,
            mime_type TEXT,
            content_id TEXT,
            size_bytes BIGINT,
            sha256_hash CHAR(64),
            blob_path TEXT,
            is_ignored BOOLEAN NOT NULL DEFAULT false,
            ignore_reason TEXT,
            parser_used TEXT,
            parsed_markdown TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        ALTER TABLE {s}.email_attachments
            ADD COLUMN IF NOT EXISTS parent_att_id UUID
            REFERENCES {s}.email_attachments (attachment_id) ON DELETE SET NULL;
        CREATE INDEX IF NOT EXISTS {s}_att_email_idx ON {s}.email_attachments (email_id);
        CREATE INDEX IF NOT EXISTS {s}_att_sha_idx ON {s}.email_attachments (sha256_hash);

        CREATE TABLE IF NOT EXISTS {s}.extraction_runs (
            run_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            run_name TEXT NOT NULL UNIQUE,
            model_name TEXT,
            prompt_version TEXT,
            schema_version TEXT,
            rag_enabled BOOLEAN NOT NULL DEFAULT false,
            config_json JSONB,
            started_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        ALTER TABLE {s}.extraction_runs
            ADD COLUMN IF NOT EXISTS rag_enabled BOOLEAN NOT NULL DEFAULT false;
        ALTER TABLE {s}.extraction_runs
            ADD COLUMN IF NOT EXISTS config_json JSONB;

        CREATE TABLE IF NOT EXISTS {s}.email_extractions (
            extraction_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            run_id UUID NOT NULL REFERENCES {s}.extraction_runs (run_id) ON DELETE CASCADE,
            email_id CHAR(64) NOT NULL REFERENCES {s}.emails (email_id) ON DELETE CASCADE,
            routing_method TEXT,
            email_type TEXT,
            operator TEXT,
            network TEXT,
            case_id TEXT,
            report_stage TEXT,
            summary_de TEXT,
            missing_fields TEXT[],
            raw_output_json JSONB,
            validation_retries INTEGER NOT NULL DEFAULT 0,
            tokens_input INTEGER,
            tokens_output INTEGER,
            latency_ms INTEGER,
            extracted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            UNIQUE (run_id, email_id)
        );

        CREATE TABLE IF NOT EXISTS {s}.canonical_events (
            event_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            run_id UUID NOT NULL REFERENCES {s}.extraction_runs (run_id) ON DELETE CASCADE,
            status TEXT NOT NULL DEFAULT 'AKTIV'
                CHECK (status IN ('AKTIV', 'BEENDET', 'ABGELAUFEN')),
            operator TEXT,
            network TEXT,
            case_id TEXT,
            planned BOOLEAN,
            start_date DATE,
            start_time TIME,
            end_date DATE,
            end_time TIME,
            end_kind TEXT,
            lines TEXT[],
            station_codes TEXT[],
            cause_category TEXT,
            effect_primary TEXT,
            summary_de TEXT,
            geom GEOMETRY(Geometry, 4326),
            event_embedding VECTOR(1024),
            search_tsv TSVECTOR GENERATED ALWAYS AS (
                to_tsvector(
                    'german',
                    coalesce(summary_de, '') || ' ' || coalesce(operator, '') || ' ' || coalesce(case_id, '')
                )
            ) STORED,
            mention_count INTEGER NOT NULL DEFAULT 0,
            first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX IF NOT EXISTS {s}_canonical_events_run_status_idx
            ON {s}.canonical_events (run_id, status);
        CREATE INDEX IF NOT EXISTS {s}_canonical_events_geom_idx
            ON {s}.canonical_events USING GIST (geom);
        CREATE INDEX IF NOT EXISTS {s}_canonical_events_tsv_idx
            ON {s}.canonical_events USING GIN (search_tsv);

        CREATE TABLE IF NOT EXISTS {s}.extracted_disruptions (
            mention_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            extraction_id UUID NOT NULL REFERENCES {s}.email_extractions (extraction_id) ON DELETE CASCADE,
            run_id UUID NOT NULL REFERENCES {s}.extraction_runs (run_id) ON DELETE CASCADE,
            email_id CHAR(64) NOT NULL REFERENCES {s}.emails (email_id) ON DELETE CASCADE,
            source_includes_body BOOLEAN,
            source_attachment_ids UUID[],
            planned BOOLEAN,
            start_date DATE,
            start_time TIME,
            end_date DATE,
            end_time TIME,
            end_kind TEXT,
            time_text_raw TEXT,
            location_code TEXT,
            location_name TEXT,
            track_ref TEXT,
            affected_sections_json JSONB,
            lines TEXT[],
            train_numbers TEXT[],
            vehicles TEXT[],
            cause_category TEXT,
            cause_short TEXT,
            cause_raw TEXT,
            effect_primary TEXT,
            impact_summary TEXT,
            replacement_json JSONB,
            notes TEXT[],
            derived_station_codes TEXT[],
            derived_geom GEOMETRY(Geometry, 4326),
            mention_embedding VECTOR(1024),
            canonical_event_id UUID REFERENCES {s}.canonical_events (event_id) ON DELETE SET NULL
        );
        ALTER TABLE {s}.extracted_disruptions
            ADD COLUMN IF NOT EXISTS derived_station_codes TEXT[];
        ALTER TABLE {s}.extracted_disruptions
            ADD COLUMN IF NOT EXISTS derived_geom GEOMETRY(Geometry, 4326);
        ALTER TABLE {s}.extracted_disruptions
            ADD COLUMN IF NOT EXISTS mention_embedding VECTOR(1024);
        ALTER TABLE {s}.extracted_disruptions
            ADD COLUMN IF NOT EXISTS canonical_event_id UUID
            REFERENCES {s}.canonical_events (event_id) ON DELETE SET NULL;

        CREATE TABLE IF NOT EXISTS {s}.event_state_history (
            history_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            event_id UUID NOT NULL REFERENCES {s}.canonical_events (event_id) ON DELETE CASCADE,
            mention_id UUID REFERENCES {s}.extracted_disruptions (mention_id) ON DELETE SET NULL,
            match_method TEXT,
            similarity_score DOUBLE PRECISION,
            adjudication_reason TEXT,
            field_diff_json JSONB,
            recorded_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX IF NOT EXISTS {s}_event_history_event_idx
            ON {s}.event_state_history (event_id);

        CREATE TABLE IF NOT EXISTS {s}.disruption_clusters (
            cluster_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            run_id UUID NOT NULL REFERENCES {s}.extraction_runs (run_id) ON DELETE CASCADE,
            cluster_type TEXT NOT NULL,
            label TEXT,
            centroid_geom GEOMETRY(Geometry, 4326),
            member_count INTEGER NOT NULL DEFAULT 0,
            metadata_json JSONB,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX IF NOT EXISTS {s}_clusters_run_idx
            ON {s}.disruption_clusters (run_id);

        CREATE TABLE IF NOT EXISTS {s}.cluster_members (
            cluster_id UUID NOT NULL REFERENCES {s}.disruption_clusters (cluster_id) ON DELETE CASCADE,
            event_id UUID NOT NULL REFERENCES {s}.canonical_events (event_id) ON DELETE CASCADE,
            membership_score DOUBLE PRECISION,
            PRIMARY KEY (cluster_id, event_id)
        );
        """
        with psycopg.connect(self.database_url, connect_timeout=5) as conn:
            conn.execute(ddl)
            conn.commit()

    def get_or_create_run(self, run_name: str, settings: V2Settings) -> UUID:
        s = self.schema
        with psycopg.connect(self.database_url, connect_timeout=5) as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                INSERT INTO {s}.extraction_runs (run_name, model_name, prompt_version, schema_version)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (run_name) DO NOTHING
                """,
                (run_name, settings.llm_model or None, settings.prompt_version, settings.schema_version),
            )
            row = cur.execute(
                f"SELECT run_id FROM {s}.extraction_runs WHERE run_name = %s",
                (run_name,),
            ).fetchone()
            conn.commit()
            assert row is not None
            return row[0]

    def get_existing_envelope(self, run_id: UUID, email_id: str) -> FullExtractionEnvelope | None:
        s = self.schema
        with psycopg.connect(self.database_url, connect_timeout=5) as conn, conn.cursor() as cur:
            row = cur.execute(
                f"SELECT raw_output_json FROM {s}.email_extractions WHERE run_id = %s AND email_id = %s",
                (run_id, email_id),
            ).fetchone()
            if not row or not row[0]:
                return None
            envelope = FullExtractionEnvelope.model_validate(row[0])
            kept_ids = cur.execute(
                f"""
                SELECT filename, attachment_id
                FROM {s}.email_attachments
                WHERE email_id = %s AND is_ignored = false AND filename IS NOT NULL
                ORDER BY created_at, attachment_id
                """,
                (email_id,),
            ).fetchall()
            if _apply_attachment_ids(envelope, kept_ids):
                cur.execute(
                    f"""
                    UPDATE {s}.email_extractions
                    SET raw_output_json = %s
                    WHERE run_id = %s AND email_id = %s
                    """,
                    (Jsonb(envelope.model_dump(mode="json")), run_id, email_id),
                )
                conn.commit()
            return envelope

    def lookup_cached_markdown(self, sha256_hash: str) -> str | None:
        s = self.schema
        with psycopg.connect(self.database_url, connect_timeout=5) as conn, conn.cursor() as cur:
            row = cur.execute(
                f"""
                SELECT parsed_markdown FROM {s}.email_attachments
                WHERE sha256_hash = %s AND parsed_markdown IS NOT NULL
                LIMIT 1
                """,
                (sha256_hash,),
            ).fetchone()
            return row[0] if row else None

    def save_email_and_extraction(
        self,
        *,
        run_id: UUID,
        email: IngestedEmail,
        parsed_attachments: Sequence[ParsedAttachment],
        envelope: FullExtractionEnvelope,
    ) -> None:
        """Persist email, attachments, extraction, and unpacked disruptions in one transaction."""
        s = self.schema
        with psycopg.connect(self.database_url, connect_timeout=5) as conn, conn.cursor() as cur:
            # 1. Insert email once
            cur.execute(
                f"""
                INSERT INTO {s}.emails (
                    email_id, rfc_message_id, in_reply_to, references_hdr,
                    original_filename, raw_blob_path, sender_domain,
                    received_at, subject, body_raw, body_clean
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (email_id) DO NOTHING
                """,
                (
                    email.email_id,
                    email.rfc_message_id,
                    email.in_reply_to,
                    email.references_hdr,
                    email.original_filename,
                    email.raw_blob_path,
                    email.sender_domain,
                    email.received_at,
                    email.subject,
                    email.body_raw,
                    email.body_clean,
                ),
            )

            # 2. Insert attachments if not yet stored for this email
            existing_atts = cur.execute(
                f"""
                SELECT filename, attachment_id, is_ignored
                FROM {s}.email_attachments
                WHERE email_id = %s
                ORDER BY created_at, attachment_id
                """,
                (email.email_id,),
            ).fetchall()
            att_id_by_name: dict[str, list[UUID]] = {}
            kept_ids: list[tuple[str, UUID]] = []
            if existing_atts:
                for fname, att_id, is_ignored in existing_atts:
                    if fname:
                        att_id_by_name.setdefault(fname, []).append(att_id)
                        if not is_ignored:
                            kept_ids.append((fname, att_id))
            else:
                for item in parsed_attachments:
                    att = item.attachment
                    ignore_reason = att.ignore_reason or item.date_filter_reason
                    row = cur.execute(
                        f"""
                        INSERT INTO {s}.email_attachments (
                            email_id, filename, extension, mime_type, content_id,
                            size_bytes, sha256_hash, blob_path, is_ignored,
                            ignore_reason, parser_used, parsed_markdown
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        RETURNING attachment_id
                        """,
                        (
                            email.email_id,
                            att.filename,
                            att.extension,
                            att.mime_type,
                            att.content_id,
                            att.size_bytes,
                            att.sha256_hash,
                            att.blob_path,
                            att.is_ignored,
                            ignore_reason,
                            item.parser_used,
                            item.parsed_markdown,
                        ),
                    ).fetchone()
                    if row and not att.is_ignored:
                        att_id_by_name.setdefault(att.filename, []).append(row[0])
                        kept_ids.append((att.filename, row[0]))

            _apply_attachment_ids(envelope, kept_ids)

            # 3. Insert extraction row (idempotent on (run_id, email_id))
            ext_row = cur.execute(
                f"""
                INSERT INTO {s}.email_extractions (
                    run_id, email_id, routing_method, email_type, operator, network,
                    case_id, report_stage, summary_de, missing_fields, raw_output_json,
                    validation_retries, tokens_input, tokens_output, latency_ms
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (run_id, email_id) DO NOTHING
                RETURNING extraction_id
                """,
                (
                    run_id,
                    email.email_id,
                    envelope.extraction.routing_method,
                    envelope.llm.email_type.value,
                    envelope.llm.operator,
                    envelope.llm.network,
                    envelope.llm.case_id,
                    envelope.llm.report_stage.value,
                    envelope.llm.summary,
                    list(envelope.missing_fields),
                    Jsonb(envelope.model_dump(mode="json")),
                    envelope.extraction.validation_retries,
                    envelope.extraction.tokens_input,
                    envelope.extraction.tokens_output,
                    envelope.extraction.latency_ms,
                ),
            ).fetchone()

            # 4. Insert unpacked disruptions
            if ext_row is not None:
                extraction_id = ext_row[0]
                for item in envelope.llm.disruptions:
                    inc_body, att_ids = _resolve_sources(item.sources, att_id_by_name)
                    cur.execute(
                        f"""
                        INSERT INTO {s}.extracted_disruptions (
                            extraction_id, run_id, email_id, source_includes_body,
                            source_attachment_ids, planned, start_date, start_time,
                            end_date, end_time, end_kind, time_text_raw, location_code,
                            location_name, track_ref, affected_sections_json, lines,
                            train_numbers, vehicles, cause_category, cause_short,
                            cause_raw, effect_primary, impact_summary, replacement_json, notes
                        ) VALUES (
                            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                        )
                        """,
                        (
                            extraction_id,
                            run_id,
                            email.email_id,
                            inc_body,
                            att_ids,
                            item.planned,
                            date.fromisoformat(item.start_date) if item.start_date else None,
                            time.fromisoformat(item.start_time) if item.start_time else None,
                            date.fromisoformat(item.end_date) if item.end_date else None,
                            time.fromisoformat(item.end_time) if item.end_time else None,
                            item.end_kind.value,
                            item.time_text_raw,
                            item.location_code,
                            item.location_name,
                            item.track_ref,
                            Jsonb([sec.model_dump(mode="json") for sec in item.affected_sections]),
                            list(item.lines),
                            list(item.train_numbers),
                            list(item.vehicles),
                            item.cause_category.value,
                            item.cause_short,
                            item.cause_raw,
                            item.effect_primary.value,
                            item.impact_summary,
                            Jsonb(item.replacement.model_dump(mode="json"))
                            if item.replacement is not None
                            else None,
                            list(item.notes),
                        ),
                    )
            conn.commit()


# --- Disk inspection files & run metrics (ported from your save_json.py) -----


def sanitize_filename(name: str, max_len: int = 80) -> str:
    """Create a Windows-safe filename stem."""
    cleaned = re.sub(r"[^\w\-. ]", "_", name).strip()
    cleaned = re.sub(r"\s+", "_", cleaned)
    return cleaned[:max_len] or "unnamed"


def write_redacted_dump(
    out_path: Path,
    email: IngestedEmail,
    parsed_attachments: Sequence[ParsedAttachment],
) -> None:
    """Write cleaned/redacted body + attachment triage & parsed text for inspection."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f"source_file: {email.original_filename}",
        f"email_id: {email.email_id}",
        f"subject: {email.subject or ''}",
        f"sender_domain: {email.sender_domain or ''}",
        f"received_at: {email.received_at.isoformat()} (berlin_date={email.received_date})",
        f"attachments ({len(parsed_attachments)}):",
    ]
    for item in parsed_attachments:
        att = item.attachment
        note = item.date_filter_reason or att.ignore_reason or ""
        suffix = f" | {note}" if note else ""
        lines.append(f"  - {att.filename} ({att.size_bytes} B) -> {item.parser_used}{suffix}")

    lines.extend(["", "=== REDACTED BODY (body_clean) ===", email.body_clean])
    for item in parsed_attachments:
        if item.parsed_markdown:
            lines.extend(
                [
                    "",
                    f"=== PARSED ATTACHMENT: {item.attachment.filename} ({item.parser_used}) ===",
                    item.parsed_markdown,
                ]
            )
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_extraction_json(out_path: Path, envelope: FullExtractionEnvelope) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(envelope.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def append_run_metric(runs_file: Path, record: dict) -> None:
    runs_file.parent.mkdir(parents=True, exist_ok=True)
    with runs_file.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def summarise_runs(runs: list[dict], runs_file: Path) -> None:
    """Print latency, token, and throughput statistics (from your save_json.py)."""
    if not runs:
        print("\nNo new LLM runs recorded.")
        return
    seconds = [r["seconds"] for r in runs if r.get("seconds", 0) > 0]
    tok_in = [r["tokens_input"] for r in runs]
    tok_out = [r["tokens_output"] for r in runs]

    print(f"\n=== Run Summary (n={len(runs)}) ===")
    if seconds:
        stdev = f"  stdev {statistics.stdev(seconds):.2f}s" if len(seconds) > 1 else ""
        print(
            f"time    min {min(seconds):6.2f}s  max {max(seconds):6.2f}s  "
            f"avg {statistics.mean(seconds):6.2f}s  median {statistics.median(seconds):6.2f}s{stdev}"
        )
    print(f"tok in  min {min(tok_in):6}   max {max(tok_in):6}   avg {statistics.mean(tok_in):6.0f}   total {sum(tok_in)}")
    print(f"tok out min {min(tok_out):6}   max {max(tok_out):6}   avg {statistics.mean(tok_out):6.0f}   total {sum(tok_out)}")
    rates = [o / s for o, s in zip(tok_out, seconds, strict=False) if s > 0]
    if rates:
        print(f"throughput avg {statistics.mean(rates):.1f} out-tok/s")
    print(f"metrics appended to: {runs_file}")


def _apply_attachment_ids(
    envelope: FullExtractionEnvelope,
    kept_ids: Sequence[tuple[str, UUID]],
) -> bool:
    """Copy database attachment UUIDs onto ``envelope.email.attachments``.

    Ids are matched by filename, in list order when several files share a name.
    Returns True when at least one ``attachment_id`` was filled or replaced.
    """
    queues: dict[str, list[UUID]] = {}
    for filename, att_id in kept_ids:
        queues.setdefault(filename, []).append(att_id)

    stamped = []
    changed = False
    for ref in envelope.email.attachments:
        queue = queues.get(ref.filename)
        att_id = queue.pop(0) if queue else None
        if att_id is not None and ref.attachment_id != att_id:
            changed = True
            stamped.append(ref.model_copy(update={"attachment_id": att_id}))
        else:
            stamped.append(ref)
    if changed:
        envelope.email.attachments = stamped
    return changed


def _resolve_sources(
    sources: Sequence[str],
    att_id_by_name: dict[str, list[UUID]],
) -> tuple[bool, list[UUID] | None]:
    includes_body = False
    ids: list[UUID] = []
    seen: set[UUID] = set()
    for src in sources:
        token = src.strip()
        if token == "body":
            includes_body = True
        elif token.startswith("attachment:"):
            fname = token.removeprefix("attachment:").strip()
            for att_id in att_id_by_name.get(fname, []):
                if att_id not in seen:
                    seen.add(att_id)
                    ids.append(att_id)
    return includes_body, ids or None
