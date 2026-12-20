-- ============================================================================
-- AutoClone AI — Supabase / PostgreSQL Schema (with Row Level Security)
-- Run this in Supabase Dashboard -> SQL Editor (also applied via Supabase MCP)
-- ============================================================================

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

-- Security: Enable Row Level Security on all public tables so they are NOT
-- exposed via the public PostgREST Data API (anon/authenticated roles).
-- AutoClone AI's Flask backend connects directly via PostgreSQL DATABASE_URL.
ALTER TABLE public.users ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.meetings ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.action_items ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.keyword_rules ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.keyword_hits ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.meeting_logs ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE public.users, public.meetings, public.action_items, public.keyword_rules, public.keyword_hits, public.meeting_logs FROM anon, authenticated;
