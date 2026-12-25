"""
AI Engine for AutoClone AI.

Provides:
  - Extractive NLP meeting summarization (100% offline, zero extra downloads)
    with optional Gemini / OpenAI API enhancement when keys are set in .env
  - Smart action-item extraction (owner + due date + deduplication)
  - Decision and topic-keyword extraction
  - Database-backed keyword detection & intelligent response matching
  - Lazy-loaded Whisper audio/video transcription with bundled ffmpeg fix
  - Audio duration probing via ffmpeg
  - Server-side Text-to-Speech (MP3 bytes) via gTTS
"""

from __future__ import annotations

import io
import math
import os
import re
import subprocess
from collections import Counter
from typing import Optional

import requests

# ─── ffmpeg path setup (bundled via imageio-ffmpeg) ──────────────────────────
FFMPEG_EXE = None
try:
    import imageio_ffmpeg
    FFMPEG_EXE = imageio_ffmpeg.get_ffmpeg_exe()
    ffmpeg_dir = os.path.dirname(FFMPEG_EXE)
    if ffmpeg_dir not in os.environ.get("PATH", ""):
        os.environ["PATH"] = ffmpeg_dir + os.pathsep + os.environ.get("PATH", "")
except Exception as e:
    print(f"[AI] imageio-ffmpeg not available: {e}")

# ─── Stopwords for offline NLP summarization ─────────────────────────────────
STOPWORDS = {
    "a", "about", "above", "after", "again", "against", "all", "am", "an", "and",
    "any", "are", "aren't", "as", "at", "be", "because", "been", "before", "being",
    "below", "between", "both", "but", "by", "can", "can't", "cannot", "could",
    "couldn't", "did", "didn't", "do", "does", "doesn't", "doing", "don't", "down",
    "during", "each", "few", "for", "from", "further", "get", "got", "had", "hadn't",
    "has", "hasn't", "have", "haven't", "having", "he", "he'd", "he'll", "he's",
    "her", "here", "here's", "hers", "herself", "him", "himself", "his", "how",
    "how's", "i", "i'd", "i'll", "i'm", "i've", "if", "in", "into", "is", "isn't",
    "it", "it's", "its", "itself", "just", "let", "let's", "like", "ll", "me",
    "more", "most", "mustn't", "my", "myself", "no", "nor", "not", "of", "off",
    "ok", "okay", "on", "once", "only", "or", "other", "ought", "our", "ours",
    "ourselves", "out", "over", "own", "really", "right", "same", "shall", "she",
    "she'd", "she'll", "she's", "should", "shouldn't", "so", "some", "such", "than",
    "that", "that's", "the", "their", "theirs", "them", "themselves", "then",
    "there", "there's", "these", "they", "they'd", "they'll", "they're", "they've",
    "this", "those", "through", "to", "too", "um", "uh", "under", "until", "up",
    "very", "was", "wasn't", "we", "we'd", "we'll", "we're", "we've", "were",
    "weren't", "what", "what's", "when", "when's", "where", "where's", "which",
    "while", "who", "who's", "whom", "why", "why's", "will", "with", "won't",
    "would", "wouldn't", "yeah", "yes", "you", "you'd", "you'll", "you're", "you've",
    "your", "yours", "yourself", "yourselves", "speaker", "bot", "also", "going",
    "know", "think", "well", "much", "many", "thing", "things", "one", "two",
}

ACTION_PATTERNS = [
    r"(?:i will|i'll|i can|i am going to|i'm going to)\s+(.+)",
    r"(?:we need to|we should|we must|we will|we'll|let's|let us)\s+(.+)",
    r"(?:please|can you|could you|you should|you need to|make sure to|don't forget to)\s+(.+)",
    r"(?:action item|todo|to-do|task|follow.?up)[:\-]?\s*(.+)",
    r"(?:assign(?:ed)?|responsible|owner)[:\-]?\s*(.+)",
    r"(?:deadline|due date|by|before)[:\-]?\s*(.+)",
]

