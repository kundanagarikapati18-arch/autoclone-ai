"""
AutoClone AI — Flask Backend Application

Features:
  - Connected to Supabase / Cloud PostgreSQL via DATABASE_URL in .env
    (with automatic local SQLite fallback when DATABASE_URL is not configured)
  - Real-time speech recognition & live auto-saving drafts
  - Automatic Whisper transcription for uploaded audio/video files
  - Intelligent NLP meeting summaries (plus optional Gemini / OpenAI support)
  - Database-backed keyword detection & intelligent AI responses
  - Action-item extraction and status tracking
  - Full meeting history CRUD (search, rename, delete, export, audio playback)
  - Server-side gTTS Text-to-Speech endpoint + browser speech synthesis
  - Comprehensive meeting logs & analytics dashboard APIs
"""

from __future__ import annotations

import csv
import io
import json
import os
import urllib.request
from collections import Counter
from datetime import datetime, timedelta
from typing import Optional

from flask import (
    Flask,
    Response,
    jsonify,
    render_template,
    request,
    send_file,
    send_from_directory,
    session,
)
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
except Exception:
    pass

import ai_engine
import db

# ─────────────────────────────────────────────
# App Setup
# ─────────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
UPLOAD_DIR = "/tmp/uploads" if os.environ.get("VERCEL") else os.path.join(BASE_DIR, "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

ALLOWED_EXTENSIONS = {"mp3", "wav", "mp4", "m4a", "ogg", "webm", "flac", "aac", "mpeg", "wma"}
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "100") or 100)

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY") or "autocloneai-dev-secret-change-me"
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_MB * 1024 * 1024

# Initialize database (Supabase PostgreSQL or SQLite fallback)
db.init_db()


# ─────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────
def _current_user_id() -> int:
    return int(session.get("user_id", 0) or 0)


def _allowed_file(filename: str) -> bool:
    if not filename or "." not in filename:
        return False
    ext = filename.rsplit(".", 1)[1].lower()
    return ext in ALLOWED_EXTENSIONS


def _safe_json() -> dict:
    return request.get_json(silent=True) or {}


def _get_active_keyword_rules() -> list[dict]:
    return db.fetch_all(
        "SELECT id, keyword, response, category, is_active FROM keyword_rules WHERE is_active = 1 ORDER BY LENGTH(keyword) DESC"
    )


def _meeting_accessible(meeting: Optional[dict]) -> bool:
    if not meeting:
        return False
    uid = _current_user_id()
    owner_id = int(meeting.get("user_id") or 0)
    # Logged-in users own their meetings; guest meetings (user_id=0) remain accessible
    return owner_id == uid or (uid == 0 and owner_id == 0)


def _persist_keywords_and_actions(
    meeting_id: int,
    actions: list[dict],
    keyword_counts: dict[str, int],
    *,
    replace: bool = False,
):
    now = db.utc_now_str()
    if replace:
        db.execute("DELETE FROM action_items WHERE meeting_id = ?", (meeting_id,))
        db.execute("DELETE FROM keyword_hits WHERE meeting_id = ?", (meeting_id,))

    for a in actions:
        task = str(a.get("task", "")).strip()
        if not task:
            continue
        db.execute(
            "INSERT INTO action_items (meeting_id, task, owner, due_date, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                meeting_id,
                task[:240],
                str(a.get("owner") or "Team")[:80],
                a.get("due_date"),
                a.get("status") if a.get("status") in ("pending", "done") else "pending",
                now,
            ),
        )

    for kw, cnt in (keyword_counts or {}).items():
        if int(cnt) > 0:
            db.execute(
                "INSERT INTO keyword_hits (meeting_id, keyword, count, created_at) VALUES (?, ?, ?, ?)",
                (meeting_id, str(kw)[:100], int(cnt), now),
            )


def _merge_keyword_counts(detected: dict[str, int], client_counts: Optional[dict]) -> dict[str, int]:
    merged = dict(detected or {})
    if isinstance(client_counts, dict):
        for k, v in client_counts.items():
            try:
                key = str(k).strip().lower()
                val = int(v)
                if key and val > 0:
                    merged[key] = max(merged.get(key, 0), val)
            except (TypeError, ValueError):
                continue
    return merged


def _format_meeting_row(m: dict) -> dict:
    item = dict(m)
    try:
        item["keywords"] = json.loads(item.get("keywords_json") or "{}")
    except Exception:
        item["keywords"] = {}
    return item


# ─────────────────────────────────────────────
# Error Handlers
# ─────────────────────────────────────────────
@app.errorhandler(413)
def handle_file_too_large(_e):
    return jsonify({"error": f"File is too large. Maximum allowed size is {MAX_UPLOAD_MB} MB."}), 413


@app.errorhandler(404)
def handle_not_found(_e):
    if request.path.startswith("/api/"):
        return jsonify({"error": "Endpoint not found."}), 404
    return render_template("index.html"), 404


@app.errorhandler(500)
def handle_server_error(e):
    db.log_event("server_error", f"500 error on {request.path}: {e}", level="error", user_id=_current_user_id())
    if request.path.startswith("/api/"):
        return jsonify({"error": "Internal server error occurred."}), 500
    return "Internal Server Error", 500


# ═══════════════════════════════════════════════
# PAGE ROUTES
# ═══════════════════════════════════════════════
@app.route("/")
def home():
    return render_template("index.html")


@app.route("/upload")
def upload_page():
    return render_template("upload.html")


@app.route("/auto-join")
def auto_join_page():
    return render_template("auto-join.html")


