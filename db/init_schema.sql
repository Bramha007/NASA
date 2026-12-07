-- Minimal database initialization for NASA v2.
-- Loaded once on an empty Postgres volume via docker-entrypoint-initdb.d.
-- All v2.* tables are created idempotently by nasa_v2.storage.V2Database.ensure_schema().

CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE SCHEMA IF NOT EXISTS v2;
