# AutoClone AI — Intelligent Meeting Assistant

Full-stack Flask meeting assistant with **Supabase PostgreSQL** support (plus automatic local **SQLite** fallback), Whisper transcription, intelligent NLP summaries, keyword-triggered Text-to-Speech responses, meeting history CRUD, and analytics/logs.

## Features
- 🎤 **Real-time speech recognition** (`/auto-join`) — browser Web Speech API with multi-speaker labeling, language selector, mute/unmute, auto-reconnect, and manual line entry fallback.
- 📝 **Automatic meeting transcription** — live draft auto-saving every 15 seconds + offline Whisper audio/video transcription.
- 📄 **AI-generated meeting summaries** — built-in offline extractive NLP summarizer (overview, topics, key points, decisions, action items) with optional Gemini/OpenAI enhancement via `.env`.
- 🔍 **Keyword detection & intelligent responses** (`/keywords`) — database-backed customizable trigger rules used in both live meetings and uploaded recordings, plus a live detector tester.
- 💾 **Automatic transcript & summary storage** — saved directly to **Supabase PostgreSQL** (via `DATABASE_URL`) or local `database.db` (SQLite fallback).
- 📂 **Meeting history management** (`/history`, `/ai-recorded`, `/uploaded-history`) — search, filter, rename, delete, play original recordings, toggle/add action items, and export TXT/MD/JSON.
- 🌐 **Web-based user interface** — responsive Bootstrap 5 dashboard with auth (`/login`, `/signup`) and live DB status indicator.
- 🔊 **Text-to-Speech (AI voice responses)** — browser SpeechSynthesis plus server-side `gTTS` MP3 endpoint (`/api/tts`).
- 📁 **Upload & process recorded audio** (`/upload`) — drag-and-drop upload for MP3, WAV, MP4, M4A, OGG, WEBM, FLAC, AAC with inline preview.
- 📊 **Meeting logs & analytics** (`/analytics`) — KPI dashboard, Chart.js visualizations, searchable logs, and CSV export.

## Connecting to Supabase PostgreSQL
1. Open your **Supabase Dashboard** → click **Connect** → copy the **Connection String** (Session Pooler or Transaction Pooler URI).
2. Open `.env` in this folder and paste it into `DATABASE_URL`:
   ```env
   DATABASE_URL=postgresql://postgres.YOUR_PROJECT_REF:YOUR_PASSWORD@aws-0-REGION.pooler.supabase.com:6543/postgres
   ```
   *(If your password contains special characters like `@`, `#`, `:`, URL-encode them first.)*
3. *(Optional)* Run `schema.sql` in **Supabase SQL Editor** — or skip this step because `app.py` automatically creates all tables and seeds default keywords on startup!
4. *(Optional)* Migrate any existing meetings/users from `database.db` into Supabase:
   ```powershell
   python migrate_sqlite_to_postgres.py
   ```

## Running the App
```powershell
pip install -r requirements.txt
python app.py
```
Then open **http://127.0.0.1:5000** in Chrome or Edge.

## Troubleshooting
- **Whisper shadowing warning:** If you see an error about `whisper` missing `load_model`, uninstall the unrelated Graphite package:
  ```powershell
  pip uninstall -y whisper
  pip install --force-reinstall openai-whisper
  ```
- **Check live health:** Open `http://127.0.0.1:5000/api/health` to verify active database engine, Supabase connectivity, ffmpeg, and Whisper status.