@app.route("/history")
def history_page():
    return render_template("history.html")


@app.route("/ai-recorded")
def ai_recorded_page():
    return render_template("ai_recorded.html")


@app.route("/uploaded-history")
def uploaded_history_page():
    return render_template("uploaded_history.html")


@app.route("/analytics")
def analytics_page():
    return render_template("analytics.html")


@app.route("/keywords")
def keywords_page():
    return render_template("keywords.html")


@app.route("/login")
def login_page():
    return render_template("login.html")


@app.route("/signup")
def signup_page():
    return render_template("signup.html")


# ═══════════════════════════════════════════════
# API: Health & System Status
# ═══════════════════════════════════════════════
@app.route("/api/health")
def api_health():
    db_info = db.check_health()
    whisper_info = ai_engine.get_whisper_status()
    return jsonify({
        "status": "ok" if db_info["ok"] else "degraded",
        "database": db_info,
        "whisper": whisper_info,
        "llm_configured": bool(
            db.get_env_ci("GEMINI_API_KEY", "OPENAI_API_KEY", "openai_api", "OPENAI_KEY")
        ),
        "max_upload_mb": MAX_UPLOAD_MB,
    })


# ═══════════════════════════════════════════════
# API: AssemblyAI Temp Token (optional, env-based)
# ═══════════════════════════════════════════════
@app.route("/api/assemblyai-token")
def assemblyai_token():
    api_key = os.environ.get("ASSEMBLYAI_API_KEY", "").strip()
    if not api_key:
        return jsonify({
            "error": "ASSEMBLYAI_API_KEY is not set in .env. Browser Web Speech Recognition is used by default."
        }), 503
    try:
        req = urllib.request.Request(
            "https://api.assemblyai.com/v2/realtime/token",
            data=json.dumps({"expires_in": 3600}).encode(),
            headers={"Authorization": api_key, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=10) as res:
            data = json.loads(res.read())
            return jsonify({"token": data["token"]})
    except Exception as e:
        db.log_event("assemblyai_error", f"Token fetch failed: {e}", level="warning", user_id=_current_user_id())
        return jsonify({"error": str(e)}), 500


# ═══════════════════════════════════════════════
# API: Auth
# ═══════════════════════════════════════════════
@app.route("/api/signup", methods=["POST"])
def api_signup():
    data = _safe_json()
    fullname = str(data.get("fullname", "")).strip()
    email = str(data.get("email", "")).strip().lower()
    username = str(data.get("username", "")).strip().lower()
    password = str(data.get("password", ""))
    confirm = str(data.get("confirm", ""))

    if not all([fullname, email, username, password]):
        return jsonify({"error": "All fields are required."}), 400
    if "@" not in email or "." not in email:
        return jsonify({"error": "Please enter a valid email address."}), 400
    if len(username) < 3:
        return jsonify({"error": "Username must be at least 3 characters."}), 400
    if password != confirm:
        return jsonify({"error": "Passwords do not match."}), 400
    if len(password) < 6:
        return jsonify({"error": "Password must be at least 6 characters."}), 400

    try:
        new_id = db.insert_returning_id(
            "INSERT INTO users (fullname, email, username, password, created_at) VALUES (?, ?, ?, ?, ?)",
            (fullname, email, username, generate_password_hash(password), db.utc_now_str()),
        )
        db.log_event("user_signup", f"New user registered: {username}", level="success", user_id=new_id)
        return jsonify({"message": "Account created! Please login."}), 201
    except Exception as e:
        if db.is_integrity_error(e):
            field = "Email" if "email" in str(e).lower() else "Username"
            return jsonify({"error": f"{field} already exists."}), 409
        db.log_event("signup_error", f"Signup DB error: {e}", level="error")
        return jsonify({"error": f"Database error: {e}"}), 500


@app.route("/api/login", methods=["POST"])
def api_login():
    data = _safe_json()
    username = str(data.get("username", "")).strip().lower()
    password = str(data.get("password", ""))

    if not username or not password:
        return jsonify({"error": "Please enter both username/email and password."}), 400

    try:
        user = db.fetch_one(
            "SELECT * FROM users WHERE username = ? OR email = ?",
            (username, username),
        )
    except Exception as e:
        db.log_event("login_error", f"Login DB error: {e}", level="error")
        return jsonify({"error": f"Database error: {e}"}), 500

    if not user or not check_password_hash(user["password"], password):
        db.log_event("login_failed", f"Failed login attempt for '{username}'", level="warning")
        return jsonify({"error": "Invalid username or password."}), 401

    session["user_id"] = int(user["id"])
    session["username"] = user["username"]
    session["fullname"] = user["fullname"]
    db.log_event("user_login", f"User logged in: {user['username']}", level="info", user_id=int(user["id"]))

    return jsonify({
        "message": f"Welcome back, {user['fullname']}!",
        "username": user["username"],
        "fullname": user["fullname"],
    }), 200


@app.route("/api/logout", methods=["POST"])
def api_logout():
    uid = _current_user_id()
    uname = session.get("username", "unknown")
    session.clear()
    if uid:
        db.log_event("user_logout", f"User logged out: {uname}", level="info", user_id=uid)
    return jsonify({"message": "Logged out."}), 200


@app.route("/api/me")
def api_me():
    if "user_id" in session:
        return jsonify({
            "logged_in": True,
            "user_id": session["user_id"],
            "username": session["username"],
            "fullname": session["fullname"],
            "db_engine": db.DB_ENGINE,
        })
    return jsonify({"logged_in": False, "db_engine": db.DB_ENGINE})


# ═══════════════════════════════════════════════
# API: Keywords Management & Detection
# ═══════════════════════════════════════════════
@app.route("/api/keywords", methods=["GET"])
def api_list_keywords():
    active_only = request.args.get("active")
    if active_only == "1":
        rows = db.fetch_all("SELECT * FROM keyword_rules WHERE is_active = 1 ORDER BY category, keyword")
    else:
        rows = db.fetch_all("SELECT * FROM keyword_rules ORDER BY is_active DESC, category, keyword")
    return jsonify({"keywords": rows})


@app.route("/api/keywords", methods=["POST"])
def api_create_keyword():
    data = _safe_json()
    keyword = str(data.get("keyword", "")).strip().lower()
    response = str(data.get("response", "")).strip()
    category = str(data.get("category", "general")).strip().lower() or "general"

    if not keyword or not response:
        return jsonify({"error": "Keyword and intelligent response are both required."}), 400
    if len(keyword) > 80:
        return jsonify({"error": "Keyword must be 80 characters or fewer."}), 400

    try:
        new_id = db.insert_returning_id(
            "INSERT INTO keyword_rules (keyword, response, category, is_active, created_at) VALUES (?, ?, ?, 1, ?)",
            (keyword, response[:300], category[:40], db.utc_now_str()),
        )
        db.log_event(
            "keyword_added",
            f"Added keyword rule '{keyword}' ({category})",
            level="info",
            user_id=_current_user_id(),
        )
        row = db.fetch_one("SELECT * FROM keyword_rules WHERE id = ?", (new_id,))
        return jsonify({"keyword": row, "message": "Keyword rule added."}), 201
    except Exception as e:
        if db.is_integrity_error(e):
            return jsonify({"error": f"Keyword '{keyword}' already exists."}), 409
        return jsonify({"error": str(e)}), 500


@app.route("/api/keywords/<int:rule_id>", methods=["PATCH", "PUT"])
def api_update_keyword(rule_id: int):
    existing = db.fetch_one("SELECT * FROM keyword_rules WHERE id = ?", (rule_id,))
    if not existing:
        return jsonify({"error": "Keyword rule not found."}), 404
    data = _safe_json()
    keyword = str(data.get("keyword", existing["keyword"])).strip().lower()
    response = str(data.get("response", existing["response"])).strip()
    category = str(data.get("category", existing["category"])).strip().lower() or "general"
    is_active = existing["is_active"]
    if "is_active" in data:
        is_active = 1 if data["is_active"] else 0

    if not keyword or not response:
        return jsonify({"error": "Keyword and response cannot be empty."}), 400

    try:
        db.execute(
            "UPDATE keyword_rules SET keyword = ?, response = ?, category = ?, is_active = ? WHERE id = ?",
            (keyword, response[:300], category[:40], is_active, rule_id),
        )
        row = db.fetch_one("SELECT * FROM keyword_rules WHERE id = ?", (rule_id,))
        return jsonify({"keyword": row, "message": "Keyword rule updated."})
    except Exception as e:
        if db.is_integrity_error(e):
            return jsonify({"error": f"Keyword '{keyword}' already exists."}), 409
        return jsonify({"error": str(e)}), 500


@app.route("/api/keywords/<int:rule_id>", methods=["DELETE"])
def api_delete_keyword(rule_id: int):
    existing = db.fetch_one("SELECT * FROM keyword_rules WHERE id = ?", (rule_id,))
    if not existing:
        return jsonify({"error": "Keyword rule not found."}), 404
    db.execute("DELETE FROM keyword_rules WHERE id = ?", (rule_id,))
    db.log_event(
        "keyword_deleted",
        f"Deleted keyword rule '{existing['keyword']}'",
        level="info",
        user_id=_current_user_id(),
    )
    return jsonify({"message": "Keyword rule deleted."})


@app.route("/api/keywords/detect", methods=["POST"])
def api_detect_keywords():
    data = _safe_json()
    text = str(data.get("text", ""))
    rules = _get_active_keyword_rules()
    result = ai_engine.detect_keywords(text, rules)
    return jsonify(result)


# ═══════════════════════════════════════════════
# API: Upload & Process Recorded Meeting Audio
# ═══════════════════════════════════════════════
@app.route("/api/transcribe", methods=["POST"])
def api_transcribe():
    if "audio" not in request.files:
        return jsonify({"error": "No audio/video file uploaded."}), 400
    file = request.files["audio"]
    if not file or not file.filename:
        return jsonify({"error": "Empty filename."}), 400
    if not _allowed_file(file.filename):
        return jsonify({
            "error": f"Unsupported file type. Allowed: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
        }), 400

    safe_name = secure_filename(file.filename)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    stored_filename = f"{timestamp}_{safe_name}"
    filepath = os.path.join(UPLOAD_DIR, stored_filename)
    file.save(filepath)

    custom_title = str(request.form.get("title", "")).strip()
    language = str(request.form.get("language", "auto")).strip()
    meeting_title = custom_title or f"Upload – {safe_name}"
    user_id = _current_user_id()

    try:
        tx = ai_engine.transcribe_audio_file(filepath, language=language)
        transcript = tx["text"]
        duration = tx["duration"]
        duration_seconds = tx["duration_seconds"]
    except Exception as e:
        db.log_event(
            "upload_failed",
            f"Transcription failed for '{safe_name}': {e}",
            level="error",
            user_id=user_id,
        )
        return jsonify({"error": f"Transcription failed: {e}"}), 500

    rules = _get_active_keyword_rules()
    kw_result = ai_engine.detect_keywords(transcript, rules)
    actions = ai_engine.extract_actions(transcript)
    summary = ai_engine.generate_summary(
        transcript,
        actions=actions,
        keywords=kw_result["counts"],
        duration=duration,
    )
    word_count = len(transcript.split())
    speaker_count = ai_engine.count_speakers(transcript)
    now = db.utc_now_str()

    try:
        meeting_id = db.insert_returning_id(
            """
            INSERT INTO meetings
                (user_id, title, source, duration, duration_seconds, audio_filename,
                 transcript, summary, word_count, speaker_count, keywords_json,
                 status, created_at, updated_at)
            VALUES (?, ?, 'upload', ?, ?, ?, ?, ?, ?, ?, ?, 'completed', ?, ?)
            """,
            (
                user_id,
                meeting_title[:200],
                duration,
                duration_seconds,
                stored_filename,
                transcript,
                summary,
                word_count,
                speaker_count,
                json.dumps(kw_result["counts"]),
                now,
                now,
            ),
        )
        _persist_keywords_and_actions(meeting_id, actions, kw_result["counts"])
        db.log_event(
            "upload_processed",
            f"Processed recording '{safe_name}' -> Meeting #{meeting_id} ({word_count} words, {len(actions)} actions, {len(kw_result['counts'])} keywords).",
            level="success",
            meeting_id=meeting_id,
            user_id=user_id,
            meta={"filename": stored_filename, "duration": duration, "language": tx.get("language")},
        )
    except Exception as e:
        db.log_event("db_error", f"Failed saving uploaded meeting: {e}", level="error", user_id=user_id)
        return jsonify({"error": f"Database error: {e}"}), 500

    return jsonify({
        "meeting_id": meeting_id,
        "title": meeting_title,
        "transcript": transcript,
        "summary": summary,
        "actions": actions,
        "keywords": kw_result["counts"],
        "keyword_matches": kw_result["matches"],
        "duration": duration,
        "word_count": word_count,
        "language": tx.get("language"),
        "audio_url": f"/api/audio/{meeting_id}",
    })


# ═══════════════════════════════════════════════
# API: Live Meeting Auto-Save Draft & Finalize
# ═══════════════════════════════════════════════
@app.route("/api/live-draft", methods=["POST"])
def api_live_draft():
    """Periodically auto-save an in-progress live meeting so transcripts are never lost."""
    data = _safe_json()
    transcript = str(data.get("transcript", "")).strip()
    if not transcript:
        return jsonify({"error": "Empty transcript"}), 400

    user_id = _current_user_id()
    meeting_id = data.get("meeting_id")
    title = str(data.get("title", "")).strip() or f"Live Meeting – {datetime.now().strftime('%Y-%m-%d %H:%M')}"
    meeting_link = str(data.get("meeting_link", "")).strip()
    duration = str(data.get("duration", "")).strip()
    duration_seconds = ai_engine.parse_duration_to_seconds(duration)
    word_count = len(transcript.split())
    speaker_count = ai_engine.count_speakers(transcript)
    rules = _get_active_keyword_rules()
    kw_counts = _merge_keyword_counts(ai_engine.detect_keywords(transcript, rules)["counts"], data.get("keywords"))
    now = db.utc_now_str()

    try:
        if meeting_id:
            existing = db.fetch_one("SELECT * FROM meetings WHERE id = ?", (int(meeting_id),))
            if existing and _meeting_accessible(existing):
                db.execute(
                    """
                    UPDATE meetings
                    SET title = ?, meeting_link = ?, duration = ?, duration_seconds = ?,
                        transcript = ?, word_count = ?, speaker_count = ?, keywords_json = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        title[:200], meeting_link[:500], duration, duration_seconds,
                        transcript, word_count, speaker_count, json.dumps(kw_counts),
                        now, int(meeting_id),
                    ),
                )
                return jsonify({"meeting_id": int(meeting_id), "saved": True, "word_count": word_count})

        new_id = db.insert_returning_id(
            """
            INSERT INTO meetings
                (user_id, title, source, meeting_link, duration, duration_seconds,
                 transcript, summary, word_count, speaker_count, keywords_json,
                 status, created_at, updated_at)
            VALUES (?, ?, 'live', ?, ?, ?, ?, '', ?, ?, ?, 'active', ?, ?)
            """,
            (
                user_id, title[:200], meeting_link[:500], duration, duration_seconds,
                transcript, word_count, speaker_count, json.dumps(kw_counts),
                now, now,
            ),
        )
        db.log_event(
            "live_meeting_started",
            f"Live meeting draft started: '{title}' (#{new_id})",
            level="info",
            meeting_id=new_id,
            user_id=user_id,
        )
        return jsonify({"meeting_id": new_id, "saved": True, "word_count": word_count}), 201
    except Exception as e:
        return jsonify({"error": f"Database error: {e}"}), 500


@app.route("/api/save-live", methods=["POST"])
def api_save_live():
    data = _safe_json()
    transcript = str(data.get("transcript", "")).strip()
    title = str(data.get("title", "")).strip() or f"Live Meeting – {datetime.now().strftime('%Y-%m-%d %H:%M')}"
    meeting_link = str(data.get("meeting_link", "")).strip()
    duration = str(data.get("duration", "")).strip()
    duration_seconds = ai_engine.parse_duration_to_seconds(duration)
    draft_id = data.get("meeting_id")
    user_id = _current_user_id()

    if not transcript:
        return jsonify({"error": "No speech transcript captured to save."}), 400

    rules = _get_active_keyword_rules()
    kw_result = ai_engine.detect_keywords(transcript, rules)
    kw_counts = _merge_keyword_counts(kw_result["counts"], data.get("keywords"))
    actions = ai_engine.extract_actions(transcript)
    summary = ai_engine.generate_summary(
        transcript,
        actions=actions,
        keywords=kw_counts,
        duration=duration,
    )
    word_count = len(transcript.split())
    speaker_count = ai_engine.count_speakers(transcript)
    now = db.utc_now_str()

    try:
        meeting_id = None
        if draft_id:
            existing = db.fetch_one("SELECT * FROM meetings WHERE id = ?", (int(draft_id),))
            if existing and _meeting_accessible(existing):
                meeting_id = int(draft_id)
                db.execute(
                    """
                    UPDATE meetings
                    SET title = ?, meeting_link = ?, duration = ?, duration_seconds = ?,
                        transcript = ?, summary = ?, word_count = ?, speaker_count = ?,
                        keywords_json = ?, status = 'completed', updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        title[:200], meeting_link[:500], duration, duration_seconds,
                        transcript, summary, word_count, speaker_count,
                        json.dumps(kw_counts), now, meeting_id,
                    ),
                )
                _persist_keywords_and_actions(meeting_id, actions, kw_counts, replace=True)

        if meeting_id is None:
            meeting_id = db.insert_returning_id(
                """
                INSERT INTO meetings
                    (user_id, title, source, meeting_link, duration, duration_seconds,
                     transcript, summary, word_count, speaker_count, keywords_json,
                     status, created_at, updated_at)
                VALUES (?, ?, 'live', ?, ?, ?, ?, ?, ?, ?, ?, 'completed', ?, ?)
                """,
                (
                    user_id, title[:200], meeting_link[:500], duration, duration_seconds,
                    transcript, summary, word_count, speaker_count, json.dumps(kw_counts),
                    now, now,
                ),
            )
            _persist_keywords_and_actions(meeting_id, actions, kw_counts)

        db.log_event(
            "live_meeting_saved",
            f"Live meeting saved: '{title}' (#{meeting_id}, {word_count} words, {len(actions)} actions, {len(kw_counts)} keywords).",
            level="success",
            meeting_id=meeting_id,
            user_id=user_id,
            meta={"duration": duration, "keywords": kw_counts},
        )
    except Exception as e:
        db.log_event("db_error", f"Failed saving live meeting: {e}", level="error", user_id=user_id)
        return jsonify({"error": f"Database error: {e}"}), 500

    return jsonify({
        "meeting_id": meeting_id,
        "summary": summary,
        "actions": actions,
        "keywords": kw_counts,
        "word_count": word_count,
        "speaker_count": speaker_count,
    })


