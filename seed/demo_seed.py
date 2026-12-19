"""Demo data for UI exploration ONLY. Writes to a separate SQLite file (data/demo.db), never to production.

    python seed/demo_seed.py            -> creates data/demo.db
    set STUDIO_DEMO=1 & set DATABASE_URL=sqlite:///data/demo.db & python -m studio

Demo channels are flagged is_demo=1 and shown as "Demo": they cannot sync or upload to YouTube.
Refuses to run against a PostgreSQL DATABASE_URL.
"""
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from studio.db import Database, new_id, now  # noqa: E402

if os.environ.get("DATABASE_URL", "").startswith("postgres"):
    sys.exit("Từ chối: seed demo không được chạy trên PostgreSQL/production.")

db_path = ROOT / "data" / "demo.db"
db_path.parent.mkdir(exist_ok=True)
if db_path.exists():
    db_path.unlink()
d = Database("sqlite:///" + str(db_path))
d.migrate()
db = d.connect()
chans = {k: new_id() for k in ("m", "h", "k")}
names = {"m": "Demo · Machines", "h": "Demo · History", "k": "Demo · Kids Science"}
for k, cid in chans.items():
    db.run("INSERT INTO youtube_channels(id, title, managed, is_demo, created_at, updated_at) VALUES (?,?,1,1,?,?)", (cid, names[k], now(), now()))
base = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
rows = [("m", "Hydraulic systems explained", "short", "idea", 1), ("m", "Inside a diesel engine", "long", "script", 3),
        ("h", "The lost city of Atlantis", "short", "production", 2), ("h", "The forgotten kingdom", "long", "review", 5),
        ("k", "Why cats land on their feet", "short", "approved", 4), ("k", "How rainbows form", "short", "planned", 6),
        ("m", "Telescopic cylinder", "short", "planned", 7), ("h", "Samurai's last escape", "long", "failed", 9)]
for ch, title, typ, st, off in rows:
    t = (base + timedelta(days=off)).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.run("INSERT INTO videos(id, channel_id, title, content_type, production_status, scheduled_at, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
           (new_id(), chans[ch], title, typ, st, t, now(), now()))
print("Đã tạo", db_path)
