"""Tiny DB layer: PostgreSQL (Supabase, production) or SQLite (local dev / tests).

All SQL in the app uses `?` placeholders and ISO-string timestamps, so one code path serves both.
"""
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIGRATIONS = ROOT / "migrations"


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_id() -> str:
    return str(uuid.uuid4())


class DB:
    def __init__(self, conn, postgres: bool):
        self.conn, self.pg = conn, postgres

    def _sql(self, sql: str) -> str:
        # psycopg treats a literal '%' in SQL text as a placeholder marker, so escape it
        # (e.g. LIKE 'agent:%') before turning '?' placeholders into '%s'.
        return sql.replace("%", "%%").replace("?", "%s") if self.pg else sql

    def execute(self, sql: str, params=()):
        cur = self.conn.cursor()
        cur.execute(self._sql(sql), tuple(params))
        return cur

    def all(self, sql: str, params=()) -> list[dict]:
        cur = self.execute(sql, params)
        if cur.description is None:
            return []
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]

    def one(self, sql: str, params=()):
        rows = self.all(sql, params)
        return rows[0] if rows else None

    def run(self, sql: str, params=()) -> int:
        return self.execute(sql, params).rowcount

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass


class Database:
    def __init__(self, url: str):
        self.url = url
        self.pg = url.startswith(("postgres://", "postgresql://"))
        self._mem_lock = threading.Lock()
        self._keep = None
        if not self.pg:
            self.path = url.replace("sqlite:///", "", 1)
            if self.path != ":memory:":
                Path(self.path).parent.mkdir(parents=True, exist_ok=True)

    def connect(self) -> DB:
        if self.pg:
            import psycopg  # imported lazily so local/test use needs no driver

            # prepare_threshold=None: compatible with Supabase's PgBouncer pooler
            conn = psycopg.connect(self.url, autocommit=True, prepare_threshold=None, connect_timeout=15)
            return DB(conn, True)
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
        conn.execute("PRAGMA foreign_keys=ON")
        if self.path != ":memory:":
            conn.execute("PRAGMA journal_mode=WAL")
        return DB(conn, False)

    def migrate(self) -> list[str]:
        db = self.connect()
        applied = []
        try:
            db.run("CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY, applied_at TEXT NOT NULL)")
            done = {r["name"] for r in db.all("SELECT name FROM schema_migrations")}
            for f in sorted(MIGRATIONS.glob("*.sql")):
                if f.name in done:
                    continue
                if f.name.endswith(".pg.sql") and not self.pg:
                    continue
                sql = f.read_text(encoding="utf-8")
                if not self.pg:
                    sql = sql.replace("BIGSERIAL PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT")
                for stmt in [s.strip() for s in re.split(r";\s*(?:\n|$)", sql) if s.strip()]:
                    if all(l.strip().startswith("--") or not l.strip() for l in stmt.splitlines()):
                        continue
                    db.run(stmt)
                db.run("INSERT INTO schema_migrations(name, applied_at) VALUES (?, ?)", (f.name, now()))
                applied.append(f.name)
            if not db.one("SELECT id FROM users WHERE id = 1"):
                db.run("INSERT INTO users(id, display_name, created_at) VALUES (1, 'Owner', ?)", (now(),))
        finally:
            db.close()
        return applied