# ═══════════════════════════════════════════════
# API: Meeting History Management (CRUD + Export + Audio)
# ═══════════════════════════════════════════════
@app.route("/api/history")
def api_history():
    user_id = _current_user_id()
    source = request.args.get("source", "").strip().lower()
    status = request.args.get("status", "").strip().lower()
    search = request.args.get("q", "").strip().lower()
    limit = min(500, max(1, int(request.args.get("limit", "200") or 200)))

    sql = (
        "SELECT m.id, m.title, m.source, m.duration, m.duration_seconds, "
        "m.audio_filename, m.word_count, m.speaker_count, m.keywords_json, "
        "m.status, m.created_at, m.updated_at, "
        "(SELECT COUNT(*) FROM action_items a WHERE a.meeting_id = m.id) AS actions_count, "
        "(SELECT COUNT(*) FROM action_items a WHERE a.meeting_id = m.id AND a.status = 'done') AS actions_done "
        "FROM meetings m WHERE m.user_id = ?"
    )
    params = [user_id]
    if source in ("live", "upload"):
        sql += " AND m.source = ?"
        params.append(source)
    if status in ("active", "completed"):
        sql += " AND m.status = ?"
        params.append(status)
    if search:
        sql += " AND (LOWER(m.title) LIKE ? OR LOWER(COALESCE(m.transcript, '')) LIKE ? OR LOWER(COALESCE(m.summary, '')) LIKE ?)"
        like = f"%{search}%"
        params.extend([like, like, like])
    sql += f" ORDER BY m.created_at DESC LIMIT {limit}"

    rows = db.fetch_all(sql, params)
    return jsonify({"meetings": [_format_meeting_row(r) for r in rows]})


