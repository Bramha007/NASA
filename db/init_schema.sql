-- Full 10-table database initialization for NASA v2 (Phases 1-4 compatible).
-- Loaded once on an empty Postgres volume via docker-entrypoint-initdb.d,
-- and mirrored idempotently by nasa_v2.storage.V2Database.ensure_schema().

CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE SCHEMA IF NOT EXISTS v2;

CREATE TABLE IF NOT EXISTS v2.reference_stations (
    ds100_code TEXT PRIMARY KEY,
    official_name TEXT NOT NULL,
    aliases TEXT[],
    federal_state TEXT,
    geom GEOMETRY(Point, 4326),
    name_embedding VECTOR(1024),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS v2_ref_stations_geom_idx
    ON v2.reference_stations USING GIST (geom);
CREATE INDEX IF NOT EXISTS v2_ref_stations_name_trgm_idx
    ON v2.reference_stations USING GIN (official_name gin_trgm_ops);

CREATE TABLE IF NOT EXISTS v2.emails (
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

CREATE TABLE IF NOT EXISTS v2.email_attachments (
    attachment_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    email_id CHAR(64) NOT NULL REFERENCES v2.emails (email_id) ON DELETE CASCADE,
    parent_att_id UUID REFERENCES v2.email_attachments (attachment_id) ON DELETE SET NULL,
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
CREATE INDEX IF NOT EXISTS v2_att_email_idx ON v2.email_attachments (email_id);
CREATE INDEX IF NOT EXISTS v2_att_sha_idx ON v2.email_attachments (sha256_hash);

CREATE TABLE IF NOT EXISTS v2.extraction_runs (
    run_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_name TEXT NOT NULL UNIQUE,
    model_name TEXT,
    prompt_version TEXT,
    schema_version TEXT,
    rag_enabled BOOLEAN NOT NULL DEFAULT false,
    config_json JSONB,
    started_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS v2.email_extractions (
    extraction_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id UUID NOT NULL REFERENCES v2.extraction_runs (run_id) ON DELETE CASCADE,
    email_id CHAR(64) NOT NULL REFERENCES v2.emails (email_id) ON DELETE CASCADE,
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

CREATE TABLE IF NOT EXISTS v2.canonical_events (
    event_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id UUID NOT NULL REFERENCES v2.extraction_runs (run_id) ON DELETE CASCADE,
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
CREATE INDEX IF NOT EXISTS v2_canonical_events_run_status_idx
    ON v2.canonical_events (run_id, status);
CREATE INDEX IF NOT EXISTS v2_canonical_events_geom_idx
    ON v2.canonical_events USING GIST (geom);
CREATE INDEX IF NOT EXISTS v2_canonical_events_tsv_idx
    ON v2.canonical_events USING GIN (search_tsv);

CREATE TABLE IF NOT EXISTS v2.extracted_disruptions (
    mention_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    extraction_id UUID NOT NULL REFERENCES v2.email_extractions (extraction_id) ON DELETE CASCADE,
    run_id UUID NOT NULL REFERENCES v2.extraction_runs (run_id) ON DELETE CASCADE,
    email_id CHAR(64) NOT NULL REFERENCES v2.emails (email_id) ON DELETE CASCADE,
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
    canonical_event_id UUID REFERENCES v2.canonical_events (event_id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS v2.event_state_history (
    history_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id UUID NOT NULL REFERENCES v2.canonical_events (event_id) ON DELETE CASCADE,
    mention_id UUID REFERENCES v2.extracted_disruptions (mention_id) ON DELETE SET NULL,
    match_method TEXT,
    similarity_score DOUBLE PRECISION,
    adjudication_reason TEXT,
    field_diff_json JSONB,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS v2_event_history_event_idx
    ON v2.event_state_history (event_id);

CREATE TABLE IF NOT EXISTS v2.disruption_clusters (
    cluster_id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id UUID NOT NULL REFERENCES v2.extraction_runs (run_id) ON DELETE CASCADE,
    cluster_type TEXT NOT NULL,
    label TEXT,
    centroid_geom GEOMETRY(Geometry, 4326),
    member_count INTEGER NOT NULL DEFAULT 0,
    metadata_json JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS v2_clusters_run_idx
    ON v2.disruption_clusters (run_id);

CREATE TABLE IF NOT EXISTS v2.cluster_members (
    cluster_id UUID NOT NULL REFERENCES v2.disruption_clusters (cluster_id) ON DELETE CASCADE,
    event_id UUID NOT NULL REFERENCES v2.canonical_events (event_id) ON DELETE CASCADE,
    membership_score DOUBLE PRECISION,
    PRIMARY KEY (cluster_id, event_id)
);
