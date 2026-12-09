"""FastAPI endpoint for uploading a ``.msg`` file through the isolated ``nasa_v2`` pipeline.

Start with:
    uvicorn nasa_v2.api:app --reload

Then test in Postman or Chrome Swagger UI at ``http://127.0.0.1:8000/docs``.
"""

import tempfile
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware

from nasa_v2.config import get_v2_settings
from nasa_v2.pipeline import process_msg_file
from nasa_v2.storage import V2Database

app = FastAPI(title="NASA Disruptions Pipeline v2")

# Local Vite dev server. Production origins are not opened here.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health() -> dict[str, str]:
    """Quick liveness check."""
    return {"status": "ok", "pipeline": "nasa_v2"}


@app.post("/api/extract/msg")
def extract_msg_v2(
    file: UploadFile = File(...),  # noqa: B008
    run_name: str = Query("v2-main"),
) -> dict:
    """Ingest one ``.msg`` file through ``nasa_v2``, persist to Postgres ``v2.*``, and return JSON."""
    filename = file.filename or ""
    if not filename.lower().endswith(".msg"):
        raise HTTPException(status_code=400, detail="file must be a .msg upload")

    settings = get_v2_settings()
    if not settings.has_llm_credentials():
        raise HTTPException(status_code=500, detail="SAIA_API_KEY or LLM_MODEL is not configured")

    db = V2Database(settings.database_url, schema=settings.v2_db_schema)
    db.ensure_schema()
    run_id = db.get_or_create_run(run_name, settings)

    safe_name = Path(filename).name
    with tempfile.TemporaryDirectory() as tmp:
        temp_path = Path(tmp) / safe_name
        temp_path.write_bytes(file.file.read())
        outcome = process_msg_file(
            temp_path,
            settings=settings,
            db=db,
            run_id=run_id,
        )

    if outcome.envelope is None:
        raise HTTPException(status_code=500, detail="extraction produced no envelope")
    return outcome.envelope.model_dump(mode="json")