@app.route("/api/meeting/<int:meeting_id>", methods=["GET"])
def api_meeting(meeting_id: int):
    meeting = db.fetch_one("SELECT * FROM meetings WHERE id = ?", (meeting_id,))
    if not meeting:
        return jsonify({"error": "Meeting not found."}), 404
    if not _meeting_accessible(meeting):
        return jsonify({"error": "Access denied."}), 403

    actions = db.fetch_all(
        "SELECT * FROM action_items WHERE meeting_id = ? ORDER BY id ASC",
        (meeting_id,),
    )
    keywords = db.fetch_all(
        "SELECT keyword, count FROM keyword_hits WHERE meeting_id = ? ORDER BY count DESC",
        (meeting_id,),
    )
    logs = db.fetch_all(
        "SELECT id, event_type, level, message, created_at FROM meeting_logs WHERE meeting_id = ? ORDER BY created_at DESC LIMIT 30",
        (meeting_id,),
    )
    m = _format_meeting_row(meeting)
    m["audio_url"] = f"/api/audio/{meeting_id}" if m.get("audio_filename") else None
    return jsonify({
        "meeting": m,
        "actions": actions,
        "keyword_hits": keywords,
        "logs": logs,
    })


@app.route("/api/meeting/<int:meeting_id>", methods=["PATCH"])
def api_update_meeting(meeting_id: int):
    meeting = db.fetch_one("SELECT * FROM meetings WHERE id = ?", (meeting_id,))
    if not meeting:
        return jsonify({"error": "Meeting not found."}), 404
    if not _meeting_accessible(meeting):
        return jsonify({"error": "Access denied."}), 403

    data = _safe_json()
    title = str(data.get("title", meeting["title"])).strip()
    summary = meeting.get("summary", "")
    if "summary" in data:
        summary = str(data["summary"])
    if not title:
        return jsonify({"error": "Title cannot be empty."}), 400

    db.execute(
        "UPDATE meetings SET title = ?, summary = ?, updated_at = ? WHERE id = ?",
        (title[:200], summary, db.utc_now_str(), meeting_id),
    )
    db.log_event(
        "meeting_updated",
        f"Updated meeting #{meeting_id} title to '{title[:80]}'",
        level="info",
        meeting_id=meeting_id,
        user_id=_current_user_id(),
    )
    updated = db.fetch_one("SELECT * FROM meetings WHERE id = ?", (meeting_id,))
    return jsonify({"meeting": _format_meeting_row(updated), "message": "Meeting updated."})


