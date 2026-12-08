from fastapi import FastAPI, APIRouter
from dotenv import load_dotenv
from starlette.middleware.cors import CORSMiddleware
import os
import logging
from pathlib import Path
from pydantic import BaseModel, Field, ConfigDict
from typing import List
import uuid
from datetime import datetime, timezone

from db import (
    CONTENT_CHAPTERS,
    CONTENT_QUESTIONS,
    STUDENT_ACCOUNTS,
    STUDENT_MCQ_ATTEMPTS,
    close_db,
    ensure_indexes,
    ensure_unique_indexes,
    get_db,
)
from persist import uses_real_mongo
import sheet_coverage
from routers import attendance, mentor_tests, mentor_mcq_scores, student_tests
from routers import smart_targets
from routers import student_target_progress
from routers import mentor_workspace
from routers import messages, test_history, whatsapp_log, auth_router, content, student_attempts, student_auth, student_dashboard, student_content, student_sync, analytics, admin_fast, ai, daily_targets, revision_schedule, push_router, notes_inbox, target_plans, password_reset, exemptions

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env')

# MongoDB connection (config in backend/config.py; MONGO_URL=memory:// runs the
# in-memory mock for dev/test — production passes a real connection string as before)
db = get_db()

# Create the main app without a prefix
app = FastAPI(
    title="Ujjwal Pathak Mentor API",
    description="Mentor dashboard APIs + SPA hosting",
    version="1.0.0"
)

# FIX: CORS must be added BEFORE routers so preflight works for all routes
# This is critical for cloud previews where frontend and backend are on different ports
# And fixes the HTML error when browser tries cross-origin fetch
app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=os.environ.get('CORS_ORIGINS', '*').split(','),
    allow_methods=["*"],
    allow_headers=["*"],
)

# Create a router with the /api prefix
api_router = APIRouter(prefix="/api")


# Define Models
class StatusCheck(BaseModel):
    model_config = ConfigDict(extra="ignore")  # Ignore MongoDB's _id field

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    client_name: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

class StatusCheckCreate(BaseModel):
    client_name: str

# Add your routes to the router instead of directly to app
@api_router.get("/")
async def root():
    return {"message": "Hello World"}


BUILD_MARKER = (os.environ.get("UMP_DEPLOY_MARKER") or "dev").strip()


@api_router.get("/health")
async def health():
    """Public liveness + bank size. No secrets, no full documents."""
    total = await db[CONTENT_QUESTIONS].count_documents({})
    published = await db[CONTENT_QUESTIONS].count_documents({"status": "published"})
    chapters = await db[CONTENT_CHAPTERS].count_documents({})
    attempts = await db[STUDENT_MCQ_ATTEMPTS].count_documents({})
    accounts = await db[STUDENT_ACCOUNTS].count_documents({})
    return {
        "ok": True,
        "store": "mongo" if uses_real_mongo() else "memory",
        "questions": total,
        "published": published,
        "chapters": chapters,
        "studentAttempts": attempts,
        "studentAccounts": accounts,
        # Which build is actually answering. Lets the webapp (and the owner) tell
        # "nothing changed" apart from "my browser is showing a cached page".
        "build": BUILD_MARKER,
    }

@api_router.post("/status", response_model=StatusCheck)
async def create_status_check(input: StatusCheckCreate):
    status_dict = input.model_dump()
    status_obj = StatusCheck(**status_dict)

    # Convert to dict and serialize datetime to ISO string for MongoDB
    doc = status_obj.model_dump()
    doc['timestamp'] = doc['timestamp'].isoformat()

    _ = await db.status_checks.insert_one(doc)
    return status_obj

@api_router.get("/status", response_model=List[StatusCheck])
async def get_status_checks():
    # Exclude MongoDB's _id field from the query results
    status_checks = await db.status_checks.find({}, {"_id": 0}).to_list(1000)

    # Convert ISO string timestamps back to datetime objects
    for check in status_checks:
        if isinstance(check['timestamp'], str):
            check['timestamp'] = datetime.fromisoformat(check['timestamp'])

    return status_checks

# Include the router in the main app
app.include_router(api_router)