DECISION_PATTERNS = [
    r"\b(?:decided|decision|agreed|approved|confirmed|finalized|concluded|consensus)\b",
    r"\b(?:we will go with|let's go with|moving forward with)\b",
]

OWNER_IGNORE = {
    "I", "We", "You", "They", "He", "She", "It", "The", "This", "That", "Please",
    "Let", "Action", "Todo", "Task", "Make", "Can", "Could", "Follow", "Deadline",
    "Next", "Today", "Tomorrow", "Monday", "Tuesday", "Wednesday", "Thursday",
    "Friday", "Saturday", "Sunday", "Speaker", "Team", "Everyone", "Alright", "Okay",
}


# ─── Whisper Lazy Loader ─────────────────────────────────────────────────────
_whisper_model = None
_whisper_error: Optional[str] = None
_whisper_model_name = os.environ.get("WHISPER_MODEL", "base").strip() or "base"


def get_whisper_status() -> dict:
    return {
        "loaded": _whisper_model is not None,
        "model": _whisper_model_name,
        "ffmpeg_available": bool(FFMPEG_EXE),
        "error": _whisper_error,
    }


def _load_whisper():
    global _whisper_model, _whisper_error
    if _whisper_model is not None:
        return _whisper_model
    try:
        import whisper as openai_whisper
        if not hasattr(openai_whisper, "load_model"):
            raise RuntimeError(
                "Wrong 'whisper' package shadowed 'openai-whisper'. "
                "Run: pip uninstall -y whisper && pip install --force-reinstall openai-whisper"
            )
        print(f"[AI] Loading Whisper model '{_whisper_model_name}'...")
        _whisper_model = openai_whisper.load_model(_whisper_model_name)
        _whisper_error = None
        print("[AI] Whisper ready.")
        return _whisper_model
    except Exception as e:
        _whisper_error = str(e)
        raise RuntimeError(f"Whisper could not be loaded: {e}")


def _get_openai_key() -> str:
    for name in ("OPENAI_API_KEY", "openai_api", "OPENAI_KEY"):
        val = os.environ.get(name)
        if val and val.strip():
            return val.strip().strip('"').strip("'")
    lower_map = {k.lower(): v for k, v in os.environ.items() if v and v.strip()}
    for name in ("openai_api_key", "openai_api", "openai_key"):
        if name in lower_map:
            return lower_map[name].strip().strip('"').strip("'")
    return ""


def _try_openai_whisper_api(filepath: str, language: Optional[str] = None) -> Optional[dict]:
    api_key = _get_openai_key()
    if not api_key:
        return None
    data = {"model": "whisper-1"}
    if language and language.strip().lower() not in ("auto", ""):
        data["language"] = language.strip().lower().split("-")[0]
    with open(filepath, "rb") as f:
        res = requests.post(
            "https://api.openai.com/v1/audio/transcriptions",
            headers={"Authorization": f"Bearer {api_key}"},
            data=data,
            files={"file": (os.path.basename(filepath), f)},
            timeout=120,
        )
    if not res.ok:
        raise RuntimeError(f"OpenAI Whisper API error ({res.status_code}): {res.text[:200]}")
    text = (res.json().get("text") or "").strip()
    duration_sec = probe_audio_duration(filepath)
    return {
        "text": text,
        "language": language or "en",
        "duration_seconds": duration_sec,
        "duration": format_duration(duration_sec),
        "segments_count": 0,
    }


def transcribe_audio_file(filepath: str, language: Optional[str] = None) -> dict:
    """Transcribe an audio/video file using local Whisper, or OpenAI Whisper API if on Vercel."""
    try:
        model = _load_whisper()
    except RuntimeError as local_err:
        cloud_res = _try_openai_whisper_api(filepath, language=language)
        if cloud_res is not None:
            return cloud_res
        raise RuntimeError(
            f"{local_err}. On Vercel (250 MB limit), set OPENAI_API_KEY in Environment Variables for cloud audio transcription, "
            "or use Live Meeting (/auto-join) which works in-browser."
        )
    kwargs = {"fp16": False}
    if language and language.strip().lower() not in ("auto", ""):
        kwargs["language"] = language.strip().lower().split("-")[0]
    result = model.transcribe(filepath, **kwargs)
    text = (result.get("text") or "").strip()
    segments = result.get("segments") or []
    duration_sec = 0
    if segments:
        duration_sec = int(round(segments[-1].get("end", 0) or 0))
    if duration_sec == 0:
        duration_sec = probe_audio_duration(filepath)
    return {
        "text": text,
        "language": result.get("language") or (language or "en"),
        "duration_seconds": duration_sec,
        "duration": format_duration(duration_sec),
        "segments_count": len(segments),
    }