@app.route("/api/meeting/<int:meeting_id>", methods=["DELETE"])
def api_delete_meeting(meeting_id: int):
    meeting = db.fetch_one("SELECT * FROM meetings WHERE id = ?", (meeting_id,))
    if not meeting:
        return jsonify({"error": "Meeting not found."}), 404
    if not _meeting_accessible(meeting):
        return jsonify({"error": "Access denied."}), 403

    title = meeting.get("title", f"#{meeting_id}")
    audio_file = meeting.get("audio_filename") or ""
    db.execute("DELETE FROM meetings WHERE id = ?", (meeting_id,))

    # Clean up stored audio file if no other meeting references it
    if audio_file:
        safe_audio = os.path.basename(audio_file)
        audio_path = os.path.join(UPLOAD_DIR, safe_audio)
        if os.path.exists(audio_path):
            try:
                os.remove(audio_path)
            except Exception:
                pass

    db.log_event(
        "meeting_deleted",
        f"Deleted meeting #{meeting_id} ('{title}')",
        level="warning",
        user_id=_current_user_id(),
    )
    return jsonify({"message": "Meeting deleted."})


@app.route("/api/audio/<int:meeting_id>")
def api_meeting_audio(meeting_id: int):
    meeting = db.fetch_one("SELECT user_id, audio_filename FROM meetings WHERE id = ?", (meeting_id,))
    if not meeting or not meeting.get("audio_filename"):
        return jsonify({"error": "Audio file not found."}), 404
    if not _meeting_accessible(meeting):
        return jsonify({"error": "Access denied."}), 403
    filename = os.path.basename(meeting["audio_filename"])
    full_path = os.path.join(UPLOAD_DIR, filename)
    if not os.path.exists(full_path):
        return jsonify({"error": "Audio file is missing on disk."}), 404
    return send_from_directory(UPLOAD_DIR, filename)


