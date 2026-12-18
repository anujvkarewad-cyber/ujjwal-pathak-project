"""Database access (Motor). MONGO_URL=memory:// uses the in-memory mock so the
backend and its tests run without a MongoDB server; any other value behaves
exactly as before (real MongoDB via the official async driver)."""
import logging

from motor.motor_asyncio import AsyncIOMotorClient

from config import settings

logger = logging.getLogger(__name__)

_client = None
_db = None

CONTENT_QUESTIONS = "content_questions"
CONTENT_SCENARIOS = "content_scenarios"
CONTENT_CHAPTERS = "content_chapters"
CONTENT_RELEASES = "content_releases"
CONTENT_AUDIT = "content_audit"
ANALYTICS_CONSENTS = "analytics_consents"
ANALYTICS_SUMMARIES = "analytics_summaries"
ANALYTICS_TRENDS = "analytics_trends"
ANALYTICS_FOLLOWUPS = "analytics_followups"
ANALYTICS_AUDIT_SYNC = "analytics_audit_sync"
ANALYTICS_TEST_HISTORY = "analytics_test_history"
STUDENT_MESSAGES = "student_messages"
WHATSAPP_LOG = "whatsapp_log"
STUDENT_MCQ_ATTEMPTS = "student_mcq_attempts"
STUDENT_OFFICIAL_DAILY_SETS = "student_official_daily_sets_v1"
STUDENT_ACCOUNTS = "student_accounts"
STUDENT_ACCESS_EVENTS = "student_access_events"  # mentor ON/OFF timeline (makeup credit)
STUDENT_TARGET_PROGRESS = "student_target_progress"  # personal day-based targets (start day locked)
MENTOR_TESTS = "mentor_tests"
ANALYTICS_TEST_HISTORY = "analytics_test_history"
ANSWER_SHEET_FILES = "answer_sheet_files"
LATE_TEST_UPLOAD_UNLOCKS = "late_test_upload_unlocks"
STUDENT_ADMIN_AUDIT = "student_admin_audit"
DASHBOARD_SHARED = "dashboard_shared"
DASHBOARD_STUDENTS = "dashboard_students"
STUDENT_SOLVED_SHEETS = "student_solved_sheets"
ACCESS_SNAPSHOTS = "student_access_snapshots"  # daily "who was OFF" notes
STUDENT_EXEMPTIONS = "student_exemptions"  # subject-wise submission exemptions (popup)
SOLVED_QUESTION_CHAPTERS = "solved_question_chapters"
SOLVED_CHAPTER_FILES = "solved_chapter_files"
LIVE_QUIZZES = "live_quizzes"
LIVE_QUIZ_ATTEMPTS = "live_quiz_attempts"
LIVE_QUIZ_SETTINGS = "live_quiz_settings"
KNOWLEDGE_CHUNKS = "knowledge_chunks"
MIGRATIONS = "migrations"
DEVICE_TOKENS = "device_tokens"
PUSH_JOBS = "push_jobs"


def get_db():
    global _client, _db
    if _db is None:
        if settings.mongo_url == "memory://":
            logger.warning("[db] using in-memory mock store (MONGO_URL=memory://) — dev/test only")
            try:
                from mongomock_motor import AsyncMongoMockClient

                _client = AsyncMongoMockClient()
            except ImportError:  # pragma: no cover
                raise RuntimeError(
                    "MONGO_URL=memory:// requires `mongomock-motor` (pip install mongomock-motor)"
                )
        else:
            _client = AsyncIOMotorClient(
                settings.mongo_url,
                maxPoolSize=settings.mongo_max_pool_size,
                minPoolSize=settings.mongo_min_pool_size,
                maxIdleTimeMS=60_000,
                serverSelectionTimeoutMS=10_000,
                retryWrites=True,
            )
        _db = _client[settings.db_name]
    return _db


async def close_db():
    global _client, _db
    if _client is not None:
        _client.close()
        _client = None
        _db = None


async def reset_db():
    """Test helper: wipe the database. For the in-memory mock this replaces
    the client entirely; for real MongoDB it drops the database."""
    global _client, _db
    get_db()
    if settings.mongo_url == "memory://":
        try:
            from mongomock_motor import AsyncMongoMockClient

            _client = AsyncMongoMockClient()
            _db = _client[settings.db_name]
        except ImportError:  # pragma: no cover
            raise RuntimeError("MONGO_URL=memory:// requires `mongomock-motor`")
    else:
        await _client.drop_database(settings.db_name)
        _db = _client[settings.db_name]
    try:
        from routers.student_content import invalidate_student_bank

        invalidate_student_bank()
    except Exception:
        pass
    try:
        from routers.live_quiz import invalidate_live_quiz_caches

        invalidate_live_quiz_caches()
    except Exception:
        pass


