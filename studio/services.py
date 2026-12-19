"""Business logic. The backend is the single source of truth; the UI and Claude only call this."""
import json
import queue
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .db import Database, new_id, now
from .security import TokenCipher, pkce_pair
from .youtube import Google

VIDEO_STATUSES = ("idea", "script", "production", "review", "approved", "planned", "scheduled", "published", "failed")
YT_CONFIRMED = ("scheduled", "published")  # only set from YouTube API responses
AGENT_STATUSES = ("idea", "script", "production", "review", "failed")  # approval is human-only
CONTENT_TYPES = ("short", "long")
TASK_KINDS = ("idea", "script", "produce", "render", "thumbnail", "metadata", "upload_request", "schedule_request", "other")
TASK_STATUSES = ("queued", "running", "awaiting_approval", "done", "failed", "cancelled")
TERMINAL = ("done", "failed", "cancelled")


class ValidationError(Exception):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.message, self.field = message, field


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


class Bus:
    """Server-Sent-Events fan-out."""

    def __init__(self):
        self._subs, self._lock = set(), threading.Lock()

    def subscribe(self):
        q = queue.Queue(maxsize=200)
        with self._lock:
            self._subs.add(q)
        return q

    def unsubscribe(self, q):
        with self._lock:
            self._subs.discard(q)

    def publish(self, type_, data=None):
        msg = {"type": type_, "data": data or {}, "ts": now()}
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(msg)
            except queue.Full:
                pass


def norm_ts(value, field):
    if value in (None, ""):
        return None
    try:
        d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise ValidationError("Thời gian không hợp lệ (cần ISO-8601)", field)
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _s(data, key, maxlen, required=False, default=None):
    v = data.get(key, default)
    if v is None:
        if required:
            raise ValidationError("Bắt buộc", key)
        return None
    if not isinstance(v, str):
        raise ValidationError("Phải là chuỗi", key)
    v = v.strip() if key in ("title",) else v
    if required and not v.strip():
        raise ValidationError("Không được để trống", key)
    if len(v) > maxlen:
        raise ValidationError(f"Tối đa {maxlen} ký tự", key)
    return v


def _url(v, field):
    if v in (None, ""):
        return None
    if not isinstance(v, str) or not re.match(r"^https?://", v) or len(v) > 2000:
        raise ValidationError("Phải là URL http(s)", field)
    return v