@app.route("/api/meeting/<int:meeting_id>/export")
def api_export_meeting(meeting_id: int):
    meeting = db.fetch_one("SELECT * FROM meetings WHERE id = ?", (meeting_id,))
    if not meeting:
        return jsonify({"error": "Meeting not found."}), 404
    if not _meeting_accessible(meeting):
        return jsonify({"error": "Access denied."}), 403

    fmt = request.args.get("format", "txt").strip().lower()
    actions = db.fetch_all("SELECT * FROM action_items WHERE meeting_id = ? ORDER BY id ASC", (meeting_id,))
    m = _format_meeting_row(meeting)
    safe_title = secure_filename(m["title"]) or f"meeting_{meeting_id}"

    if fmt == "json":
        payload = json.dumps({"meeting": m, "actions": actions}, indent=2, ensure_ascii=False)
        return Response(
            payload,
            mimetype="application/json",
            headers={"Content-Disposition": f'attachment; filename="{safe_title}.json"'},
        )

    if fmt == "md":
        lines = [
            f"# {m['title']}",
            "",
            f"- **Source:** {m['source']}",
            f"- **Date:** {m.get('created_at', '')}",
            f"- **Duration:** {m.get('duration') or 'N/A'}",
            f"- **Word Count:** {m.get('word_count', 0)}",
            "",
            "## Summary",
            "",
            "```",
            m.get("summary") or "No summary available.",
            "```",
            "",
            "## Action Items",
            "",
        ]
        if actions:
            for a in actions:
                mark = "x" if a["status"] == "done" else " "
                meta = f" _(Owner: {a.get('owner') or 'Team'}"
                if a.get("due_date"):
                    meta += f", Due: {a['due_date']}"
                meta += ")_"
                lines.append(f"- [{mark}] {a['task']}{meta}")
        else:
            lines.append("_No action items._")
        lines.extend(["", "## Transcript", "", m.get("transcript") or "_Empty._", ""])
        return Response(
            "\n".join(lines),
            mimetype="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{safe_title}.md"'},
        )

    # Default: plain text
    lines = [
        f"TITLE: {m['title']}",
        f"SOURCE: {m['source']}",
        f"DATE: {m.get('created_at', '')}",
        f"DURATION: {m.get('duration') or 'N/A'}",
        f"WORDS: {m.get('word_count', 0)}",
        "=" * 60,
        "",
        "SUMMARY",
        "-" * 60,
        m.get("summary") or "No summary available.",
        "",
        "ACTION ITEMS",
        "-" * 60,
    ]
    if actions:
        for i, a in enumerate(actions, 1):
            lines.append(f"{i}. [{a['status'].upper()}] {a['task']} (Owner: {a.get('owner') or 'Team'}, Due: {a.get('due_date') or 'N/A'})")
    else:
        lines.append("None")
    lines.extend(["", "TRANSCRIPT", "-" * 60, m.get("transcript") or "(empty)", ""])
    return Response(
        "\n".join(lines),
        mimetype="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{safe_title}.txt"'},
    )


