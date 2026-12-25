"""
Database layer for AutoClone AI.

Supports:
  1. Supabase / Cloud PostgreSQL via DATABASE_URL in .env (recommended)
  2. Local SQLite (database.db) automatic fallback when DATABASE_URL is not set

All connections are properly closed after each operation, transactions commit
on success and roll back on error, and Supabase PgBouncer/Transaction Pooler
compatibility (prepare_threshold=None + SSL) is enabled automatically.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterable, Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
except Exception:
    pass

try:
    import psycopg
    from psycopg.rows import dict_row
    PSYCOPG_AVAILABLE = True
except Exception:
    psycopg = None
    dict_row = None
    PSYCOPG_AVAILABLE = False


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_SQLITE_PATH = "/tmp/database.db" if os.environ.get("VERCEL") else os.path.join(BASE_DIR, "database.db")

DEFAULT_KEYWORDS = [
    ("action item", "Action item noted. I'll add that to your tracker.", "action"),
    ("action", "Got it, capturing this as a potential action item.", "action"),
    ("deadline", "Deadline noted. I've flagged it in the meeting summary.", "schedule"),
    ("due date", "Due date recorded for follow-up.", "schedule"),
    ("schedule", "Scheduling detail noted for the team.", "schedule"),
    ("todo", "To-do added to the tracking list.", "action"),
    ("task", "Task captured in the action items.", "action"),
    ("follow up", "Follow-up noted for after the meeting.", "action"),
    ("assign", "Ownership assignment noted.", "action"),
    ("decision", "Decision recorded in the meeting summary.", "decision"),
    ("approved", "Approval noted in the meeting log.", "decision"),
    ("agree", "Agreement noted by the assistant.", "decision"),
    ("budget", "Budget discussion flagged as a key topic.", "finance"),
    ("cost", "Cost-related point highlighted for review.", "finance"),
    ("risk", "Risk flagged for the summary and action tracker.", "risk"),
    ("blocker", "Blocker detected and highlighted as urgent.", "risk"),
    ("urgent", "Marked as urgent in the meeting notes.", "priority"),
    ("important", "Marked as important for the summary.", "priority"),
    ("remind", "Reminder noted.", "general"),
    ("question", "Question captured for follow-up.", "general"),
    ("summary", "I'll include this clearly in the meeting summary.", "general"),
    ("note", "I'll take a note of that.", "general"),
    ("hello", "Hello! AutoClone AI is listening to your meeting.", "greeting"),
    ("hi bot", "Hi there! I'm tracking the transcript, keywords, and action items.", "greeting"),
    ("help", "I'm listening live, tracking keywords and action items, and will generate a full summary when you end the meeting.", "general"),
]


def _normalize_pg_url(url: str) -> str:
    url = url.strip().strip('"').strip("'")
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    elif url.startswith("postgresql+psycopg://"):
        url = "postgresql://" + url[len("postgresql+psycopg://"):]
    elif url.startswith("postgresql+psycopg2://"):
        url = "postgresql://" + url[len("postgresql+psycopg2://"):]

    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))

    # Cloud PostgreSQL (Supabase, Neon, Render, Railway) requires SSL
    is_local = host in ("localhost", "127.0.0.1", "::1", "")
    if not is_local and "sslmode" not in query:
        query["sslmode"] = "require"

    if "connect_timeout" not in query:
        query["connect_timeout"] = "10"

    return urlunparse(parsed._replace(query=urlencode(query)))


def _sanitize_db_url(url: str) -> str:
    """Return a safe-to-log representation of the DB URL without password."""
    try:
        parsed = urlparse(url)
        user = parsed.username or "user"
        host = parsed.hostname or "unknown"
        port = f":{parsed.port}" if parsed.port else ""
        path = parsed.path or "/postgres"
        return f"{parsed.scheme}://{user}:***@{host}{port}{path}"
    except Exception:
        return "postgresql://***"


def get_env_ci(*names: str, default: str = "") -> str:
    """Case-insensitive environment variable lookup across candidate names."""
    for name in names:
        val = os.environ.get(name)
        if val and val.strip():
            return val.strip().strip('"').strip("'")
    lower_map = {k.lower(): v for k, v in os.environ.items() if v and v.strip()}
    for name in names:
        val = lower_map.get(name.lower())
        if val:
            return val.strip().strip('"').strip("'")
    return default


RAW_DATABASE_URL = get_env_ci("DATABASE_URL", "SUPABASE_DB_URL")
SQLITE_PATH = get_env_ci("SQLITE_DB_PATH", default=DEFAULT_SQLITE_PATH) or DEFAULT_SQLITE_PATH
IS_VERCEL = bool(os.environ.get("VERCEL"))

USE_POSTGRES = False
DB_URL = ""
DB_ENGINE = "sqlite"
DB_STATUS_NOTE = "Using local SQLite (database.db). Set DATABASE_URL in .env to connect Supabase PostgreSQL."

DB_INIT_ERROR: Optional[str] = None

if RAW_DATABASE_URL and RAW_DATABASE_URL.startswith(("postgres://", "postgresql://", "postgresql+psycopg://", "postgresql+psycopg2://")):
    if not PSYCOPG_AVAILABLE:
        DB_STATUS_NOTE = (
            "DATABASE_URL is set, but 'psycopg[binary]' is not installed. "
            "Run: pip install \"psycopg[binary]\""
        )
        DB_INIT_ERROR = DB_STATUS_NOTE
    else:
        USE_POSTGRES = True
        DB_URL = _normalize_pg_url(RAW_DATABASE_URL)
        DB_ENGINE = "postgresql"
        parsed_host = urlparse(DB_URL).hostname or "cloud"
        if "supabase" in parsed_host.lower():
            DB_STATUS_NOTE = f"Connected to Supabase PostgreSQL ({_sanitize_db_url(DB_URL)})."
        else:
            DB_STATUS_NOTE = f"Connected to PostgreSQL ({_sanitize_db_url(DB_URL)})."
elif IS_VERCEL:
    DB_ENGINE = "postgresql"
    DB_STATUS_NOTE = "DATABASE_URL is missing or invalid on Vercel. Set DATABASE_URL to your Supabase PostgreSQL URI."
    DB_INIT_ERROR = DB_STATUS_NOTE


def utc_now_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _translate_placeholders(sql: str) -> str:
    """Convert SQLite '?' placeholders to psycopg '%s' placeholders outside quotes."""
    if not USE_POSTGRES:
        return sql
    out = []
    in_single = False
    i = 0
    length = len(sql)
    while i < length:
        ch = sql[i]
        if ch == "'":
            out.append(ch)
            if in_single and i + 1 < length and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_single = not in_single
        elif ch == "?" and not in_single:
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _row_to_dict(row: Any) -> Optional[dict]:
    if row is None:
        return None
    if isinstance(row, dict):
        result = dict(row)
    else:
        result = dict(row)
    # Normalize datetime objects to ISO strings for JSON serialization
    for k, v in list(result.items()):
        if isinstance(v, datetime):
            result[k] = v.strftime("%Y-%m-%d %H:%M:%S")
    return result


@contextmanager
def get_conn():
    """Yield a managed DB connection that commits/rolls back and always closes."""
    if USE_POSTGRES:
        conn = psycopg.connect(
            DB_URL,
            row_factory=dict_row,
            autocommit=False,
            prepare_threshold=None,  # Safe for Supabase Transaction Pooler (PgBouncer)
        )
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    else:
        conn = sqlite3.connect(SQLITE_PATH, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 30000")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def fetch_all(sql: str, params: Iterable[Any] = ()) -> list[dict]:
    q = _translate_placeholders(sql)
    with get_conn() as conn:
        cur = conn.execute(q, tuple(params))
        rows = cur.fetchall()
    return [_row_to_dict(r) for r in rows]


def fetch_one(sql: str, params: Iterable[Any] = ()) -> Optional[dict]:
    q = _translate_placeholders(sql)
    with get_conn() as conn:
        cur = conn.execute(q, tuple(params))
        row = cur.fetchone()
    return _row_to_dict(row)


def execute(sql: str, params: Iterable[Any] = ()) -> int:
    q = _translate_placeholders(sql)
    with get_conn() as conn:
        cur = conn.execute(q, tuple(params))
        return cur.rowcount if cur.rowcount is not None else 0


def insert_returning_id(sql: str, params: Iterable[Any] = ()) -> int:
    q = _translate_placeholders(sql)
    with get_conn() as conn:
        if USE_POSTGRES:
            if "returning" not in q.lower():
                q = q.rstrip().rstrip(";") + " RETURNING id"
            cur = conn.execute(q, tuple(params))
            row = cur.fetchone()
            return int(row["id"])
        else:
            cur = conn.execute(q, tuple(params))
            return int(cur.lastrowid)


def is_integrity_error(exc: Exception) -> bool:
    if isinstance(exc, sqlite3.IntegrityError):
        return True
    if PSYCOPG_AVAILABLE and isinstance(exc, psycopg.errors.UniqueViolation):
        return True
    return "unique" in str(exc).lower() or "duplicate key" in str(exc).lower()


def _init_postgres_schema():
    ddl = """
    CREATE TABLE IF NOT EXISTS public.users (
        id         BIGSERIAL PRIMARY KEY,
        fullname   TEXT NOT NULL,
        email      TEXT UNIQUE NOT NULL,
        username   TEXT UNIQUE NOT NULL,
        password   TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS public.meetings (
        id               BIGSERIAL PRIMARY KEY,
        user_id          BIGINT NOT NULL DEFAULT 0,
        title            TEXT NOT NULL,
        source           TEXT NOT NULL CHECK (source IN ('live', 'upload')),
        meeting_link     TEXT NOT NULL DEFAULT '',
        duration         TEXT NOT NULL DEFAULT '',
        duration_seconds INTEGER NOT NULL DEFAULT 0,
        audio_filename   TEXT NOT NULL DEFAULT '',
        transcript       TEXT NOT NULL DEFAULT '',
        summary          TEXT NOT NULL DEFAULT '',
        word_count       INTEGER NOT NULL DEFAULT 0,
        speaker_count    INTEGER NOT NULL DEFAULT 0,
        keywords_json    TEXT NOT NULL DEFAULT '{}',
        status           TEXT NOT NULL DEFAULT 'completed' CHECK (status IN ('active', 'completed')),
        created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS public.action_items (
        id         BIGSERIAL PRIMARY KEY,
        meeting_id BIGINT NOT NULL REFERENCES public.meetings(id) ON DELETE CASCADE,
        task       TEXT NOT NULL,
        owner      TEXT NOT NULL DEFAULT 'Team',
        due_date   TEXT,
        status     TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'done')),
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS public.keyword_rules (
        id         BIGSERIAL PRIMARY KEY,
        keyword    TEXT UNIQUE NOT NULL,
        response   TEXT NOT NULL,
        category   TEXT NOT NULL DEFAULT 'general',
        is_active  INTEGER NOT NULL DEFAULT 1,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS public.keyword_hits (
        id         BIGSERIAL PRIMARY KEY,
        meeting_id BIGINT NOT NULL REFERENCES public.meetings(id) ON DELETE CASCADE,
        keyword    TEXT NOT NULL,
        count      INTEGER NOT NULL DEFAULT 1,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );

    CREATE TABLE IF NOT EXISTS public.meeting_logs (
        id         BIGSERIAL PRIMARY KEY,
        meeting_id BIGINT REFERENCES public.meetings(id) ON DELETE CASCADE,
        user_id    BIGINT NOT NULL DEFAULT 0,
        event_type TEXT NOT NULL,
        level      TEXT NOT NULL DEFAULT 'info' CHECK (level IN ('info', 'success', 'warning', 'error')),
        message    TEXT NOT NULL,
        meta_json  TEXT NOT NULL DEFAULT '{}',
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );

    CREATE INDEX IF NOT EXISTS idx_meetings_user_id ON public.meetings(user_id);
    CREATE INDEX IF NOT EXISTS idx_meetings_source ON public.meetings(source);
    CREATE INDEX IF NOT EXISTS idx_meetings_created_at ON public.meetings(created_at DESC);
    CREATE INDEX IF NOT EXISTS idx_action_items_meeting_id ON public.action_items(meeting_id);
    CREATE INDEX IF NOT EXISTS idx_keyword_hits_meeting_id ON public.keyword_hits(meeting_id);
    CREATE INDEX IF NOT EXISTS idx_meeting_logs_created_at ON public.meeting_logs(created_at DESC);
    CREATE INDEX IF NOT EXISTS idx_meeting_logs_meeting_id ON public.meeting_logs(meeting_id);

    ALTER TABLE public.users ENABLE ROW LEVEL SECURITY;
    ALTER TABLE public.meetings ENABLE ROW LEVEL SECURITY;
    ALTER TABLE public.action_items ENABLE ROW LEVEL SECURITY;
    ALTER TABLE public.keyword_rules ENABLE ROW LEVEL SECURITY;
    ALTER TABLE public.keyword_hits ENABLE ROW LEVEL SECURITY;
    ALTER TABLE public.meeting_logs ENABLE ROW LEVEL SECURITY;
    """
    with get_conn() as conn:
        for statement in [s.strip() for s in ddl.split(";") if s.strip()]:
            conn.execute(statement)


def _ensure_sqlite_column(conn: sqlite3.Connection, table: str, col: str, definition: str):
    cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
    if col not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {definition}")


def _init_sqlite_schema():
    with get_conn() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                fullname   TEXT NOT NULL,
                email      TEXT UNIQUE NOT NULL,
                username   TEXT UNIQUE NOT NULL,
                password   TEXT NOT NULL,
                created_at TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS meetings (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id          INTEGER NOT NULL DEFAULT 0,
                title            TEXT NOT NULL,
                source           TEXT NOT NULL,
                meeting_link     TEXT DEFAULT '',
                duration         TEXT DEFAULT '',
                duration_seconds INTEGER DEFAULT 0,
                audio_filename   TEXT DEFAULT '',
                transcript       TEXT DEFAULT '',
                summary          TEXT DEFAULT '',
                word_count       INTEGER DEFAULT 0,
                speaker_count    INTEGER DEFAULT 0,
                keywords_json    TEXT DEFAULT '{}',
                status           TEXT DEFAULT 'completed',
                created_at       TEXT DEFAULT (datetime('now')),
                updated_at       TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS action_items (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                meeting_id INTEGER NOT NULL,
                task       TEXT NOT NULL,
                owner      TEXT DEFAULT 'Team',
                due_date   TEXT,
                status     TEXT DEFAULT 'pending',
                created_at TEXT DEFAULT (datetime('now')),
                FOREIGN KEY (meeting_id) REFERENCES meetings(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS keyword_rules (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                keyword    TEXT UNIQUE NOT NULL,
                response   TEXT NOT NULL,
                category   TEXT DEFAULT 'general',
                is_active  INTEGER DEFAULT 1,
                created_at TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS keyword_hits (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                meeting_id INTEGER NOT NULL,
                keyword    TEXT NOT NULL,
                count      INTEGER DEFAULT 1,
                created_at TEXT DEFAULT (datetime('now')),
                FOREIGN KEY (meeting_id) REFERENCES meetings(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS meeting_logs (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                meeting_id INTEGER,
                user_id    INTEGER NOT NULL DEFAULT 0,
                event_type TEXT NOT NULL,
                level      TEXT DEFAULT 'info',
                message    TEXT NOT NULL,
                meta_json  TEXT DEFAULT '{}',
                created_at TEXT DEFAULT (datetime('now')),
                FOREIGN KEY (meeting_id) REFERENCES meetings(id) ON DELETE CASCADE
            );
        """)

        # Migrate legacy columns from older database.db seamlessly
        user_cols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
        if "created_at" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN created_at TEXT")
            if "created" in user_cols:
                conn.execute("UPDATE users SET created_at = created WHERE created_at IS NULL")
            else:
                conn.execute("UPDATE users SET created_at = datetime('now') WHERE created_at IS NULL")

        meeting_cols = [r[1] for r in conn.execute("PRAGMA table_info(meetings)").fetchall()]
        _ensure_sqlite_column(conn, "meetings", "meeting_link", "TEXT DEFAULT ''")
        _ensure_sqlite_column(conn, "meetings", "duration_seconds", "INTEGER DEFAULT 0")
        _ensure_sqlite_column(conn, "meetings", "audio_filename", "TEXT DEFAULT ''")
        _ensure_sqlite_column(conn, "meetings", "word_count", "INTEGER DEFAULT 0")
        _ensure_sqlite_column(conn, "meetings", "speaker_count", "INTEGER DEFAULT 0")
        _ensure_sqlite_column(conn, "meetings", "keywords_json", "TEXT DEFAULT '{}'")
        _ensure_sqlite_column(conn, "meetings", "status", "TEXT DEFAULT 'completed'")
        _ensure_sqlite_column(conn, "meetings", "created_at", "TEXT")
        _ensure_sqlite_column(conn, "meetings", "updated_at", "TEXT")
        if "created" in meeting_cols:
            conn.execute("UPDATE meetings SET created_at = COALESCE(created_at, created, datetime('now'))")
        else:
            conn.execute("UPDATE meetings SET created_at = COALESCE(created_at, datetime('now'))")
        conn.execute("UPDATE meetings SET updated_at = COALESCE(updated_at, created_at, datetime('now'))")
        # Backfill word_count for legacy rows
        rows = conn.execute("SELECT id, transcript FROM meetings WHERE word_count = 0 AND transcript IS NOT NULL AND transcript != ''").fetchall()
        for r in rows:
            wc = len(str(r["transcript"]).split())
            conn.execute("UPDATE meetings SET word_count = ? WHERE id = ?", (wc, r["id"]))

        action_cols = [r[1] for r in conn.execute("PRAGMA table_info(action_items)").fetchall()]
        if "created_at" not in action_cols:
            conn.execute("ALTER TABLE action_items ADD COLUMN created_at TEXT")
            if "created" in action_cols:
                conn.execute("UPDATE action_items SET created_at = created WHERE created_at IS NULL")
            else:
                conn.execute("UPDATE action_items SET created_at = datetime('now') WHERE created_at IS NULL")

        conn.executescript("""
            CREATE INDEX IF NOT EXISTS idx_meetings_user_id ON meetings(user_id);
            CREATE INDEX IF NOT EXISTS idx_meetings_source ON meetings(source);
            CREATE INDEX IF NOT EXISTS idx_meetings_created_at ON meetings(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_action_items_meeting_id ON action_items(meeting_id);
            CREATE INDEX IF NOT EXISTS idx_keyword_hits_meeting_id ON keyword_hits(meeting_id);
            CREATE INDEX IF NOT EXISTS idx_meeting_logs_created_at ON meeting_logs(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_meeting_logs_meeting_id ON meeting_logs(meeting_id);
        """)


def _seed_default_keywords():
    row = fetch_one("SELECT COUNT(*) AS cnt FROM keyword_rules")
    if row and int(row["cnt"]) > 0:
        return
    with get_conn() as conn:
        for kw, resp, cat in DEFAULT_KEYWORDS:
            sql = (
                "INSERT INTO keyword_rules (keyword, response, category, is_active) "
                "VALUES (%s, %s, %s, 1) ON CONFLICT (keyword) DO NOTHING"
                if USE_POSTGRES
                else "INSERT OR IGNORE INTO keyword_rules (keyword, response, category, is_active) "
                     "VALUES (?, ?, ?, 1)"
            )
            conn.execute(sql, (kw, resp, cat))


def init_db():
    """Initialize schema and seed default keyword rules."""
    global DB_INIT_ERROR
    if USE_POSTGRES:
        try:
            print(f"[DB] Connecting to PostgreSQL: {_sanitize_db_url(DB_URL)}")
            _init_postgres_schema()
            _seed_default_keywords()
            DB_INIT_ERROR = None
            print(f"[DB] {DB_STATUS_NOTE}")
            return
        except Exception as e:
            err_msg = str(e)
            DB_INIT_ERROR = err_msg
            print(f"[DB ERROR] PostgreSQL connection/init failed ({_sanitize_db_url(DB_URL)}): {err_msg}")
            return

    _init_sqlite_schema()
    _seed_default_keywords()
    print(f"[DB] {DB_STATUS_NOTE}")


def log_event(
    event_type: str,
    message: str,
    *,
    level: str = "info",
    meeting_id: Optional[int] = None,
    user_id: int = 0,
    meta: Optional[dict] = None,
):
    """Write an event entry into meeting_logs without ever breaking the caller."""
    try:
        meta_json = json.dumps(meta or {}, ensure_ascii=False)
        execute(
            "INSERT INTO meeting_logs (meeting_id, user_id, event_type, level, message, meta_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (meeting_id, int(user_id or 0), event_type, level, str(message)[:1000], meta_json, utc_now_str()),
        )
    except Exception as e:
        print(f"[LOG ERROR] {e}")


def check_health() -> dict:
    """Return live database connectivity status."""
    try:
        row = fetch_one("SELECT COUNT(*) AS cnt FROM meetings")
        return {
            "ok": True,
            "engine": DB_ENGINE,
            "connected_to_postgres": USE_POSTGRES,
            "meetings_count": int(row["cnt"]) if row else 0,
            "note": DB_STATUS_NOTE,
        }
    except Exception as e:
        return {
            "ok": False,
            "engine": DB_ENGINE,
            "connected_to_postgres": False,
            "error": str(e),
            "note": DB_STATUS_NOTE,
        }