class Studio:
    def __init__(self, cfg, google=None, bus=None):
        self.cfg = cfg
        self.database = Database(cfg.database_url)
        self.bus = bus or Bus()
        self.cipher = TokenCipher(cfg.app_secret or "insecure-test-secret-0000")
        self.google = google or Google(cfg, self.database, self.cipher)
        self.stop = threading.Event()

    # ---------- plumbing ----------
    def db(self):
        return self.database.connect()

    def audit(self, db, actor, action, target=None, detail=None):
        db.run("INSERT INTO audit_log(ts, actor, action, target, detail) VALUES (?,?,?,?,?)", (now(), actor, action, target, detail))

    def log_sync(self, db, channel_id, kind, status, items=0, detail=None, started=None):
        db.run("INSERT INTO sync_logs(channel_id, kind, status, items, detail, started_at, finished_at) VALUES (?,?,?,?,?,?,?)",
               (channel_id, kind, status, items, (detail or "")[:500], started or now(), now()))

    def resolve_media(self, rel: str) -> Path:
        base = self.cfg.media_dir
        p = (base / rel).resolve()
        if base != p and base not in p.parents:
            raise ValidationError("Đường dẫn phải nằm trong thư mục MEDIA_DIR", "video_file_path")
        return p

    # ---------- channels ----------
    CH_COLS = ("id, google_account_id, youtube_channel_id, title, handle, thumbnail_url, subscriber_count, view_count, video_count, "
               "managed, is_demo, sync_status, last_synced_at, last_analytics_at, last_error")

    def channel_view(self, r, db):
        acc = db.one("SELECT email, status FROM google_accounts WHERE id=?", (r["google_account_id"],)) if r["google_account_id"] else None
        if r["is_demo"]:
            conn = "demo"
        elif not r["youtube_channel_id"]:
            conn = "not_connected"
        elif acc and acc["status"] != "connected":
            conn = "needs_reauth"
        else:
            conn = "connected"
        r = dict(r)
        r["connection"] = conn
        r["account_email"] = acc["email"] if acc else None
        r["account_status"] = acc["status"] if acc else None
        return r

    def list_channels(self, managed=True):
        db = self.db()
        try:
            rows = db.all(f"SELECT {self.CH_COLS} FROM youtube_channels WHERE managed=? ORDER BY title", (1 if managed else 0,))
            return [self.channel_view(r, db) for r in rows]
        finally:
            db.close()

    def create_local_channel(self, data, actor="ui"):
        title = _s(data, "title", 100, required=True)
        db = self.db()
        try:
            cid = new_id()
            db.run("INSERT INTO youtube_channels(id, title, managed, created_at, updated_at) VALUES (?,?,1,?,?)", (cid, title, now(), now()))
            self.audit(db, actor, "channel.create_local", cid, title)
        finally:
            db.close()
        self.bus.publish("channels")
        return cid

    def delete_channel(self, cid, actor="ui"):
        db = self.db()
        try:
            ch = db.one("SELECT id, title FROM youtube_channels WHERE id=?", (cid,))
            if not ch:
                raise NotFound("Kênh không tồn tại")
            n = db.one("SELECT COUNT(*) AS n FROM videos WHERE channel_id=?", (cid,))["n"]
            if n:
                raise Conflict(f"Kênh còn {n} video trong hệ thống; hãy xóa/chuyển video trước.")
            db.run("DELETE FROM youtube_channels WHERE id=?", (cid,))
            self.audit(db, actor, "channel.delete", cid, ch["title"])
        finally:
            db.close()
        self.bus.publish("channels")

    def select_channels(self, account_id, channel_ids, actor="ui"):
        db = self.db()
        try:
            n = 0
            for cid in channel_ids:
                n += db.run("UPDATE youtube_channels SET managed=1, updated_at=? WHERE id=? AND google_account_id=? AND youtube_channel_id IS NOT NULL",
                            (now(), cid, account_id))
            self.audit(db, actor, "channel.select", account_id, f"{n} channel")
        finally:
            db.close()
        self.bus.publish("channels")
        return n

    def link_local_channel(self, local_id, candidate_id, actor="ui"):
        """Attach a not-connected local channel to a discovered YouTube channel (moves its videos)."""
        db = self.db()
        try:
            loc = db.one("SELECT id, youtube_channel_id FROM youtube_channels WHERE id=?", (local_id,))
            cand = db.one("SELECT * FROM youtube_channels WHERE id=?", (candidate_id,))
            if not loc or not cand:
                raise NotFound("Kênh không tồn tại")
            if loc["youtube_channel_id"]:
                raise Conflict("Kênh này đã được kết nối với YouTube")
            db.run("UPDATE videos SET channel_id=? WHERE channel_id=?", (candidate_id, local_id))
            db.run("DELETE FROM youtube_channels WHERE id=?", (local_id,))
            db.run("UPDATE youtube_channels SET managed=1, updated_at=? WHERE id=?", (now(), candidate_id))
            self.audit(db, actor, "channel.link", candidate_id, f"from local {local_id}")
        finally:
            db.close()
        self.bus.publish("channels")

    # ---------- Google accounts / OAuth ----------
    def list_accounts(self):
        db = self.db()
        try:
            return db.all("SELECT id, email, status, last_error, created_at, updated_at FROM google_accounts ORDER BY created_at")
        finally:
            db.close()

    def begin_google(self, login_hint=None):
        if not self.cfg.google_configured:
            raise Conflict("Chưa cấu hình GOOGLE_CLIENT_ID/GOOGLE_CLIENT_SECRET (xem docs/GOOGLE_SETUP.md)")
        state = new_id().replace("-", "") + new_id().replace("-", "")[:16]
        verifier, challenge = pkce_pair()
        db = self.db()
        try:
            db.run("DELETE FROM meta WHERE key LIKE 'oauth_state:%' AND value < ?", (now(),))  # value starts with expiry
            exp = (datetime.now(timezone.utc) + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
            db.run("INSERT INTO meta(key, value) VALUES (?,?)", ("oauth_state:" + state, exp + "|" + verifier))
        finally:
            db.close()
        return self.google.auth_url(state, challenge, login_hint)

    def finish_google(self, code, state):
        db = self.db()
        try:
            row = db.one("SELECT value FROM meta WHERE key=?", ("oauth_state:" + (state or ""),))
            if not row:
                raise ValidationError("State OAuth không hợp lệ hoặc đã dùng (CSRF).", "state")
            db.run("DELETE FROM meta WHERE key=?", ("oauth_state:" + state,))
            exp, verifier = row["value"].split("|", 1)
            if exp < now():
                raise ValidationError("Phiên OAuth đã hết hạn, hãy thử lại.", "state")
            tok = self.google.exchange_code(code, verifier)
            granted = set((tok.get("scope") or "").split())
            missing = [s for s in ("https://www.googleapis.com/auth/youtube", "https://www.googleapis.com/auth/youtube.upload") if s not in granted]
            if missing:
                raise ValidationError("Google chưa cấp quyền YouTube. Ở màn hình cấp quyền, hãy TICK TẤT CẢ các ô quyền YouTube (quản lý tài khoản YouTube, tải video lên) rồi bấm Tiếp tục. "
                                      "Nếu đã kết nối trước đó, gỡ quyền app tại myaccount.google.com/permissions rồi kết nối lại.", "scope")
            info = self.google.userinfo(tok["access_token"])
            sub = info["sub"]
            acc = db.one("SELECT id FROM google_accounts WHERE google_sub=?", (sub,))
            if acc:
                aid = acc["id"]
                db.run("UPDATE google_accounts SET email=?, status='connected', last_error=NULL, scopes=?, updated_at=? WHERE id=?",
                       (info.get("email"), tok.get("scope"), now(), aid))
            else:
                aid = new_id()
                db.run("INSERT INTO google_accounts(id, user_id, google_sub, email, status, scopes, created_at, updated_at) VALUES (?,1,?,?,?,?,?,?)",
                       (aid, sub, info.get("email"), "connected", tok.get("scope"), now(), now()))
            had_refresh = db.one("SELECT refresh_token_enc FROM oauth_tokens WHERE google_account_id=?", (aid,))
            if not tok.get("refresh_token") and not (had_refresh and had_refresh["refresh_token_enc"]):
                raise ValidationError("Google không trả refresh_token. Hãy gỡ quyền app tại myaccount.google.com/permissions rồi kết nối lại.", "refresh_token")
            self.google.store_tokens(db, aid, tok)
            self.audit(db, "ui", "google.connect", aid, info.get("email"))
            found = self.discover_channels(db, aid)
        finally:
            db.close()
        self.bus.publish("accounts")
        self.bus.publish("channels")
        return aid, found

    def discover_channels(self, db, account_id):
        items = self.google.my_channels(account_id)
        for it in items:
            sn, stt = it.get("snippet", {}), it.get("statistics", {})
            ycid = it["id"]
            vals = (sn.get("title", ""), sn.get("customUrl"), _thumb(sn), it.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads"),
                    _int(stt.get("subscriberCount")), _int(stt.get("viewCount")), _int(stt.get("videoCount")))
            ex = db.one("SELECT id FROM youtube_channels WHERE youtube_channel_id=?", (ycid,))
            if ex:
                db.run("UPDATE youtube_channels SET google_account_id=?, title=?, handle=?, thumbnail_url=?, uploads_playlist_id=?, subscriber_count=?, view_count=?, video_count=?, "
                       "sync_status='ok', last_error=NULL, updated_at=? WHERE id=?", (account_id, *vals, now(), ex["id"]))
            else:
                db.run("INSERT INTO youtube_channels(id, google_account_id, youtube_channel_id, title, handle, thumbnail_url, uploads_playlist_id, subscriber_count, view_count, video_count, "
                       "managed, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,0,?,?)", (new_id(), account_id, ycid, *vals, now(), now()))
        return len(items)

    def disconnect_account(self, account_id, actor="ui"):
        db = self.db()
        try:
            if not db.one("SELECT id FROM google_accounts WHERE id=?", (account_id,)):
                raise NotFound("Tài khoản không tồn tại")
        finally:
            db.close()
        self.google.revoke(account_id)
        db = self.db()
        try:
            db.run("UPDATE google_accounts SET status='revoked', last_error='Đã ngắt kết nối', updated_at=? WHERE id=?", (now(), account_id))
            db.run("UPDATE youtube_channels SET sync_status='needs_reauth' WHERE google_account_id=?", (account_id,))
            self.audit(db, actor, "google.disconnect", account_id)
        finally:
            db.close()
        self.bus.publish("accounts")
        self.bus.publish("channels")

    # ---------- videos ----------
    def _video_clean(self, data, partial, db):
        out = {}
        if "channel_id" in data or not partial:
            ch = db.one("SELECT id FROM youtube_channels WHERE id=? AND managed=1", (data.get("channel_id"),))
            if not ch:
                raise ValidationError("Kênh không tồn tại", "channel_id")
            out["channel_id"] = ch["id"]
        if "title" in data or not partial:
            out["title"] = _s(data, "title", 100, required=True)
        if "description" in data:
            out["description"] = _s(data, "description", 5000) or ""
        if "script" in data:
            out["script"] = _s(data, "script", 100000) or ""
        if "notes" in data:
            out["notes"] = _s(data, "notes", 5000) or ""
        if "content_type" in data or not partial:
            ct = data.get("content_type")
            if ct not in CONTENT_TYPES:
                raise ValidationError("Phải là 'short' hoặc 'long'", "content_type")
            out["content_type"] = ct
        if "production_status" in data:
            if data["production_status"] not in VIDEO_STATUSES:
                raise ValidationError("Trạng thái không hợp lệ", "production_status")
            out["production_status"] = data["production_status"]
        if "tags" in data:
            t = data["tags"]
            if not isinstance(t, list) or not all(isinstance(x, str) and 0 < len(x) <= 100 for x in t) or len(",".join(t)) > 500:
                raise ValidationError("Tags: danh sách chuỗi, tổng <= 500 ký tự", "tags")
            out["tags"] = json.dumps(t, ensure_ascii=False)
        if "thumbnail_url" in data:
            out["thumbnail_url"] = _url(data["thumbnail_url"], "thumbnail_url")
        if "scheduled_at" in data:
            out["scheduled_at"] = norm_ts(data["scheduled_at"], "scheduled_at")
        for f in ("video_file_path", "thumbnail_path"):
            if f in data:
                v = _s(data, f, 500)
                if v:
                    self.resolve_media(v)
                out[f] = v or None
        if "made_for_kids" in data:
            out["made_for_kids"] = 1 if data["made_for_kids"] else 0
        return out

    def _video_row(self, r):
        r = dict(r)
        try:
            r["tags"] = json.loads(r.get("tags") or "[]")
        except ValueError:
            r["tags"] = []
        r["made_for_kids"] = bool(r.get("made_for_kids"))
        return r

    def list_videos(self, channel=None, ctype=None, status=None, q=None, date_from=None, date_to=None, limit=1000):
        where, p = ["c.managed=1"], []
        if channel:
            where.append("v.channel_id=?"); p.append(channel)
        if ctype in CONTENT_TYPES:
            where.append("v.content_type=?"); p.append(ctype)
        if status in VIDEO_STATUSES:
            where.append("v.production_status=?"); p.append(status)
        if q:
            where.append("LOWER(v.title) LIKE ?"); p.append("%" + q.lower().replace("%", "") + "%")
        if date_from:
            where.append("v.scheduled_at >= ?"); p.append(norm_ts(date_from, "from"))
        if date_to:
            where.append("v.scheduled_at < ?"); p.append(norm_ts(date_to, "to"))
        db = self.db()
        try:
            rows = db.all("SELECT v.*, c.title AS channel_title FROM videos v JOIN youtube_channels c ON c.id=v.channel_id WHERE "
                          + " AND ".join(where) + " ORDER BY COALESCE(v.scheduled_at, v.created_at) DESC LIMIT " + str(int(limit)), p)
            for r in rows:
                r.pop("script", None)
            return [self._video_row(r) for r in rows]
        finally:
            db.close()

    def get_video(self, vid):
        db = self.db()
        try:
            r = db.one("SELECT v.*, c.title AS channel_title FROM videos v JOIN youtube_channels c ON c.id=v.channel_id WHERE v.id=?", (vid,))
            if not r:
                raise NotFound("Video không tồn tại")
            return self._video_row(r)
        finally:
            db.close()

    def create_video(self, data, actor="ui", agent=False):
        db = self.db()
        try:
            clean = self._video_clean(data, False, db)
            status = clean.get("production_status", "idea")
            self._guard_status(status, None, agent)
            vid = new_id()
            clean.setdefault("production_status", "idea")
            cols = {"id": vid, **clean, "created_at": now(), "updated_at": now()}
            db.run(f"INSERT INTO videos({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", list(cols.values()))
            if clean.get("scheduled_at"):
                db.run("INSERT INTO publishing_schedules(video_id, planned_at, state, created_at) VALUES (?,?,?,?)", (vid, clean["scheduled_at"], "planned", now()))
            self.audit(db, actor, "video.create", vid, clean["title"])
        finally:
            db.close()
        self.bus.publish("videos", {"id": vid})
        return self.get_video(vid)

    def _guard_status(self, new, current, agent):
        if new in YT_CONFIRMED and new != current:
            raise ValidationError("Scheduled/Published chỉ được đặt khi YouTube API xác nhận (dùng Upload/Sync).", "production_status")
        if agent and new not in AGENT_STATUSES and new != current:
            raise ValidationError("Claude chỉ được đặt: " + ", ".join(AGENT_STATUSES) + ". Duyệt/lên kế hoạch do người dùng quyết định.", "production_status")

    def update_video(self, vid, data, actor="ui", agent=False):
        db = self.db()
        try:
            cur = db.one("SELECT * FROM videos WHERE id=?", (vid,))
            if not cur:
                raise NotFound("Video không tồn tại")
            clean = self._video_clean(data, True, db)
            if agent:
                allowed = {"title", "description", "tags", "thumbnail_url", "production_status", "script", "notes", "video_file_path", "thumbnail_path", "scheduled_at"}
                bad = set(clean) - allowed
                if bad:
                    raise ValidationError("Claude không được sửa: " + ", ".join(sorted(bad)))
            if "production_status" in clean:
                self._guard_status(clean["production_status"], cur["production_status"], agent)
                if cur["production_status"] in YT_CONFIRMED and clean["production_status"] != cur["production_status"]:
                    raise ValidationError("Video đã Scheduled/Published trên YouTube; đổi trên YouTube rồi bấm Sync.", "production_status")
            if "scheduled_at" in clean and cur["production_status"] in YT_CONFIRMED and clean["scheduled_at"] != cur["scheduled_at"]:
                raise ValidationError("Video đã Scheduled/Published trên YouTube; dùng 'Đặt/đổi lịch trên YouTube' để đổi giờ.", "scheduled_at")
            if "channel_id" in clean and clean["channel_id"] != cur["channel_id"] and cur["youtube_video_id"]:
                raise ValidationError("Video đã upload không thể chuyển kênh.", "channel_id")
            if clean:
                clean["updated_at"] = now()
                db.run("UPDATE videos SET " + ", ".join(f"{k}=?" for k in clean) + " WHERE id=?", [*clean.values(), vid])
            if clean.get("scheduled_at") and clean["scheduled_at"] != cur["scheduled_at"]:
                db.run("INSERT INTO publishing_schedules(video_id, planned_at, state, created_at) VALUES (?,?,?,?)", (vid, clean["scheduled_at"], "planned", now()))
            self.audit(db, actor, "video.update", vid, ",".join(k for k in clean if k != "updated_at"))
        finally:
            db.close()
        self.bus.publish("videos", {"id": vid})
        return self.get_video(vid)

    def delete_video(self, vid, actor="ui"):
        db = self.db()
        try:
            cur = db.one("SELECT title, upload_state, youtube_video_id FROM videos WHERE id=?", (vid,))
            if not cur:
                raise NotFound("Video không tồn tại")
            if cur["upload_state"] in ("uploading", "processing"):
                raise Conflict("Video đang upload, không thể xóa.")
            db.run("DELETE FROM videos WHERE id=?", (vid,))
            self.audit(db, actor, "video.delete", vid, cur["title"] + (" (chỉ xóa bản ghi nội bộ; video trên YouTube giữ nguyên)" if cur["youtube_video_id"] else ""))
        finally:
            db.close()
        self.bus.publish("videos", {"id": vid})

    # ---------- Claude tasks ----------
    def _task_row(self, r):
        r = dict(r)
        for k in ("payload_json", "result_json"):
            try:
                r[k[:-5]] = json.loads(r[k]) if r.get(k) else None
            except ValueError:
                r[k[:-5]] = None
            r.pop(k, None)
        return r

    def create_task(self, data, agent_name="claude", actor=None):
        key = _s(data, "idempotency_key", 200, required=True)
        kind = data.get("kind")
        if kind not in TASK_KINDS:
            raise ValidationError("kind phải là một trong: " + ", ".join(TASK_KINDS), "kind")
        title = _s(data, "title", 200, required=True)
        status = data.get("status", "queued")
        if status not in ("queued", "running", "awaiting_approval"):
            raise ValidationError("status khởi tạo không hợp lệ", "status")
        payload = data.get("payload") or {}
        if not isinstance(payload, dict) or len(json.dumps(payload)) > 20000:
            raise ValidationError("payload phải là object <= 20KB", "payload")
        db = self.db()
        try:
            ex = db.one("SELECT * FROM claude_tasks WHERE idempotency_key=?", (key,))
            if ex:
                return self._task_row(ex), False
            for f, tbl in (("channel_id", "youtube_channels"), ("video_id", "videos")):
                if data.get(f) and not db.one(f"SELECT id FROM {tbl} WHERE id=?", (data[f],)):
                    raise ValidationError("Không tồn tại", f)
            tid = new_id()
            try:
                db.run("INSERT INTO claude_tasks(id, idempotency_key, kind, status, title, channel_id, video_id, agent_name, payload_json, started_at, created_at, updated_at) "
                       "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                       (tid, key, kind, status, title, data.get("channel_id"), data.get("video_id"), agent_name, json.dumps(payload),
                        now() if status == "running" else None, now(), now()))
            except Exception:  # lost a race on the unique key
                ex = db.one("SELECT * FROM claude_tasks WHERE idempotency_key=?", (key,))
                if ex:
                    return self._task_row(ex), False
                raise
            self.audit(db, actor or "agent:" + agent_name, "task.create", tid, f"{kind}: {title}")
            row = db.one("SELECT * FROM claude_tasks WHERE id=?", (tid,))
        finally:
            db.close()
        self.bus.publish("tasks", {"id": tid})
        return self._task_row(row), True

    def get_task(self, tid):
        db = self.db()
        try:
            r = db.one("SELECT * FROM claude_tasks WHERE id=?", (tid,))
            if not r:
                raise NotFound("Task không tồn tại")
            return self._task_row(r)
        finally:
            db.close()

    def list_tasks(self, status=None, limit=200):
        db = self.db()
        try:
            w, p = "", []
            if status in TASK_STATUSES:
                w, p = "WHERE t.status=?", [status]
            rows = db.all("SELECT t.*, c.title AS channel_title, v.title AS video_title FROM claude_tasks t "
                          "LEFT JOIN youtube_channels c ON c.id=t.channel_id LEFT JOIN videos v ON v.id=t.video_id "
                          f"{w} ORDER BY t.created_at DESC LIMIT {int(limit)}", p)
            return [self._task_row(r) for r in rows]
        finally:
            db.close()

    def update_task(self, tid, data, actor="agent:claude"):
        db = self.db()
        try:
            cur = db.one("SELECT * FROM claude_tasks WHERE id=?", (tid,))
            if not cur:
                raise NotFound("Task không tồn tại")
            if cur["status"] in TERMINAL:
                raise Conflict("Task đã kết thúc, không thể cập nhật.")
            if cur["status"] == "awaiting_approval":
                raise Conflict("Task đang chờ người dùng duyệt.")
            sets = {}
            st = data.get("status")
            if st is not None:
                if st not in ("running", "done", "failed", "cancelled"):
                    raise ValidationError("status: running|done|failed|cancelled", "status")
                sets["status"] = st
                if st == "running" and not cur["started_at"]:
                    sets["started_at"] = now()
                if st in TERMINAL:
                    sets["finished_at"] = now()
                    if not cur["started_at"]:
                        sets["started_at"] = now()
                    if st == "done":
                        sets["progress"] = 100
            if "progress" in data:
                p = data["progress"]
                if not isinstance(p, int) or isinstance(p, bool) or not 0 <= p <= 100:
                    raise ValidationError("0..100", "progress")
                sets["progress"] = p
            if "message" in data:
                sets["message"] = _s(data, "message", 500)
            if "error" in data:
                sets["error"] = _s(data, "error", 2000)
                if sets["error"] and "status" not in sets:
                    sets["status"] = "failed"; sets["finished_at"] = now()
            if "result" in data:
                if len(json.dumps(data["result"])) > 20000:
                    raise ValidationError("result quá lớn", "result")
                sets["result_json"] = json.dumps(data["result"])
            if sets:
                sets["updated_at"] = now()
                db.run("UPDATE claude_tasks SET " + ", ".join(f"{k}=?" for k in sets) + " WHERE id=?", [*sets.values(), tid])
            self.audit(db, actor, "task.update", tid, sets.get("status") or "progress")
        finally:
            db.close()
        self.bus.publish("tasks", {"id": tid})
        return self.get_task(tid)

    def link_youtube(self, video_id, youtube_video_id, actor="agent"):
        """Claude uploaded the video itself (its own pipeline) and reports the YouTube id.
        Only the id is stored; Scheduled/Published still come from the next YouTube sync, never from Claude.
        If a sync already imported that YouTube video as a separate row, that row is folded into this one."""
        yid = str(youtube_video_id or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", yid):
            raise ValidationError("youtube_video_id không hợp lệ", "youtube_video_id")
        db = self.db()
        try:
            cur = db.one("SELECT id, youtube_video_id FROM videos WHERE id=?", (video_id,))
            if not cur:
                raise NotFound("Video không tồn tại")
            if cur["youtube_video_id"] and cur["youtube_video_id"] != yid:
                raise Conflict("Video này đã gắn với một video YouTube khác.")
            other = db.one("SELECT id FROM videos WHERE youtube_video_id=? AND id<>?", (yid, video_id))
            if other:
                db.run("UPDATE claude_tasks SET video_id=? WHERE video_id=?", (video_id, other["id"]))
                db.run("DELETE FROM publishing_schedules WHERE video_id=?", (other["id"],))
                db.run("DELETE FROM videos WHERE id=?", (other["id"],))
            db.run("UPDATE videos SET youtube_video_id=?, upload_state=CASE WHEN upload_state='done' THEN 'done' ELSE 'processing' END, updated_at=? WHERE id=?",
                   (yid, now(), video_id))
            self.audit(db, actor, "video.link_youtube", video_id, yid + (" (gộp bản đồng bộ " + other["id"] + ")" if other else ""))
        finally:
            db.close()
        self.bus.publish("videos", {"id": video_id})
        return self.get_video(video_id)

    def request_action(self, video_id, kind, key, schedule_at=None, agent_name="claude"):
        """Claude asks for upload/schedule. It is NEVER executed without a human approval."""
        v = self.get_video(video_id)
        if kind == "upload_request" and v["youtube_video_id"]:
            raise Conflict("Video đã có trên YouTube.")
        if kind == "schedule_request" and not schedule_at:
            raise ValidationError("Cần scheduled_at", "scheduled_at")
        payload = {"scheduled_at": norm_ts(schedule_at, "scheduled_at")} if schedule_at else {}
        return self.create_task({"idempotency_key": key, "kind": kind, "status": "awaiting_approval", "video_id": video_id,
                                 "channel_id": v["channel_id"], "title": ("Yêu cầu upload: " if kind == "upload_request" else "Yêu cầu đặt lịch: ") + v["title"],
                                 "payload": payload}, agent_name)

    def reject_task(self, tid, actor="ui"):
        db = self.db()
        try:
            n = db.run("UPDATE claude_tasks SET status='cancelled', message='Người dùng từ chối', finished_at=?, updated_at=? WHERE id=? AND status='awaiting_approval'", (now(), now(), tid))
            if not n:
                raise Conflict("Task không ở trạng thái chờ duyệt.")
            self.audit(db, actor, "task.reject", tid)
        finally:
            db.close()
        self.bus.publish("tasks", {"id": tid})

    def approve_task(self, tid, actor="ui"):
        from . import jobs

        t = self.get_task(tid)
        if t["status"] != "awaiting_approval":
            raise Conflict("Task không ở trạng thái chờ duyệt.")
        db = self.db()
        try:
            db.run("UPDATE claude_tasks SET status='running', started_at=?, message='Đã duyệt, đang thực hiện', updated_at=? WHERE id=?", (now(), now(), tid))
            self.audit(db, actor, "task.approve", tid, t["kind"])
        finally:
            db.close()
        self.bus.publish("tasks", {"id": tid})
        try:
            if t["kind"] == "upload_request":
                jobs.start_upload(self, t["video_id"], task_id=tid)
            elif t["kind"] == "schedule_request":
                jobs.schedule_existing(self, t["video_id"], (t["payload"] or {}).get("scheduled_at"), task_id=tid)
            else:
                raise Conflict("Loại task này không cần duyệt.")
        except Exception as e:
            self.update_task_system(tid, "failed", str(e))
            raise
        return self.get_task(tid)

    def update_task_system(self, tid, status, message=None, progress=None):
        db = self.db()
        try:
            sets = {"status": status, "updated_at": now()}
            if status in TERMINAL:
                sets["finished_at"] = now()
                if status == "done":
                    sets["progress"] = 100
                if status == "failed":
                    sets["error"] = (message or "")[:2000]
            if message and status != "failed":
                sets["message"] = message[:500]
            if progress is not None:
                sets["progress"] = progress
            db.run("UPDATE claude_tasks SET " + ", ".join(f"{k}=?" for k in sets) + " WHERE id=?", [*sets.values(), tid])
        finally:
            db.close()
        self.bus.publish("tasks", {"id": tid})

    # ---------- dashboard ----------
    def dashboard(self, channel=None, days=30):
        days = max(1, min(int(days or 30), 365))
        db = self.db()
        try:
            cf, cp = ("AND channel_id=?", [channel]) if channel else ("", [])
            counts = {r["production_status"]: r["n"] for r in db.all(
                f"SELECT v.production_status, COUNT(*) AS n FROM videos v JOIN youtube_channels c ON c.id=v.channel_id WHERE c.managed=1 {cf.replace('channel_id', 'v.channel_id')} GROUP BY v.production_status", cp)}
            chs = [self.channel_view(r, db) for r in db.all(f"SELECT {self.CH_COLS} FROM youtube_channels WHERE managed=1" + (" AND id=?" if channel else "") + " ORDER BY title", cp)]
            since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
            series = db.all(f"SELECT day, SUM(views) AS views, SUM(subscribers_gained - subscribers_lost) AS subs FROM analytics_snapshots WHERE day >= ? {cf} GROUP BY day ORDER BY day", [since, *cp])
            fetched = db.one(f"SELECT MAX(fetched_at) AS t FROM analytics_snapshots WHERE 1=1 {cf}", cp)["t"]
            tasks = db.all("SELECT t.id, t.kind, t.status, t.title, t.progress, t.message, t.updated_at, c.title AS channel_title FROM claude_tasks t "
                           "LEFT JOIN youtube_channels c ON c.id=t.channel_id ORDER BY t.updated_at DESC LIMIT 8")
            logs = db.all("SELECT s.id, s.kind, s.status, s.items, s.detail, s.finished_at, c.title AS channel_title FROM sync_logs s LEFT JOIN youtube_channels c ON c.id=s.channel_id ORDER BY s.id DESC LIMIT 8")
            real = [c for c in chs if c["connection"] == "connected"]
            n = lambda *ks: sum(counts.get(k, 0) for k in ks)
            return {
                "mode": "demo" if self.cfg.demo_mode else "live",
                "kpi": {
                    "channels": len(chs), "channels_connected": len(real),
                    "published": n("published"), "waiting": n("planned", "scheduled"), "in_production": n("script", "production", "review", "approved"),
                    "ideas": n("idea"), "failed": n("failed"),
                    "views": sum(c["view_count"] or 0 for c in chs) if real else None,
                    "subscribers": sum(c["subscriber_count"] or 0 for c in chs) if real else None,
                },
                "series": series, "analytics_fetched_at": fetched,
                "analytics_note": "YouTube Analytics có độ trễ (thường 24-48 giờ) và được đồng bộ theo chu kỳ, không phải realtime.",
                "channels": chs, "recent_tasks": tasks, "recent_sync": logs,
            }
        finally:
            db.close()

    def list_sync_logs(self, limit=100):
        db = self.db()
        try:
            return db.all("SELECT s.*, c.title AS channel_title FROM sync_logs s LEFT JOIN youtube_channels c ON c.id=s.channel_id ORDER BY s.id DESC LIMIT " + str(int(limit)))
        finally:
            db.close()

    def agent_last_seen(self):
        db = self.db()
        try:
            r = db.one("SELECT MAX(ts) AS t FROM audit_log WHERE actor LIKE 'agent:%'")
            return r["t"] if r else None
        finally:
            db.close()


def _thumb(sn):
    t = sn.get("thumbnails") or {}
    for k in ("maxres", "standard", "high", "medium", "default"):
        if k in t:
            return t[k].get("url")
    return None


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None