async def ensure_indexes():
    db = get_db()
    await db[CONTENT_QUESTIONS].create_index([("chapterId", 1), ("status", 1)])
    await db[CONTENT_QUESTIONS].create_index([("chapterId", 1), ("id", 1)])
    await db[CONTENT_QUESTIONS].create_index([("status", 1), ("chapterId", 1), ("id", 1)])
    await db[CONTENT_QUESTIONS].create_index([("questionType", 1), ("chapterId", 1), ("id", 1)])
    await db[CONTENT_QUESTIONS].create_index("id")
    await db[CONTENT_QUESTIONS].create_index("status")
    await db[CONTENT_SCENARIOS].create_index([("chapterId", 1), ("status", 1)])
    await db[CONTENT_SCENARIOS].create_index("scenarioId")
    await db[CONTENT_CHAPTERS].create_index("chapterId")
    await db[CONTENT_RELEASES].create_index("revision")
    await db[CONTENT_AUDIT].create_index("at")
    await db[ANALYTICS_SUMMARIES].create_index([("studentId", 1), ("chapterId", 1)])
    await db[ANALYTICS_CONSENTS].create_index("studentId")
    await db[ANALYTICS_TRENDS].create_index([("studentId", 1), ("chapterId", 1)])
    await db[STUDENT_MCQ_ATTEMPTS].create_index(
        [("studentId", 1), ("kind", 1), ("attemptId", 1)], unique=True
    )
    await db[STUDENT_MCQ_ATTEMPTS].create_index([("studentId", 1), ("completedAt", -1)])
    await db[STUDENT_ACCOUNTS].create_index("studentId", unique=True)
    await db[STUDENT_EXEMPTIONS].create_index("studentId", unique=True)
    await db[STUDENT_ADMIN_AUDIT].create_index([("studentId", 1), ("at", -1)])
    await db[DASHBOARD_STUDENTS].create_index("studentId", unique=True)
    await db[STUDENT_SOLVED_SHEETS].create_index([("studentId", 1), ("date", 1)], unique=True)
    await db[STUDENT_SOLVED_SHEETS].create_index("date")
    await db[SOLVED_QUESTION_CHAPTERS].create_index("chapterId", unique=True)
    await db[SOLVED_QUESTION_CHAPTERS].create_index([("subject", 1), ("createdAt", -1)])
    await db[LIVE_QUIZZES].create_index("quizId", unique=True)
    await db[LIVE_QUIZZES].create_index([("status", 1), ("windowStartEpoch", -1)])
    await db[LIVE_QUIZ_ATTEMPTS].create_index([("quizId", 1), ("studentId", 1)], unique=True)
    await db[LIVE_QUIZ_ATTEMPTS].create_index([("quizId", 1), ("isTestStudent", 1)])
    await db[LIVE_QUIZ_ATTEMPTS].create_index(
        [("quizId", 1), ("status", 1), ("score", -1), ("timeSeconds", 1)]
    )
    await db[MIGRATIONS].create_index("key", unique=True)
    await db[ANSWER_SHEET_FILES].create_index("fileId", unique=True)
    await db[ANSWER_SHEET_FILES].create_index([("studentId", 1), ("testId", 1)])
    await db[LATE_TEST_UPLOAD_UNLOCKS].create_index([("testId", 1), ("studentId", 1)], unique=True)
    await db[LATE_TEST_UPLOAD_UNLOCKS].create_index([("testId", 1), ("status", 1)])
    # RAG knowledge base - for smooth search (4777 chunks)
    await db[KNOWLEDGE_CHUNKS].create_index("id", unique=True)
    await db[KNOWLEDGE_CHUNKS].create_index([("subject", 1)])
    await db[KNOWLEDGE_CHUNKS].create_index([("content", "text"), ("topic", "text"), ("chapter", "text")], name="knowledge_text_search")
    await db[KNOWLEDGE_CHUNKS].create_index([("topic", 1)])
    await db[KNOWLEDGE_CHUNKS].create_index([("chapter", 1)])


async def ensure_unique_indexes():
    """Hard uniqueness so a snapshot restore can never clone the bank again.

    Question `id` is NOT unique by itself: editing an approved item inserts a
    new revision and supersedes the old one. (`id`, `revision`) is unique.
    Failures are logged, never fatal — a leftover duplicate must not take
    the API down; `repair.repair_store()` clears them first on boot.
    """
    db = get_db()
    specs = (
        (CONTENT_QUESTIONS, [("id", 1), ("revision", 1)], "id_revision_unique"),
        (CONTENT_SCENARIOS, "scenarioId", "scenarioId_unique"),
        (CONTENT_CHAPTERS, "chapterId", "chapterId_unique"),
    )
    for collection, keys, name in specs:
        try:
            await db[collection].create_index(keys, unique=True, name=name)
        except Exception as exc:  # pragma: no cover - depends on leftover prod data
            logger.warning("[db] unique index %s.%s not applied: %s", collection, name, exc)
