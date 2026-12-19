-- AI YouTube Studio - schema v1. Target: Supabase (PostgreSQL). Also runs on SQLite for tests/local dev
-- (db.py rewrites BIGSERIAL PRIMARY KEY -> INTEGER PRIMARY KEY AUTOINCREMENT).
-- Timestamps are ISO-8601 UTC strings: YYYY-MM-DDTHH:MM:SSZ

CREATE TABLE users (
  id           INTEGER PRIMARY KEY,
  display_name TEXT NOT NULL,
  created_at   TEXT NOT NULL
);

-- A Google identity (login). NOT a YouTube channel: one account may grant access to a channel.
CREATE TABLE google_accounts (
  id         TEXT PRIMARY KEY,
  user_id    INTEGER NOT NULL REFERENCES users(id),
  google_sub TEXT NOT NULL UNIQUE,
  email      TEXT,
  status     TEXT NOT NULL DEFAULT 'connected'
             CHECK (status IN ('connected','needs_reauth','revoked')),
  scopes     TEXT,
  last_error TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

-- Tokens are stored ENCRYPTED (Fernet) and never returned by any API.
CREATE TABLE oauth_tokens (
  google_account_id  TEXT PRIMARY KEY REFERENCES google_accounts(id) ON DELETE CASCADE,
  refresh_token_enc  TEXT,
  access_token_enc   TEXT,
  access_expires_at  TEXT,
  updated_at         TEXT NOT NULL
);

-- A YouTube channel. youtube_channel_id is the stable identity (never the e-mail).
-- managed=0: discovered through OAuth but not yet chosen by the user.
-- google_account_id NULL + youtube_channel_id NULL: local planning channel, "not connected".
CREATE TABLE youtube_channels (
  id                 TEXT PRIMARY KEY,
  google_account_id  TEXT REFERENCES google_accounts(id) ON DELETE SET NULL,
  youtube_channel_id TEXT UNIQUE,
  title              TEXT NOT NULL,
  handle             TEXT,
  thumbnail_url      TEXT,
  uploads_playlist_id TEXT,
  subscriber_count   INTEGER,
  view_count         INTEGER,
  video_count        INTEGER,
  managed            INTEGER NOT NULL DEFAULT 1,
  is_demo            INTEGER NOT NULL DEFAULT 0,
  sync_status        TEXT NOT NULL DEFAULT 'never'
                     CHECK (sync_status IN ('never','ok','error','quota','needs_reauth')),
  last_synced_at     TEXT,
  last_analytics_at  TEXT,
  last_error         TEXT,
  created_at         TEXT NOT NULL,
  updated_at         TEXT NOT NULL
);

CREATE TABLE videos (
  id                TEXT PRIMARY KEY,
  channel_id        TEXT NOT NULL REFERENCES youtube_channels(id) ON DELETE CASCADE,
  title             TEXT NOT NULL,
  description       TEXT NOT NULL DEFAULT '',
  tags              TEXT NOT NULL DEFAULT '[]',        -- JSON array
  content_type      TEXT NOT NULL CHECK (content_type IN ('short','long')),
  thumbnail_url     TEXT,
  production_status TEXT NOT NULL DEFAULT 'idea'
                    CHECK (production_status IN ('idea','script','production','review','approved',
                                                 'planned','scheduled','published','failed')),
  -- raw state reported by YouTube (private/unlisted/public/processing/...); NULL = not uploaded
  youtube_status    TEXT,
  youtube_video_id  TEXT UNIQUE,
  youtube_publish_at TEXT,                              -- publishAt as confirmed by YouTube
  scheduled_at      TEXT,                               -- internal target publish time
  published_at      TEXT,                               -- confirmed by YouTube
  script            TEXT NOT NULL DEFAULT '',
  notes             TEXT NOT NULL DEFAULT '',
  video_file_path   TEXT,
  thumbnail_path    TEXT,
  made_for_kids     INTEGER NOT NULL DEFAULT 0,
  upload_state      TEXT NOT NULL DEFAULT 'idle'
                    CHECK (upload_state IN ('idle','uploading','processing','done','failed')),
  upload_progress   INTEGER NOT NULL DEFAULT 0,
  view_count        INTEGER,
  like_count        INTEGER,
  comment_count     INTEGER,
  last_youtube_sync_at TEXT,
  last_error        TEXT,
  created_at        TEXT NOT NULL,
  updated_at        TEXT NOT NULL
);
CREATE INDEX idx_videos_channel   ON videos(channel_id);
CREATE INDEX idx_videos_status    ON videos(production_status);
CREATE INDEX idx_videos_scheduled ON videos(scheduled_at);

-- History of schedule decisions for a video.
CREATE TABLE publishing_schedules (
  id                 BIGSERIAL PRIMARY KEY,
  video_id           TEXT NOT NULL REFERENCES videos(id) ON DELETE CASCADE,
  planned_at         TEXT NOT NULL,
  youtube_publish_at TEXT,
  state              TEXT NOT NULL CHECK (state IN ('planned','scheduled','published','cancelled')),
  created_at         TEXT NOT NULL
);
CREATE INDEX idx_sched_video ON publishing_schedules(video_id);

CREATE TABLE claude_tasks (
  id              TEXT PRIMARY KEY,
  idempotency_key TEXT NOT NULL UNIQUE,
  kind            TEXT NOT NULL CHECK (kind IN ('idea','script','produce','render','thumbnail',
                                                'metadata','upload_request','schedule_request','other')),
  status          TEXT NOT NULL DEFAULT 'queued'
                  CHECK (status IN ('queued','running','awaiting_approval','done','failed','cancelled')),
  title           TEXT NOT NULL,
  channel_id      TEXT REFERENCES youtube_channels(id) ON DELETE SET NULL,
  video_id        TEXT REFERENCES videos(id) ON DELETE SET NULL,
  agent_name      TEXT,
  progress        INTEGER NOT NULL DEFAULT 0,
  message         TEXT,
  payload_json    TEXT NOT NULL DEFAULT '{}',
  result_json     TEXT,
  error           TEXT,
  started_at      TEXT,
  finished_at     TEXT,
  created_at      TEXT NOT NULL,
  updated_at      TEXT NOT NULL
);
CREATE INDEX idx_tasks_status ON claude_tasks(status);

CREATE TABLE sync_logs (
  id          BIGSERIAL PRIMARY KEY,
  channel_id  TEXT REFERENCES youtube_channels(id) ON DELETE SET NULL,
  kind        TEXT NOT NULL,           -- channel | videos | analytics | upload | schedule | oauth
  status      TEXT NOT NULL CHECK (status IN ('ok','error','quota','needs_reauth')),
  items       INTEGER NOT NULL DEFAULT 0,
  detail      TEXT,
  started_at  TEXT NOT NULL,
  finished_at TEXT
);

CREATE TABLE analytics_snapshots (
  id                 BIGSERIAL PRIMARY KEY,
  channel_id         TEXT NOT NULL REFERENCES youtube_channels(id) ON DELETE CASCADE,
  day                TEXT NOT NULL,                  -- YYYY-MM-DD (YouTube Analytics day)
  views              INTEGER NOT NULL DEFAULT 0,
  minutes_watched    INTEGER NOT NULL DEFAULT 0,
  subscribers_gained INTEGER NOT NULL DEFAULT 0,
  subscribers_lost   INTEGER NOT NULL DEFAULT 0,
  fetched_at         TEXT NOT NULL,
  UNIQUE (channel_id, day)
);

CREATE TABLE audit_log (
  id     BIGSERIAL PRIMARY KEY,
  ts     TEXT NOT NULL,
  actor  TEXT NOT NULL,      -- ui | agent:<name> | system
  action TEXT NOT NULL,
  target TEXT,
  detail TEXT
);

CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);