# ── NEW: AI Content + Analytics + student sync routers (additive) ──────────
app.include_router(attendance.router)
app.include_router(auth_router.router)
app.include_router(content.router)
app.include_router(student_content.router)
app.include_router(student_auth.router)
app.include_router(student_dashboard.router)
app.include_router(exemptions.router)
app.include_router(student_attempts.router)
app.include_router(student_sync.router)
app.include_router(test_history.router)
app.include_router(password_reset.router)
app.include_router(mentor_tests.router)
app.include_router(mentor_mcq_scores.router)
app.include_router(student_tests.router)
app.include_router(messages.router)
app.include_router(mentor_workspace.router)
app.include_router(whatsapp_log.router)
app.include_router(analytics.router)
app.include_router(admin_fast.router)
app.include_router(ai.router)
app.include_router(daily_targets.router)
app.include_router(revision_schedule.router)
app.include_router(push_router.router)
from routers import note_compression
app.include_router(note_compression.router)
app.include_router(notes_inbox.router)
app.include_router(target_plans.router)
app.include_router(student_target_progress.router)
app.include_router(smart_targets.router)
from routers import live_quiz
app.include_router(live_quiz.router)

# Chunked upload staging — lets any single PDF exceed the ~20 MB
# single-request transport ceiling (see routers/chunked_uploads.py).
from routers import chunked_uploads
app.include_router(chunked_uploads.router)


# Workbook-only surface; receipt routes and their private test-account gate stay unchanged.
from routers import workbook_practice
app.include_router(workbook_practice.router)

@app.middleware("http")
async def private_workbook_responses(request, call_next):
    path = request.url.path
    if not (path in ('/api/practice/workbooks', '/api/practice/grade', '/api/practice/handwriting/read', '/api/practice/mentor/workbooks') or path.startswith('/api/practice/workbooks/') or path.startswith('/api/practice/mentor/workbooks/')):
        return await call_next(request)
    import asyncio
    from fastapi.responses import JSONResponse
    try:
        await asyncio.wait_for(workbook_practice._REQUESTS.acquire(), 0.05)
    except asyncio.TimeoutError:
        return JSONResponse({'detail': 'Workbook practice is busy. Your draft is safe; retry shortly.'}, status_code=429, headers={'Cache-Control': 'no-store', 'Retry-After': '5'})
    try:
        response = await call_next(request)
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        return response
    finally:
        workbook_practice._REQUESTS.release()

# ── SPA static serving (production deployment + live preview) ───────────────
# Serves the built React dashboard from the same origin as /api. Registered
# AFTER every router, so /api, /docs and /openapi.json always win. When the
# frontend build directory is absent, the catch-all simply 404s.
FRONTEND_BUILD_DIR = ROOT_DIR.parent / 'frontend' / 'build'

from fastapi.responses import FileResponse, JSONResponse

# Path prefixes that belong to the API surface, never to the SPA. A request
# under one of these that reached the catch-all matched NO real route, so it
# must return a JSON 404 — serving index.html here is what produced
# `Unexpected token '<', "<!doctype "... is not valid JSON` in the browser:
# fetch() saw HTTP 200 + text/html and res.json() choked on the markup.
# FIX: Expanded and hardened to prevent ANY /api/* from ever returning HTML
API_PREFIXES = ('api', 'docs', 'redoc', 'openapi.json', 'openapi.yml')


def _is_api_path(full_path: str) -> bool:
    clean = full_path.lstrip('/').lower()
    if not clean:
        return False
    head = clean.split('/', 1)[0]
    if head in API_PREFIXES:
        return True
    # Any path starting with api/ is API
    if clean.startswith('api/'):
        return True
    return False


@app.get('/{full_path:path}', include_in_schema=False)
async def spa_fallback(full_path: str):
    # Unknown API route → JSON 404 (never the SPA shell).
    # This is THE fix for "Expected JSON but received HTML"
    if _is_api_path(full_path):
        return JSONResponse(
            {'detail': f'Not Found: /{full_path.lstrip("/")}', 'code': 'API_ROUTE_NOT_FOUND'},
            status_code=404,
        )

    if FRONTEND_BUILD_DIR.is_dir():
        try:
            candidate = (FRONTEND_BUILD_DIR / full_path).resolve()
            build_root = FRONTEND_BUILD_DIR.resolve()
            # Security: prevent path traversal
            if full_path and candidate.is_relative_to(build_root) and candidate.is_file():
                response = FileResponse(candidate)
                if candidate.name == 'index.html':
                    response.headers['Cache-Control'] = 'no-cache'
                elif candidate.is_relative_to(build_root / 'static'):
                    response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
                return response
            index = FRONTEND_BUILD_DIR / 'index.html'
            if index.is_file():
                return FileResponse(index, media_type='text/html', headers={'Cache-Control': 'no-cache'})
        except Exception:
            pass
    # No frontend build — return JSON, not HTML, to avoid confusing the client
    return JSONResponse(
        {'message': 'API running. Frontend not built. Run npm run build in frontend/ or run frontend dev server on port 3000.'},
        status_code=200
    )

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

