"""CLI runner for the isolated ``nasa_v2`` pipeline.

Data paths (``V2_INPUT_MSG_DIR``, ``V2_BLOB_STORAGE_DIR``, ``V2_RUNS_DIR``) are
imported from your external env file (e.g. ``~/.nasa_disruptions/.env``) or OS
environment variables, keeping all operational data outside the code workspace.

Examples:
    # 1. Inspect cleaned bodies & Stage-2 attachment date filtering (offline):
    python scripts/run_v2.py --limit 10 --redact-only

    # 2. Run live Qwen extraction without PostgreSQL:
    python scripts/run_v2.py --limit 10 --run-name test-v2 --no-db

    # 3. Run full v2 pipeline (writes to Postgres schema `v2.*` + V2_RUNS_DIR):
    python scripts/run_v2.py --limit 10 --run-name v2-prod-1 --skip-existing
"""

import argparse
import json
import random
import sys
import time
import traceback
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from nasa_v2.config import get_v2_settings
from nasa_v2.llm_client import build_llm_client
from nasa_v2.pipeline import process_msg_file
from nasa_v2.storage import (
    V2Database,
    append_run_metric,
    sanitize_filename,
    summarise_runs,
    write_extraction_json,
    write_redacted_dump,
)


def _collect_msg_files(src: Path, limit: int, *, pick_random: bool = False) -> list[Path]:
    if src.is_file():
        if src.suffix.lower() != ".msg":
            sys.exit(f"Input file is not a .msg file: {src}")
        return [src]
    if not src.is_dir():
        sys.exit(f"Source directory not found: {src}")
    files = sorted(src.rglob("*.msg"))
    if not files:
        sys.exit(f"No .msg files found under: {src}")
    if pick_random and limit > 0 and limit < len(files):
        return random.sample(files, limit)
    return files[:limit] if limit > 0 else files


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the isolated nasa_v2 extraction pipeline.")
    parser.add_argument(
        "--src",
        type=Path,
        default=None,
        help="Optional override for .msg file or folder (defaults to V2_INPUT_MSG_DIR from env)",
    )
    parser.add_argument("--limit", type=int, default=5, help="Max emails (0 = all, default: 5)")
    parser.add_argument(
        "--random",
        action="store_true",
        help="Pick --limit random .msg files from --src instead of alphabetical order",
    )
    parser.add_argument("--run-name", default="v2-main", help="Isolated run name & output folder")
    parser.add_argument("--no-db", action="store_true", help="Skip PostgreSQL persistence")
    parser.add_argument("--redact-only", action="store_true", help="Only redact & filter locally")
    parser.add_argument("--skip-existing", action="store_true", help="Skip already-extracted emails")
    parser.add_argument("--delay", type=float, default=0.5, help="Seconds between LLM calls")
    parser.add_argument("--print-output", action="store_true", help="Print JSON envelopes")
    args = parser.parse_args()

    settings = get_v2_settings()
    if not args.redact_only and not settings.has_llm_credentials():
        sys.exit(
            "SAIA_API_KEY or LLM_MODEL is not configured. Set them in .env / "
            "~/.nasa_disruptions/.env / OS env, or run with --redact-only."
        )

    src_path = args.src if args.src is not None else settings.resolved_input_dir()
    files = _collect_msg_files(src_path, args.limit, pick_random=args.random)
    out_dir = settings.resolved_runs_dir() / sanitize_filename(args.run_name)
    out_dir.mkdir(parents=True, exist_ok=True)
    blob_dir = settings.resolved_blob_dir()
    runs_file = out_dir / "runs.jsonl"
    debug_prompt_path = out_dir / "last_prompt.txt"

    db: V2Database | None = None
    run_id = None
    if not args.no_db and not args.redact_only:
        db = V2Database(settings.database_url, schema=settings.v2_db_schema)
        db.ensure_schema()
        run_id = db.get_or_create_run(args.run_name, settings)

    shared_client = None if args.redact_only else build_llm_client(settings)

    mode_label = "redact-only" if args.redact_only else ("no-db" if args.no_db else f"db:{settings.v2_db_schema}")
    print(f"nasa_v2 | run={args.run_name} | mode={mode_label} | model={settings.llm_model} | files={len(files)}")
    print(f"outputs -> {out_dir}\n")

    metrics: list[dict] = []
    ok_count = skip_count = fail_count = 0

    try:
        for idx, msg_path in enumerate(files, start=1):
            stem = f"{idx:03d}_{sanitize_filename(msg_path.stem, max_len=70)}"
            redacted_path = out_dir / f"{stem}.redacted.txt"
            json_path = out_dir / f"{stem}.extraction.json"
            error_path = out_dir / f"{stem}.error.txt"

            if args.skip_existing and args.no_db and json_path.exists():
                skip_count += 1
                print(f"[{idx}/{len(files)}] SKIP (file exists) | {msg_path.name}")
                continue

            try:
                outcome = process_msg_file(
                    msg_path,
                    settings=settings,
                    blob_dir=blob_dir,
                    db=db,
                    run_id=run_id,
                    llm_client=shared_client,
                    redact_only=args.redact_only,
                    skip_existing=args.skip_existing,
                    debug_prompt_path=debug_prompt_path,
                )
            except Exception as exc:  # noqa: BLE001
                fail_count += 1
                error_path.write_text(traceback.format_exc(), encoding="utf-8")
                print(
                    f"[{idx}/{len(files)}] ERROR | {type(exc).__name__}: {exc} "
                    f"| {msg_path.name} (-> {error_path.name})"
                )
                continue

            if outcome.from_cache and outcome.envelope is None:
                skip_count += 1
                print(f"[{idx}/{len(files)}] SKIP (already in v2 DB) | {msg_path.name}")
                continue

            if not outcome.from_cache or not redacted_path.exists():
                write_redacted_dump(redacted_path, outcome.email)

            if args.redact_only:
                ok_count += 1
                ignored_n = len(outcome.context.ignored_attachments)
                print(
                    f"[{idx}/{len(files)}] REDACTED | mode={outcome.context.content_mode:<10} "
                    f"| att_ignored={ignored_n} | {msg_path.name}"
                )
                continue

            assert outcome.envelope is not None
            write_extraction_json(json_path, outcome.envelope)
            error_path.unlink(missing_ok=True)

            ext = outcome.envelope.extraction
            llm = outcome.envelope.llm
            if ext.routing_method == "skipped:empty_body":
                skip_count += 1
                print(
                    f"[{idx}/{len(files)}] SKIP (empty body, 0 tok) "
                    f"| att_ignored={len(outcome.context.ignored_attachments)} | {msg_path.name}"
                )
                if args.print_output:
                    print(json.dumps(outcome.envelope.model_dump(mode="json"), indent=2, ensure_ascii=False))
                continue

            ok_count += 1
            print(
                f"[{idx}/{len(files)}] OK | {ext.routing_method:<15} "
                f"| type={llm.email_type.value:<15} | stage={llm.report_stage.value:<15} "
                f"| n={len(llm.disruptions)} | {ext.latency_ms / 1000:.2f}s | {msg_path.name}"
            )
            if args.print_output:
                print(json.dumps(outcome.envelope.model_dump(mode="json"), indent=2, ensure_ascii=False))

            if not outcome.from_cache:
                rec = {
                    "email_file": msg_path.name,
                    "email_id": outcome.email.email_id,
                    "content_mode": outcome.context.content_mode,
                    "email_type": llm.email_type.value,
                    "disruptions": len(llm.disruptions),
                    "chunks": ext.chunks_processed,
                    "seconds": round(ext.latency_ms / 1000.0, 2),
                    "tokens_input": ext.tokens_input,
                    "tokens_output": ext.tokens_output,
                    "model": settings.llm_model,
                    "prompt_version": settings.prompt_version,
                    "run_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                }
                metrics.append(rec)
                append_run_metric(runs_file, rec)
                if args.delay > 0 and idx < len(files):
                    time.sleep(args.delay)
    except KeyboardInterrupt:
        print("\nInterrupted by user.")

    print(f"\nCounts: ok={ok_count}  skipped={skip_count}  failed={fail_count}")
    if not args.redact_only:
        summarise_runs(metrics, runs_file)


if __name__ == "__main__":
    main()