# ═══════════════════════════════════════════════
# API: Action Items
# ═══════════════════════════════════════════════
@app.route("/api/meeting/<int:meeting_id>/actions", methods=["POST"])
def api_add_action(meeting_id: int):
    meeting = db.fetch_one("SELECT user_id FROM meetings WHERE id = ?", (meeting_id,))
    if not meeting:
        return jsonify({"error": "Meeting not found."}), 404
    if not _meeting_accessible(meeting):
        return jsonify({"error": "Access denied."}), 403

    data = _safe_json()
    task = str(data.get("task", "")).strip()
    owner = str(data.get("owner", "Team")).strip() or "Team"
    due_date = str(data.get("due_date", "")).strip() or None
    if not task:
        return jsonify({"error": "Task description is required."}), 400

    aid = db.insert_returning_id(
        "INSERT INTO action_items (meeting_id, task, owner, due_date, status, created_at) VALUES (?, ?, ?, ?, 'pending', ?)",
        (meeting_id, task[:240], owner[:80], due_date, db.utc_now_str()),
    )
    row = db.fetch_one("SELECT * FROM action_items WHERE id = ?", (aid,))
    return jsonify({"action": row}), 201


@app.route("/api/action/<int:action_id>", methods=["PATCH"])
def api_update_action(action_id: int):
    action = db.fetch_one(
        "SELECT a.*, m.user_id FROM action_items a JOIN meetings m ON a.meeting_id = m.id WHERE a.id = ?",
        (action_id,),
    )
    if not action:
        return jsonify({"error": "Action item not found."}), 404
    if not _meeting_accessible(action):
        return jsonify({"error": "Access denied."}), 403

    data = _safe_json()
    status = data.get("status", action["status"])
    if status not in ("pending", "done"):
        return jsonify({"error": "Invalid status. Must be 'pending' or 'done'."}), 400
    task = str(data.get("task", action["task"])).strip() or action["task"]
    owner = str(data.get("owner", action.get("owner") or "Team")).strip() or "Team"
    due_date = data.get("due_date", action.get("due_date"))

    db.execute(
        "UPDATE action_items SET status = ?, task = ?, owner = ?, due_date = ? WHERE id = ?",
        (status, task[:240], owner[:80], due_date, action_id),
    )
    return jsonify({"message": "Updated", "status": status})


@app.route("/api/action/<int:action_id>", methods=["DELETE"])
def api_delete_action(action_id: int):
    action = db.fetch_one(
        "SELECT a.*, m.user_id FROM action_items a JOIN meetings m ON a.meeting_id = m.id WHERE a.id = ?",
        (action_id,),
    )
    if not action:
        return jsonify({"error": "Action item not found."}), 404
    if not _meeting_accessible(action):
        return jsonify({"error": "Access denied."}), 403
    db.execute("DELETE FROM action_items WHERE id = ?", (action_id,))
    return jsonify({"message": "Deleted"})


# ═══════════════════════════════════════════════
# API: Text-to-Speech (gTTS MP3 synthesis)
# ═══════════════════════════════════════════════
@app.route("/api/tts", methods=["POST"])
def api_tts():
    data = _safe_json()
    text = str(data.get("text", "")).strip()
    lang = str(data.get("lang", "en")).strip()
    if not text:
        return jsonify({"error": "No text provided for speech synthesis."}), 400
    try:
        mp3_bytes = ai_engine.synthesize_speech_mp3(text, lang=lang)
        return send_file(
            io.BytesIO(mp3_bytes),
            mimetype="audio/mpeg",
            as_attachment=False,
            download_name="autoclone_response.mp3",
        )
    except Exception as e:
        db.log_event("tts_error", f"TTS generation failed: {e}", level="warning", user_id=_current_user_id())
        return jsonify({"error": f"Text-to-Speech failed: {e}"}), 500