def _bootstrap_requested() -> bool:
    """True when the process should seed/import content at startup.

    Makes `uvicorn server:app --host 0.0.0.0 --port $PORT` (Render/Railway/Fly
    start command) behave like `python -m dev_server`: restore the persisted
    store and import the generated chapters when the usual env flags are set.
    Tests and plain production deployments (no flags) are unaffected.
    """
    if os.environ.get('BOOTSTRAP_DONE') == '1':  # dev_server already ran it in-process
        return False
    flags = ('IMPORT_GENERATED', 'SEED_DEMO', 'SEED_ALL')
    return any(os.environ.get(f, '').strip().lower() in ('1', 'true', 'yes', 'on') for f in flags)


@app.on_event("startup")
async def startup_db_client():
    await ensure_indexes()
    if uses_real_mongo():
        logger.info("[startup] using durable MongoDB (MONGO_URL is set)")
    elif os.environ.get("DB_NAME") not in {"test_db", "pytest"}:
        logger.warning(
            "[startup] MONGO_URL is memory:// — MCQs and daily attempts "
            "will be LOST when Render restarts. Set a MongoDB Atlas URI."
        )
    if _bootstrap_requested():
        from dev_server import bootstrap

        await bootstrap()
        os.environ['BOOTSTRAP_DONE'] = '1'
    # Production only: tests use DB_NAME=test_db and seed their own fixtures.
    if os.environ.get("DB_NAME") not in {"test_db", "pytest"}:
        from pool_purge import run_pool_purge_on_boot
        from repair import publish_if_empty, repair_store

        purge_summary = await run_pool_purge_on_boot()
        if purge_summary and purge_summary.get("applied"):
            logger.info("[startup] live-quiz pool purge applied: %s", purge_summary)

        await repair_store()
        await ensure_unique_indexes()
        await publish_if_empty()

        # One-shot emergency reset of the four locked-out student logins.
        # Idempotent: the `migrations` marker makes every later boot a no-op.
        from account_reset import run_account_reset_on_boot

        summary = await run_account_reset_on_boot()
        if summary and summary.get("applied"):
            logger.info("[startup] account reset applied: %s", summary.get("accounts"))

        # Repair tracker start dates: accounts imported without a join date
        # previously all inherited the batch start. Idempotent; fixes only rows
        # where joinedOn is empty/missing.
        from routers.student_dashboard import backfill_missing_joined_on

        try:
            backfilled = await backfill_missing_joined_on()
            if backfilled.get("fixed"):
                logger.info("[startup] joinedOn backfilled: %s", backfilled)
        except Exception as exc:
            logger.warning("[startup] joinedOn backfill skipped: %s", exc)

        if uses_real_mongo():
            from routers.access_history_report import sync_access_history_to_tracker_sheet

            try:
                synced_ah = await sync_access_history_to_tracker_sheet(db)
                if synced_ah:
                    logger.info("[startup] AccessHistoryLog snapshot synced to Tracker Sheet")
            except Exception as exc:
                logger.warning("[startup] AccessHistoryLog snapshot skipped: %s", exc)

    # Dev/demo seed for the analytics channel (memory store + explicit flag).
    if not uses_real_mongo() and os.environ.get("SEED_ANALYTICS_DEMO", "").strip().lower() in ("1", "true", "yes", "on"):
        from seed_analytics_demo import seed_analytics_demo

        seeded = await seed_analytics_demo()
        logger.info("[startup] seeded demo analytics data: %s", seeded)

    # Push scheduler (streak / rank-drop / weekly-report). Production only:
    # tests seed their own fixtures and must not fire background jobs.
    if os.environ.get("DB_NAME") not in {"test_db", "pytest"}:
        import push_scheduler

        push_scheduler.start()

    # Warm the Students-sheet password coverage once, in the background, so the
    # mentor's Students screen never waits on the ledger. The sweep itself
    # runs in a worker thread (bcrypt releases the GIL), so the service keeps
    # answering requests while it runs.
    if os.environ.get("DB_NAME") not in {"test_db", "pytest"}:
        import asyncio as _asyncio

        async def _warm_sheet_coverage() -> None:
            try:
                from routers import student_auth as sa

                await sheet_coverage.refresh(sa._coverage_payload)
                logger.info("[startup] sheet coverage warmed")
            except Exception as exc:  # noqa: BLE001 - a warm-up failure must not block boot
                logger.warning("[startup] sheet coverage warm-up skipped: %s", type(exc).__name__)

        _asyncio.get_running_loop().create_task(_warm_sheet_coverage())

@app.on_event("shutdown")
async def shutdown_db_client():
    try:
        import push_scheduler

        await push_scheduler.stop()
    except Exception:
        pass
    try:
        from persist import dump_store_sync

        await dump_store_sync()
    except Exception:
        logging.getLogger(__name__).exception("failed to persist content store")
    await close_db()