def probe_audio_duration(filepath: str) -> int:
    """Return audio duration in seconds using ffmpeg stderr output."""
    if not FFMPEG_EXE or not os.path.exists(filepath):
        return 0
    try:
        proc = subprocess.run(
            [FFMPEG_EXE, "-i", filepath],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=15,
        )
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr or "")
        if m:
            hrs, mins, secs = int(m.group(1)), int(m.group(2)), float(m.group(3))
            return int(round(hrs * 3600 + mins * 60 + secs))
    except Exception:
        pass
    return 0


def format_duration(seconds: int) -> str:
    seconds = max(0, int(seconds or 0))
    hrs = seconds // 3600
    mins = (seconds % 3600) // 60
    secs = seconds % 60
    if hrs > 0:
        return f"{hrs:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def parse_duration_to_seconds(duration_str: str) -> int:
    if not duration_str:
        return 0
    parts = [p for p in str(duration_str).strip().split(":") if p.isdigit()]
    if len(parts) == 2:
        return int(parts[0]) * 60 + int(parts[1])
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
    return 0


# ─── Text Splitting & Helpers ────────────────────────────────────────────────
def split_sentences(text: str) -> list[str]:
    if not text:
        return []
    # Split on newlines and sentence-ending punctuation
    chunks = []
    for line in re.split(r"[\r\n]+", text):
        line = line.strip()
        if not line:
            continue
        parts = re.split(r"(?<=[.!?])\s+", line)
        for p in parts:
            p = p.strip()
            if p:
                chunks.append(p)
    return chunks


def count_speakers(transcript: str) -> int:
    speakers = set()
    for line in (transcript or "").splitlines():
        m = re.match(r"^([A-Za-z][A-Za-z0-9 _\-]{0,28}):\s+", line.strip())
        if m:
            name = m.group(1).strip()
            if name.lower() not in ("bot", "ai", "summary", "note", "http", "https"):
                speakers.add(name)
    return len(speakers) if speakers else (1 if (transcript or "").strip() else 0)


# ─── Keyword Detection ───────────────────────────────────────────────────────
def detect_keywords(transcript_text: str, rules: list[dict]) -> dict:
    """
    Match active keyword rules against a transcript.
    Returns {"counts": {kw: count}, "matches": [{keyword, response, category, count}]}.
    """
    text_lower = (transcript_text or "").lower()
    counts = {}
    matches = []
    for r in rules or []:
        if not r.get("is_active", 1):
            continue
        kw = (r.get("keyword") or "").strip().lower()
        if not kw:
            continue
        pattern = r"\b" + re.escape(kw) + r"\b"
        found = re.findall(pattern, text_lower)
        if found:
            c = len(found)
            counts[kw] = c
            matches.append({
                "keyword": kw,
                "response": r.get("response", ""),
                "category": r.get("category", "general"),
                "count": c,
            })
    matches.sort(key=lambda x: x["count"], reverse=True)
    return {"counts": counts, "matches": matches}


def extract_top_topics(transcript_text: str, top_n: int = 6) -> list[str]:
    words = re.findall(r"\b[a-zA-Z]{3,}\b", (transcript_text or "").lower())
    filtered = [w for w in words if w not in STOPWORDS]
    counts = Counter(filtered)
    return [w for w, _ in counts.most_common(top_n)]