# ═══════════════════════════════════════════════
# API: Analytics & Logs
# ═══════════════════════════════════════════════
@app.route("/api/analytics")
def api_analytics():
    user_id = _current_user_id()
    meetings = db.fetch_all(
        "SELECT id, title, source, duration, duration_seconds, word_count, speaker_count, keywords_json, status, created_at "
        "FROM meetings WHERE user_id = ? ORDER BY created_at DESC",
        (user_id,),
    )
    actions = db.fetch_all(
        "SELECT a.status, a.owner, a.due_date FROM action_items a "
        "JOIN meetings m ON a.meeting_id = m.id WHERE m.user_id = ?",
        (user_id,),
    )
    hit_rows = db.fetch_all(
        "SELECT k.keyword, SUM(k.count) AS total FROM keyword_hits k "
        "JOIN meetings m ON k.meeting_id = m.id WHERE m.user_id = ? "
        "GROUP BY k.keyword ORDER BY total DESC LIMIT 10",
        (user_id,),
    )

    total_meetings = len(meetings)
    live_count = sum(1 for m in meetings if m.get("source") == "live")
    upload_count = sum(1 for m in meetings if m.get("source") == "upload")
    total_words = sum(int(m.get("word_count") or 0) for m in meetings)
    total_seconds = sum(int(m.get("duration_seconds") or 0) for m in meetings)
    avg_words = round(total_words / total_meetings) if total_meetings else 0

    total_actions = len(actions)
    done_actions = sum(1 for a in actions if a.get("status") == "done")
    pending_actions = total_actions - done_actions
    completion_rate = round((done_actions / total_actions) * 100) if total_actions else 0

    # Aggregate keywords from both keyword_hits and legacy meetings.keywords_json
    kw_counter = Counter()
    for r in hit_rows:
        kw_counter[r["keyword"]] += int(r["total"] or 0)
    if not kw_counter:
        for m in meetings:
            try:
                kws = json.loads(m.get("keywords_json") or "{}")
                for k, v in kws.items():
                    kw_counter[k] += int(v)
            except Exception:
                pass
    top_keywords = [{"keyword": k, "count": c} for k, c in kw_counter.most_common(10)]
    total_keyword_hits = sum(kw_counter.values())

    # 14-day timeline
    today = datetime.now().date()
    day_buckets = {(today - timedelta(days=i)).isoformat(): 0 for i in range(13, -1, -1)}
    for m in meetings:
        day_str = str(m.get("created_at") or "")[:10]
        if day_str in day_buckets:
            day_buckets[day_str] += 1
    timeline = [{"date": d, "count": c} for d, c in day_buckets.items()]

    # Active rules & log count
    rules_row = db.fetch_one("SELECT COUNT(*) AS cnt FROM keyword_rules WHERE is_active = 1")
    logs_row = db.fetch_one("SELECT COUNT(*) AS cnt FROM meeting_logs WHERE user_id = ? OR user_id = 0", (user_id,))

    return jsonify({
        "db_engine": db.DB_ENGINE,
        "db_note": db.DB_STATUS_NOTE,
        "connected_to_postgres": db.USE_POSTGRES,
        "totals": {
            "meetings": total_meetings,
            "live_meetings": live_count,
            "uploaded_meetings": upload_count,
            "total_words": total_words,
            "avg_words_per_meeting": avg_words,
            "total_duration": ai_engine.format_duration(total_seconds),
            "total_duration_seconds": total_seconds,
            "action_items": total_actions,
            "actions_done": done_actions,
            "actions_pending": pending_actions,
            "action_completion_rate": completion_rate,
            "keyword_hits": total_keyword_hits,
            "active_keyword_rules": int(rules_row["cnt"]) if rules_row else 0,
            "total_logs": int(logs_row["cnt"]) if logs_row else 0,
        },
        "timeline": timeline,
        "top_keywords": top_keywords,
        "recent_meetings": [_format_meeting_row(m) for m in meetings[:6]],
    })


@app.route("/api/logs")
def api_logs():
    user_id = _current_user_id()
    level = request.args.get("level", "").strip().lower()
    event_type = request.args.get("event_type", "").strip().lower()
    meeting_id = request.args.get("meeting_id", "").strip()
    search = request.args.get("q", "").strip().lower()
    limit = min(500, max(1, int(request.args.get("limit", "150") or 150)))

    sql = (
        "SELECT id, meeting_id, user_id, event_type, level, message, meta_json, created_at "
        "FROM meeting_logs WHERE (user_id = ? OR user_id = 0)"
    )
    params = [user_id]
    if level in ("info", "success", "warning", "error"):
        sql += " AND level = ?"
        params.append(level)
    if event_type:
        sql += " AND LOWER(event_type) = ?"
        params.append(event_type)
    if meeting_id.isdigit():
        sql += " AND meeting_id = ?"
        params.append(int(meeting_id))
    if search:
        sql += " AND (LOWER(message) LIKE ? OR LOWER(event_type) LIKE ?)"
        like = f"%{search}%"
        params.extend([like, like])
    sql += f" ORDER BY created_at DESC LIMIT {limit}"

    rows = db.fetch_all(sql, params)
    return jsonify({"logs": rows})


@app.route("/api/logs/export")
def api_export_logs():
    user_id = _current_user_id()
    rows = db.fetch_all(
        "SELECT id, created_at, level, event_type, meeting_id, message "
        "FROM meeting_logs WHERE (user_id = ? OR user_id = 0) ORDER BY created_at DESC LIMIT 1000",
        (user_id,),
    )
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["ID", "Timestamp", "Level", "Event Type", "Meeting ID", "Message"])
    for r in rows:
        writer.writerow([r["id"], r["created_at"], r["level"], r["event_type"], r["meeting_id"] or "", r["message"]])
    return Response(
        buf.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="autoclone_meeting_logs.csv"'},
    )


# ─────────────────────────────────────────────
# Run
# ─────────────────────────────────────────────
if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000") or 5000)
    debug = os.environ.get("FLASK_DEBUG", "false").lower() in ("1", "true", "yes")
    print("=" * 60)
    print(f"AutoClone AI starting on http://127.0.0.1:{port}")
    print(f"Database: {db.DB_ENGINE.upper()} — {db.DB_STATUS_NOTE}")
    print("=" * 60)
    app.run(host="127.0.0.1", port=port, debug=debug)
