# NASA — Railway Disruption Email Extraction Pipeline (v2)

Automated ingestion, PII redaction, date-aware attachment filtering, and structured German `3.0-de` LLM extraction pipeline for unstructured Microsoft Outlook (`.msg`) railway disruption emails.

## Highlights

- **Direct `.msg` ingestion & SHA-256 archiving (`msg_ingest.py`):** Extracts Outlook headers, timezone-aware Berlin timestamps, threading headers, and attachments into a deduplicated content-addressed blob store while filtering inline image/logo junk.
- **Operator-aware cleaning & PII redaction (`cleaner.py`):** Strips German & English signatures, legal disclaimers, and reply chains (preserving case IDs such as Länderbahn `Vorgangsnummer:`), and redacts Outlook SafeLinks, URLs, emails (`[EMAIL]`), phone numbers (`[PHONE]`), and inline `[cid:...]` tags without corrupting German dates or train numbers.
- **2-Stage Multi-Date Attachment Filter (`date_filter.py` & `attachments.py`):**
  1. **Stage 1 (LLM filename pre-check):** Skips attachments whose filenames clearly span multiple dates/ranges before reading disk, while letting single dates (past, present, or future) and month-only filenames proceed.
  2. **Stage 2 (Content date scan for CSV / Excel / TXT):** Uses `pandas` (`openpyxl`/`xlrd`) and `datetime.strptime` to skip files containing multiple distinct dates and keep single-date files. PDF (`pymupdf4llm`) and DOCX (`docx_xml`) documents are converted to Markdown cleanly, and large spreadsheets are row-chunked with repeated headers.
- **Zero-bucketing LLM extraction (`analyzer.py`, `prompts.py`, `llm_client.py`, `schemas.py`):** Every email is analyzed for deterministic hints (`operator`, `network`, `report_stage`, `content_mode`) and extracted into a strict Pydantic v2 German `3.0-de` schema via an OpenAI-compatible endpoint (Academic Cloud SAIA / Qwen, or local Ollama/vLLM) with automatic `json_schema` → `json_mode` timeout fallback, transient backoff, and chunk merging.
- **Isolated PostgreSQL persistence & FastAPI (`storage.py`, `api.py`):** Persists emails, attachments, runs, JSON envelopes, and unpacked disruption rows into schema `v2.*` with full run isolation (`run_id`) and idempotent `--skip-existing` resumption, plus a live upload API and browser-based pgAdmin 4.

---

## Project Structure

```text
NASA/
├── docker-compose.yml       # PostgreSQL 16 (PostGIS + pgvector + pg_trgm) + pgAdmin 4
├── pyproject.toml           # Minimal package dependencies & pytest/ruff config
├── .env.example             # Configuration template (secrets loaded via env / external .env)
├── db/
│   ├── Dockerfile
│   ├── init_schema.sql
│   └── pgadmin_servers.json
├── src/nasa_v2/
│   ├── config.py            # SecretStr + multi-source env loader (.env / ~/.nasa_disruptions/.env / OS env)
│   ├── cleaner.py           # Footer/reply stripping + PII/link redaction
│   ├── msg_ingest.py        # Direct .msg unpacking, SHA-256 blobs, inline-junk triage
│   ├── date_filter.py       # 2-stage multi-date attachment filter
│   ├── attachments.py       # PDF, DOCX, TXT, CSV, Excel parsers + Markdown row chunker
│   ├── analyzer.py          # Non-skipping deterministic context hints
│   ├── schemas.py           # Strict German 3.0-de Pydantic models & normalization
│   ├── prompts.py           # Unified 3.0-de extraction prompt
│   ├── llm_client.py        # SAIA/Qwen client with backoff, retries & chunk merging
│   ├── storage.py           # Postgres v2.* repository + disk dumps & run telemetry
│   ├── pipeline.py          # End-to-end single-email orchestrator
│   └── api.py               # FastAPI live .msg extraction server
├── scripts/
│   ├── run_v2.py            # Batch CLI (--src, --limit, --random, --run-name, --skip-existing)
│   └── email_locations_by_state.py  # Where the emails' disruptions happened (writes data/analysis/)
├── map/                     # Phase 3 map (static HTML, see map/README.md)
│   ├── build_layers.py      # DB InfraGO GeoPackage → map/data/*.geojson (gitignored)
│   ├── base_map.html        # Base map: DB rail network in Saxony-Anhalt (MapLibre GL)
│   ├── prototype.html       # Disruption map prototype (DUMMY DATA)
│   └── prototype/make_dummy_events.py  # Builds prototype/dummy_events.json
└── tests/
    ├── test_date_filter.py
    ├── test_attachments.py
    └── test_pipeline_v2.py
```

---

## Quickstart

### 1. Install dependencies
```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```
*(Or use `pip install -e ".[dev]"` via `pyproject.toml`.)*

### 2. Configure credentials
Copy `.env.example` to `.env` (or place it outside the repo at `~/.nasa_disruptions/.env`) and set `SAIA_API_KEY` and `LLM_MODEL` (default `qwen3-30b-a3b-instruct-2507`).

### 3. Start PostgreSQL & pgAdmin 4
```powershell
docker compose up -d
```
- **pgAdmin 4:** open `http://localhost:5050` → expand **Servers → NASA Disruptions (Local)** (password: `nasa`) → **Databases → `nasa_disruptions` → Schemas → `v2` → Tables**.

### 4. Run the CLI pipeline
```powershell
# Inspect redaction & attachment date filtering offline (no DB or LLM)
python scripts\run_v2.py --src <path_to_msg_folder> --limit 10 --redact-only

# Run 50 randomly sampled emails and persist to Postgres (v2.*)
python scripts\run_v2.py --src <path_to_msg_folder> --limit 50 --random --run-name v2-main --skip-existing

# Resume full corpus run (automatically skips emails already stored in v2-main)
python scripts\run_v2.py --src <path_to_msg_folder> --limit 0 --run-name v2-main --skip-existing
```

### 5. Run the FastAPI server (Swagger UI / Postman)
```powershell
uvicorn nasa_v2.api:app --reload
```
- Health check: `GET http://127.0.0.1:8000/api/health`
- Live `.msg` upload: `POST http://127.0.0.1:8000/api/extract/msg?run_name=v2-main`
- Interactive Swagger UI: `http://127.0.0.1:8000/docs`

### 6. Run tests & linter
```powershell
pytest
ruff check src tests scripts map
```

### 7. Rail network map (Phase 3)
Needs the DB InfraGO GeoPackage in `../Infrasturcture/` (next to the repo). Details in [`map/README.md`](map/README.md).
```powershell
pip install -e ".[map]"                              # geopandas, pyogrio, shapely, pyproj
python map/build_layers.py --data-status 2026-04-20  # base map layers
python map/prototype/make_dummy_events.py            # dummy events for the prototype
python -m http.server 8080                           # then http://localhost:8080/map/base_map.html or /map/prototype.html
```
The disruption prototype uses **invented dummy data**; real events will come from the pipeline later.
