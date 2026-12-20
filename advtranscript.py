"""
AutoClone AI — Standalone Console Meeting Assistant (CLI companion).

Uses the shared db.py and ai_engine.py modules so CLI meetings, summaries,
action items, keywords, and logs are saved straight into the same database
(Supabase PostgreSQL or SQLite fallback) as the web application.

Optional desktop audio dependencies (only needed for CLI mic capture):
    pip install SpeechRecognition pyaudio playsound==1.2.2
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime

from colorama import Fore, init

import ai_engine
import db

init(autoreset=True)
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
TRANSCRIPT_FILE = os.path.join(SCRIPT_DIR, "meeting_transcript.txt")
SUMMARY_FILE = os.path.join(SCRIPT_DIR, "meeting_summary.txt")


def speak(text: str):
    """Speak text aloud using gTTS + playsound if available."""
    print(Fore.GREEN + f"🤖 AI: {text}")
    try:
        mp3_bytes = ai_engine.synthesize_speech_mp3(text)
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
            tmp.write(mp3_bytes)
            tmp_path = tmp.name
        try:
            from playsound import playsound
            playsound(tmp_path)
        except Exception:
            pass
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
    except Exception as e:
        print(Fore.RED + f"⚠️ Speech synthesis skipped: {e}")


def get_keyword_rules() -> list[dict]:
    return db.fetch_all("SELECT * FROM keyword_rules WHERE is_active = 1")


def respond_if_keyword(text: str, rules: list[dict]):
    result = ai_engine.detect_keywords(text, rules)
    if result["matches"]:
        top = result["matches"][0]
        speak(top["response"])
        return top
    return None


def main():
    db.init_db()
    rules = get_keyword_rules()

    try:
        import speech_recognition as sr
    except ImportError:
        print(Fore.YELLOW + "⚠️ 'SpeechRecognition' is not installed for CLI mic capture.")
        print(Fore.CYAN + "💡 Tip: Use the Web UI (run: python app.py -> http://127.0.0.1:5000/auto-join)")
        print(Fore.CYAN + "   OR install desktop mic deps: pip install SpeechRecognition pyaudio playsound==1.2.2")
        return

    recognizer = sr.Recognizer()
    recognizer.dynamic_energy_threshold = True
    recognizer.energy_threshold = 400
    recognizer.pause_threshold = 0.8

    mic = sr.Microphone()
    transcript_lines = []
    started = datetime.now()
    title = f"CLI Meeting – {started.strftime('%Y-%m-%d %H:%M')}"

    speak("Hello! I'm AutoClone AI and I'm ready to listen to your meeting.")
    db.log_event("cli_meeting_started", f"Started CLI meeting: {title}", level="info")

    while True:
        try:
            with mic as source:
                print(Fore.YELLOW + "🎤 Listening...")
                recognizer.adjust_for_ambient_noise(source, duration=0.8)
                audio = recognizer.listen(source, timeout=5, phrase_time_limit=10)

            try:
                text = recognizer.recognize_google(audio)
            except Exception:
                with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
                    tmp.write(audio.get_wav_data())
                    wav_path = tmp.name
                try:
                    text = ai_engine.transcribe_audio_file(wav_path)["text"]
                finally:
                    if os.path.exists(wav_path):
                        os.remove(wav_path)

            text = (text or "").strip()
            if not text:
                continue

            print(Fore.WHITE + f"🗣️ You said: {text}")
            transcript_lines.append(f"Speaker: {text}")
            with open(TRANSCRIPT_FILE, "a", encoding="utf-8") as f:
                f.write(text + "\n")

            if "stop meeting" in text.lower():
                speak("Alright, stopping the meeting and saving your summary to the database.")
                break

            respond_if_keyword(text, rules)

        except sr.WaitTimeoutError:
            print(Fore.LIGHTBLACK_EX + "⌛ Listening...")
        except KeyboardInterrupt:
            print(Fore.RED + "\n🏁 Meeting stopped manually.")
            break

    full_transcript = "\n".join(transcript_lines)
    if not full_transcript:
        print(Fore.YELLOW + "No speech recorded.")
        return

    elapsed_sec = int((datetime.now() - started).total_seconds())
    duration_str = ai_engine.format_duration(elapsed_sec)
    kw_result = ai_engine.detect_keywords(full_transcript, rules)
    actions = ai_engine.extract_actions(full_transcript)
    summary = ai_engine.generate_summary(
        full_transcript,
        actions=actions,
        keywords=kw_result["counts"],
        duration=duration_str,
    )

    print(Fore.GREEN + "\n" + summary)
    with open(SUMMARY_FILE, "w", encoding="utf-8") as f:
        f.write(summary)

    # Save directly to database (Supabase PostgreSQL or SQLite)
    meeting_id = db.insert_returning_id(
        """
        INSERT INTO meetings
            (user_id, title, source, duration, duration_seconds, transcript, summary,
             word_count, speaker_count, keywords_json, status, created_at, updated_at)
        VALUES (?, ?, 'live', ?, ?, ?, ?, ?, ?, ?, 'completed', ?, ?)
        """,
        (
            0, title, duration_str, elapsed_sec, full_transcript, summary,
            len(full_transcript.split()), 1, json.dumps(kw_result["counts"]),
            db.utc_now_str(), db.utc_now_str(),
        ),
    )
    for a in actions:
        db.execute(
            "INSERT INTO action_items (meeting_id, task, owner, due_date, status, created_at) VALUES (?, ?, ?, ?, 'pending', ?)",
            (meeting_id, a["task"], a["owner"], a["due_date"], db.utc_now_str()),
        )
    for kw, cnt in kw_result["counts"].items():
        db.execute(
            "INSERT INTO keyword_hits (meeting_id, keyword, count, created_at) VALUES (?, ?, ?, ?)",
            (meeting_id, kw, cnt, db.utc_now_str()),
        )
    db.log_event(
        "cli_meeting_saved",
        f"CLI meeting #{meeting_id} saved ({len(full_transcript.split())} words, {len(actions)} actions).",
        level="success",
        meeting_id=meeting_id,
    )

    speak("Meeting summary has been generated and saved to the database.")
    print(Fore.CYAN + f"✅ Saved Meeting #{meeting_id} to {db.DB_ENGINE.upper()} database!")


if __name__ == "__main__":
    main()