# ─── Action Item & Decision Extraction ───────────────────────────────────────
def extract_actions(transcript_text: str) -> list[dict]:
    actions = []
    seen = set()
    for sentence in split_sentences(transcript_text):
        clean = re.sub(r"^[A-Za-z][A-Za-z0-9 _\-]{0,24}:\s*", "", sentence).strip()
        if len(clean) < 8:
            continue
        lower = clean.lower()
        for pattern in ACTION_PATTERNS:
            if re.search(pattern, lower):
                # Infer owner from explicit "assign to X" or capitalized name
                owner = "Team"
                assign_match = re.search(r"\bassign(?:ed)?\s+.+?\s+to\s+([A-Z][a-z]+)\b", clean)
                if assign_match and assign_match.group(1) not in OWNER_IGNORE:
                    owner = assign_match.group(1)
                else:
                    # Check speaker prefix first
                    sp_match = re.match(r"^([A-Za-z][A-Za-z0-9 _\-]{0,20}):", sentence)
                    if sp_match and sp_match.group(1).strip() not in ("Speaker", "Bot", "AI"):
                        owner = sp_match.group(1).strip()
                    else:
                        for name in re.findall(r"\b([A-Z][a-z]{2,15})\b", clean):
                            if name not in OWNER_IGNORE:
                                owner = name
                                break

                due_match = re.search(
                    r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
                    r"today|tomorrow|tonight|next week|next month|eod|end of day|end of week|"
                    r"\d{1,2}[\/\-]\d{1,2}(?:[\/\-]\d{2,4})?)\b",
                    lower,
                )
                due = due_match.group(1).title() if due_match else None
                key = clean[:60].lower()
                if key not in seen:
                    seen.add(key)
                    actions.append({"task": clean[:240], "owner": owner, "due_date": due})
                break
    return actions[:15]


def extract_decisions(transcript_text: str) -> list[str]:
    decisions = []
    seen = set()
    for sentence in split_sentences(transcript_text):
        clean = re.sub(r"^[A-Za-z][A-Za-z0-9 _\-]{0,24}:\s*", "", sentence).strip()
        if len(clean) < 10:
            continue
        if any(re.search(p, clean.lower()) for p in DECISION_PATTERNS):
            key = clean[:60].lower()
            if key not in seen:
                seen.add(key)
                decisions.append(clean[:220])
    return decisions[:8]


# ─── Optional External LLM Summary ───────────────────────────────────────────
def _try_gemini_summary(transcript_text: str) -> Optional[str]:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={api_key}"
        prompt = (
            "Summarize this meeting transcript concisely with these plain-text sections:\n"
            "OVERVIEW:\nKEY POINTS:\nDECISIONS:\nNEXT STEPS:\n\n"
            f"TRANSCRIPT:\n{transcript_text[:12000]}"
        )
        res = requests.post(
            url,
            json={"contents": [{"parts": [{"text": prompt}]}]},
            timeout=20,
        )
        if res.ok:
            data = res.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
            if text:
                return text
    except Exception as e:
        print(f"[AI] Gemini summary fallback: {e}")
    return None


def _try_openai_summary(transcript_text: str) -> Optional[str]:
    api_key = _get_openai_key()
    if not api_key:
        return None
    try:
        res = requests.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": "gpt-4o-mini",
                "messages": [
                    {"role": "system", "content": "You are an expert meeting assistant. Produce a structured plain-text summary with OVERVIEW, KEY POINTS, DECISIONS, and NEXT STEPS."},
                    {"role": "user", "content": transcript_text[:12000]},
                ],
                "temperature": 0.3,
            },
            timeout=20,
        )
        if res.ok:
            data = res.json()
            text = data["choices"][0]["message"]["content"].strip()
            if text:
                return text
    except Exception as e:
        print(f"[AI] OpenAI summary fallback: {e}")
    return None


