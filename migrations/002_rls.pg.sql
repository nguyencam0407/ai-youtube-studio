-- Supabase exposes every table in `public` through its REST API (PostgREST) using the public anon key.
-- This app NEVER uses that path: only the backend talks to Postgres with the server-side connection string.
-- Enabling RLS with NO policies denies all anon/authenticated access, protecting the encrypted OAuth tokens.
-- (Applied on PostgreSQL only; skipped on SQLite.)
ALTER TABLE users               ENABLE ROW LEVEL SECURITY;
ALTER TABLE google_accounts     ENABLE ROW LEVEL SECURITY;
ALTER TABLE oauth_tokens        ENABLE ROW LEVEL SECURITY;
ALTER TABLE youtube_channels    ENABLE ROW LEVEL SECURITY;
ALTER TABLE videos              ENABLE ROW LEVEL SECURITY;
ALTER TABLE publishing_schedules ENABLE ROW LEVEL SECURITY;
ALTER TABLE claude_tasks        ENABLE ROW LEVEL SECURITY;
ALTER TABLE sync_logs           ENABLE ROW LEVEL SECURITY;
ALTER TABLE analytics_snapshots ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_log           ENABLE ROW LEVEL SECURITY;
ALTER TABLE meta                ENABLE ROW LEVEL SECURITY;
