"""
One-shot migration tool: copies existing data from local SQLite (database.db)
into your connected Supabase / PostgreSQL database configured in .env.

Usage:
    1. Set DATABASE_URL in .env to your Supabase PostgreSQL connection string.
    2. Run: python migrate_sqlite_to_postgres.py
"""

import os
import sqlite3
from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

import db  # noqa: E402


def main():
    if not db.USE_POSTGRES:
        print("❌ DATABASE_URL is not configured or PostgreSQL is unreachable.")
        print("   Please set DATABASE_URL in .env to your Supabase connection string first.")
        return

    sqlite_path = os.path.join(BASE_DIR, "database.db")
    if not os.path.exists(sqlite_path):
        print(f"ℹ️ No local SQLite file found at {sqlite_path}. Nothing to migrate.")
        return

    print(f"📦 Connecting to SQLite: {sqlite_path}")
    print(f"🚀 Target PostgreSQL: {db.DB_STATUS_NOTE}")
    db.init_db()

    sconn = sqlite3.connect(sqlite_path)
    sconn.row_factory = sqlite3.Row

    # 1. Users
    tables = {r[0] for r in sconn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    user_id_map = {0: 0}
    if "users" in tables:
        users = sconn.execute("SELECT * FROM users").fetchall()
        migrated_users = 0
        for u in users:
            u = dict(u)
            existing = db.fetch_one("SELECT id FROM users WHERE email = ? OR username = ?", (u["email"], u["username"]))
            if existing:
                user_id_map[u["id"]] = existing["id"]
                continue
            created = u.get("created_at") or u.get("created") or db.utc_now_str()
            new_id = db.insert_returning_id(
                "INSERT INTO users (fullname, email, username, password, created_at) VALUES (?, ?, ?, ?, ?)",
                (u["fullname"], u["email"], u["username"], u["password"], created),
            )
            user_id_map[u["id"]] = new_id
            migrated_users += 1
        print(f"✅ Users migrated: {migrated_users} (total mapped: {len(user_id_map) - 1})")

    # 2. Meetings
    meeting_id_map = {}
    if "meetings" in tables:
        meetings = sconn.execute("SELECT * FROM meetings").fetchall()
        migrated_meetings = 0
        for m in meetings:
            m = dict(m)
            created = m.get("created_at") or m.get("created") or db.utc_now_str()
            existing = db.fetch_one(
                "SELECT id FROM meetings WHERE title = ? AND source = ? AND created_at = ?",
                (m["title"], m["source"], created),
            )
            if existing:
                meeting_id_map[m["id"]] = existing["id"]
                continue
            uid = user_id_map.get(m.get("user_id", 0), 0)
            transcript = m.get("transcript") or ""
            word_count = m.get("word_count") or len(transcript.split())
            new_id = db.insert_returning_id(
                """
                INSERT INTO meetings
                    (user_id, title, source, meeting_link, duration, duration_seconds,
                     audio_filename, transcript, summary, word_count, speaker_count,
                     keywords_json, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uid,
                    m["title"],
                    m["source"],
                    m.get("meeting_link") or "",
                    m.get("duration") or "",
                    m.get("duration_seconds") or 0,
                    m.get("audio_filename") or "",
                    transcript,
                    m.get("summary") or "",
                    word_count,
                    m.get("speaker_count") or 0,
                    m.get("keywords_json") or "{}",
                    m.get("status") or "completed",
                    created,
                    m.get("updated_at") or created,
                ),
            )
            meeting_id_map[m["id"]] = new_id
            migrated_meetings += 1
        print(f"✅ Meetings migrated: {migrated_meetings}")

    # 3. Action items
    if "action_items" in tables:
        actions = sconn.execute("SELECT * FROM action_items").fetchall()
        migrated_actions = 0
        for a in actions:
            a = dict(a)
            new_mid = meeting_id_map.get(a["meeting_id"])
            if not new_mid:
                continue
            existing = db.fetch_one(
                "SELECT id FROM action_items WHERE meeting_id = ? AND task = ?",
                (new_mid, a["task"]),
            )
            if existing:
                continue
            created = a.get("created_at") or a.get("created") or db.utc_now_str()
            db.execute(
                "INSERT INTO action_items (meeting_id, task, owner, due_date, status, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (new_mid, a["task"], a.get("owner") or "Team", a.get("due_date"), a.get("status") or "pending", created),
            )
            migrated_actions += 1
        print(f"✅ Action items migrated: {migrated_actions}")

    sconn.close()
    print("🎉 Migration complete!")


if __name__ == "__main__":
    main()