# ─── Smart Offline Extractive Summary ────────────────────────────────────────
def generate_summary(
    transcript_text: str,
    *,
    actions: Optional[list[dict]] = None,
    keywords: Optional[dict] = None,
    duration: str = "",
) -> str:
    text = (transcript_text or "").strip()
    if len(text) < 25:
        return "Not enough spoken content to generate a meaningful summary."

    # Optional cloud LLM enhancement
    llm_summary = _try_gemini_summary(text) or _try_openai_summary(text)
    if llm_summary:
        return llm_summary

    sentences = split_sentences(text)
    word_count = len(text.split())
    speaker_count = count_speakers(text)
    if actions is None:
        actions = extract_actions(text)
    decisions = extract_decisions(text)
    topics = extract_top_topics(text, top_n=6)

    # Term frequency scoring for extractive sentence ranking
    all_words = [w for w in re.findall(r"\b[a-zA-Z]{3,}\b", text.lower()) if w not in STOPWORDS]
    tf = Counter(all_words)
    max_tf = max(tf.values()) if tf else 1

    scored = []
    for idx, sent in enumerate(sentences):
        clean = re.sub(r"^[A-Za-z][A-Za-z0-9 _\-]{0,24}:\s*", "", sent).strip()
        words = [w for w in re.findall(r"\b[a-zA-Z]{3,}\b", clean.lower()) if w not in STOPWORDS]
        if len(words) < 3:
            continue
        score = sum((tf[w] / max_tf) for w in words) / math.sqrt(len(words))
        # Slightly boost opening & closing sentences and sentences with action/decision cues
        if idx == 0:
            score *= 1.15
        if idx == len(sentences) - 1:
            score *= 1.08
        if any(re.search(p, clean.lower()) for p in DECISION_PATTERNS):
            score *= 1.25
        scored.append((score, idx, clean))

    scored.sort(key=lambda x: x[0], reverse=True)
    top_count = min(5, max(2, len(sentences) // 3))
    top_picks = sorted(scored[:top_count], key=lambda x: x[1])
    key_points = [p[2][:220] for p in top_picks] if top_picks else sentences[:3]

    # Build structured readable summary
    lines = []
    lines.append("OVERVIEW")
    lines.append("-" * 40)
    overview_bits = [f"Captured ~{word_count} words across {len(sentences)} segments"]
    if speaker_count:
        overview_bits.append(f"{speaker_count} speaker(s)")
    if duration:
        overview_bits.append(f"duration {duration}")
    lines.append(", ".join(overview_bits) + ".")
    if topics:
        lines.append("Main Topics: " + ", ".join(topics))

    if keywords:
        lines.append("Triggered Keywords: " + ", ".join(f"{k} (x{v})" for k, v in list(keywords.items())[:10]))

    lines.append("")
    lines.append("KEY POINTS")
    lines.append("-" * 40)
    for kp in key_points:
        lines.append(f"• {kp}")

    if decisions:
        lines.append("")
        lines.append("DECISIONS")
        lines.append("-" * 40)
        for d in decisions:
            lines.append(f"• {d}")

    if actions:
        lines.append("")
        lines.append(f"ACTION ITEMS ({len(actions)})")
        lines.append("-" * 40)
        for i, a in enumerate(actions, 1):
            extra = []
            if a.get("owner"):
                extra.append(f"Owner: {a['owner']}")
            if a.get("due_date"):
                extra.append(f"Due: {a['due_date']}")
            suffix = f" [{', '.join(extra)}]" if extra else ""
            lines.append(f"{i}. {a['task']}{suffix}")

    return "\n".join(lines)


# ─── Server-side Text-to-Speech (gTTS) ───────────────────────────────────────
def synthesize_speech_mp3(text: str, lang: str = "en") -> bytes:
    """Convert text to MP3 bytes using gTTS."""
    from gtts import gTTS

    clean_text = (text or "").strip()
    if not clean_text:
        raise ValueError("Text for speech synthesis is empty.")
    # Limit size to keep response fast
    clean_text = clean_text[:2500]
    short_lang = (lang or "en").strip().lower().split("-")[0]
    if short_lang not in ("en", "hi", "te", "ta", "fr", "es", "de", "pt", "ja"):
        short_lang = "en"

    buf = io.BytesIO()
    tts = gTTS(text=clean_text, lang=short_lang)
    tts.write_to_fp(buf)
    buf.seek(0)
    return buf.read()
