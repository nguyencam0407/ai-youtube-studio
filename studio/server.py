"""HTTP server: static web UI, session-authenticated UI API, bearer-authenticated Claude API, SSE."""
import json
import os
import queue
import re
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import config as config_mod
from . import jobs
from .db import now
from .security import RateLimiter, Sessions, safe_equal
from .services import Conflict, NotFound, Studio, ValidationError
from .youtube import AuthRevoked, QuotaExceeded, YouTubeError

VERSION = "1.0.0"
WEB = Path(__file__).resolve().parent.parent / "web"
COOKIE = "studio_session"
MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
        ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon"}
AGENT_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")


class HTTPError(Exception):
    def __init__(self, status, message, **extra):
        self.status, self.message, self.extra = status, message, extra


def make_app(cfg, studio=None):
    studio = studio or Studio(cfg)
    sessions = Sessions(cfg.app_secret or "insecure-test-secret-0000")
    login_limit, agent_limit = RateLimiter(10, 600), RateLimiter(240, 60)
    trust_proxy = os.environ.get("TRUST_PROXY") == "1"
    routes = []

    def route(method, pattern):
        rx = re.compile("^" + pattern + "$")

        def deco(fn):
            routes.append((method, rx, fn))
            return fn
        return deco

    class Handler(BaseHTTPRequestHandler):
        server_version = "AIYouTubeStudio"
        sys_version = ""
        protocol_version = "HTTP/1.0"
        studio_ref = studio

        # ----- plumbing -----
        def log_message(self, fmt, *args):  # never log query strings (OAuth codes) or headers
            path = self.path.split("?", 1)[0]
            sys.stderr.write(f"[studio] {self.command} {path} {args[1] if len(args) > 1 else ''}\n")

        def client_ip(self):
            if trust_proxy and self.headers.get("X-Forwarded-For"):
                return self.headers["X-Forwarded-For"].split(",")[0].strip()
            return self.client_address[0]

        def send_json(self, obj, status=200, headers=None):
            data = json.dumps(obj, ensure_ascii=False, default=str).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.security_headers()
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def security_headers(self):
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; img-src 'self' https: data:; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'")
            if cfg.secure_cookie:
                self.send_header("Strict-Transport-Security", "max-age=31536000")

        def body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > 2_000_000:
                raise HTTPError(413, "Body quá lớn")
            if n == 0:
                return {}
            try:
                data = json.loads(self.rfile.read(n))
            except ValueError:
                raise HTTPError(400, "JSON không hợp lệ")
            if not isinstance(data, dict):
                raise HTTPError(400, "Body phải là JSON object")
            return data

        def session(self):
            c = self.headers.get("Cookie", "")
            m = re.search(rf"(?:^|;\s*){COOKIE}=([^;]+)", c)
            return sessions.verify(m.group(1) if m else None)

        # ----- dispatch -----
        def handle_any(self):
            u = urllib.parse.urlsplit(self.path)
            path, query = u.path, {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
            try:
                if not path.startswith("/api/"):
                    return self.static(path)
                for method, rx, fn in routes:
                    m = rx.match(path)
                    if m and method == self.command:
                        return self.run_route(fn, m, query, path)
                if any(rx.match(path) for _, rx, _ in routes):
                    raise HTTPError(405, "Method không được hỗ trợ")
                raise HTTPError(404, "Không tìm thấy")
            except HTTPError as e:
                self.send_json({"error": e.message, **e.extra}, e.status)
            except ValidationError as e:
                self.send_json({"error": e.message, "field": e.field}, 422)
            except NotFound as e:
                self.send_json({"error": str(e)}, 404)
            except Conflict as e:
                self.send_json({"error": str(e)}, 409)
            except QuotaExceeded as e:
                self.send_json({"error": "Hết quota YouTube API hôm nay: " + e.message, "code": "quota"}, 429)
            except AuthRevoked as e:
                self.send_json({"error": e.message or "Cần kết nối lại Google", "code": "needs_reauth"}, 409)
            except YouTubeError as e:
                self.send_json({"error": f"YouTube API: {e.reason} {e.message}".strip(), "code": "youtube"}, 502)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as e:  # never leak internals/tokens
                sys.stderr.write(f"[studio] ERROR {type(e).__name__} on {self.command} {path}\n")
                try:
                    self.send_json({"error": "Lỗi máy chủ"}, 500)
                except Exception:
                    pass

        do_GET = do_POST = do_PATCH = do_DELETE = handle_any

        def run_route(self, fn, m, query, path):
            ctx = {"m": m, "q": query, "h": self}
            if path.startswith("/api/agent/"):
                ctx["agent"] = self.auth_agent()
            elif path in ("/api/health", "/api/login", "/api/session"):
                ctx["sess"] = self.session()
            else:
                s = self.session()
                if not s:
                    if path == "/api/integrations/google/callback":
                        self.send_response(302); self.send_header("Location", "/?auth=required"); self.end_headers(); return
                    raise HTTPError(401, "Chưa đăng nhập", code="login_required")
                if self.command in ("POST", "PATCH", "DELETE") and not safe_equal(self.headers.get("X-CSRF-Token", ""), s["csrf"]):
                    raise HTTPError(403, "CSRF token không hợp lệ")
                ctx["sess"] = s
            return fn(ctx)

        def auth_agent(self):
            if not cfg.agent_secret:
                raise HTTPError(503, "Chưa cấu hình AGENT_SHARED_SECRET trên máy chủ")
            h = self.headers.get("Authorization", "")
            if not h.startswith("Bearer ") or not safe_equal(h[7:], cfg.agent_secret):
                raise HTTPError(401, "Sai hoặc thiếu Bearer token")
            if not agent_limit.allow(self.client_ip()):
                raise HTTPError(429, "Quá nhiều request, thử lại sau")
            name = self.headers.get("X-Agent-Name", "claude")
            return name if AGENT_NAME_RE.match(name) else "claude"

        def static(self, path):
            if self.command != "GET":
                raise HTTPError(405, "Method không được hỗ trợ")
            rel = "index.html" if path in ("/", "") else path.lstrip("/")
            f = (WEB / rel).resolve()
            if WEB.resolve() not in f.parents or not f.is_file() or f.suffix not in MIME:
                f = WEB / "index.html"  # SPA fallback
            data = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", MIME[f.suffix])
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")
            self.security_headers()
            self.end_headers()
            self.wfile.write(data)

    S = studio

    # ================= public / session =================
    @route("GET", "/api/health")
    def health(c):
        try:
            db = S.db(); db.one("SELECT 1 AS ok"); db.close(); ok = True
        except Exception:
            ok = False
        c["h"].send_json({"ok": ok, "version": VERSION}, 200 if ok else 503)

    @route("GET", "/api/session")
    def session_info(c):
        s = c["sess"]
        c["h"].send_json({"authenticated": bool(s), "csrf": s["csrf"] if s else None, "demo": cfg.demo_mode})

    @route("POST", "/api/login")
    def login(c):
        h = c["h"]
        ip = h.client_ip()
        if not login_limit.allow(ip):
            raise HTTPError(429, "Thử đăng nhập quá nhiều lần, hãy chờ 10 phút")
        d = h.body()
        ok = safe_equal(str(d.get("password", "")), cfg.admin_password) and (not cfg.admin_email or safe_equal(str(d.get("email", "")).lower(), cfg.admin_email.lower()))
        if not ok:
            raise HTTPError(401, "Sai thông tin đăng nhập")
        cookie, csrf = sessions.issue("owner")
        flags = "; HttpOnly; SameSite=Lax; Path=/; Max-Age=604800" + ("; Secure" if cfg.secure_cookie else "")
        h.send_json({"ok": True, "csrf": csrf}, headers={"Set-Cookie": f"{COOKIE}={cookie}{flags}"})

    @route("POST", "/api/logout")
    def logout(c):
        c["h"].send_json({"ok": True}, headers={"Set-Cookie": f"{COOKIE}=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0"})

    # ================= UI API =================
    @route("GET", "/api/bootstrap")
    def bootstrap(c):
        c["h"].send_json({
            "mode": "demo" if cfg.demo_mode else "live", "google_configured": cfg.google_configured,
            "agent_configured": bool(cfg.agent_secret), "redirect_uri": cfg.google_redirect_uri, "public_url": cfg.public_url,
            "sync_interval_min": cfg.sync_interval_min, "database": "postgres" if cfg.is_postgres else "sqlite",
            "channels": S.list_channels(), "accounts": S.list_accounts(), "agent_last_seen": S.agent_last_seen(), "version": VERSION})

    @route("GET", "/api/dashboard")
    def dashboard(c):
        c["h"].send_json(S.dashboard(c["q"].get("channel") or None, c["q"].get("days", 30)))

    @route("GET", "/api/channels")
    def channels(c):
        c["h"].send_json({"channels": S.list_channels(), "candidates": S.list_channels(managed=False)})

    @route("POST", "/api/channels")
    def channel_create(c):
        c["h"].send_json({"id": S.create_local_channel(c["h"].body())}, 201)

    @route("DELETE", "/api/channels/([\\w-]+)")
    def channel_delete(c):
        S.delete_channel(c["m"].group(1)); c["h"].send_json({"ok": True})

    @route("POST", "/api/channels/select")
    def channel_select(c):
        d = c["h"].body()
        ids = d.get("channel_ids")
        if not isinstance(ids, list) or not d.get("account_id"):
            raise ValidationError("Cần account_id và channel_ids[]")
        c["h"].send_json({"selected": S.select_channels(d["account_id"], ids)})

    @route("POST", "/api/channels/([\\w-]+)/link")
    def channel_link(c):
        S.link_local_channel(c["m"].group(1), str(c["h"].body().get("candidate_id", ""))); c["h"].send_json({"ok": True})

    @route("POST", "/api/channels/([\\w-]+)/sync")
    def channel_sync(c):
        cid = c["m"].group(1)
        db = S.db(); ch = db.one("SELECT id, is_demo, youtube_channel_id FROM youtube_channels WHERE id=?", (cid,)); db.close()
        if not ch:
            raise NotFound("Kênh không tồn tại")
        if ch["is_demo"] or not ch["youtube_channel_id"]:
            raise Conflict("Kênh chưa kết nối YouTube nên không thể đồng bộ.")

        def run():
            try:
                jobs.sync_channel(S, cid, force_analytics=True)
            except Exception:
                pass
        threading.Thread(target=run, daemon=True).start()
        c["h"].send_json({"started": True}, 202)

    @route("POST", "/api/sync/all")
    def sync_all(c):
        threading.Thread(target=lambda: jobs.sync_all(S), daemon=True).start()
        c["h"].send_json({"started": True}, 202)

    @route("GET", "/api/sync-logs")
    def sync_logs(c):
        c["h"].send_json({"logs": S.list_sync_logs()})

    @route("POST", "/api/google/connect")
    def google_connect(c):
        c["h"].send_json({"url": S.begin_google(c["h"].body().get("login_hint"))})

    @route("GET", "/api/integrations/google/callback")
    def google_callback(c):
        q, h = c["q"], c["h"]
        dest = "/?google="
        try:
            if q.get("error"):
                dest += "cancelled"
            else:
                S.finish_google(q.get("code", ""), q.get("state", ""))
                dest += "ok"
        except (ValidationError, YouTubeError, Conflict) as e:
            dest += "error&msg=" + urllib.parse.quote(str(getattr(e, "message", e))[:200])
        h.send_response(302); h.send_header("Location", dest); h.send_header("Cache-Control", "no-store"); h.end_headers()

    @route("POST", "/api/google/accounts/([\\w-]+)/disconnect")
    def google_disconnect(c):
        S.disconnect_account(c["m"].group(1)); c["h"].send_json({"ok": True})

    @route("GET", "/api/videos")
    def videos(c):
        q = c["q"]
        c["h"].send_json({"videos": S.list_videos(q.get("channel") or None, q.get("type"), q.get("status"), q.get("q"), q.get("from"), q.get("to"))})

    @route("POST", "/api/videos")
    def video_create(c):
        c["h"].send_json(S.create_video(c["h"].body()), 201)

    @route("GET", "/api/videos/([\\w-]+)")
    def video_get(c):
        c["h"].send_json(S.get_video(c["m"].group(1)))

    @route("PATCH", "/api/videos/([\\w-]+)")
    def video_patch(c):
        c["h"].send_json(S.update_video(c["m"].group(1), c["h"].body()))

    @route("DELETE", "/api/videos/([\\w-]+)")
    def video_delete(c):
        S.delete_video(c["m"].group(1)); c["h"].send_json({"ok": True})

    @route("POST", "/api/videos/([\\w-]+)/upload")
    def video_upload(c):
        d = c["h"].body()
        jobs.start_upload(S, c["m"].group(1), schedule=d.get("schedule", True) is not False)
        c["h"].send_json({"started": True}, 202)

    @route("POST", "/api/videos/([\\w-]+)/schedule")
    def video_schedule(c):
        from .services import norm_ts
        status = jobs.schedule_existing(S, c["m"].group(1), norm_ts(c["h"].body().get("scheduled_at"), "scheduled_at"))
        c["h"].send_json({"production_status": status})

    @route("GET", "/api/tasks")
    def tasks(c):
        c["h"].send_json({"tasks": S.list_tasks(c["q"].get("status"))})

    @route("POST", "/api/tasks/([\\w-]+)/approve")
    def task_approve(c):
        c["h"].send_json(S.approve_task(c["m"].group(1)))

    @route("POST", "/api/tasks/([\\w-]+)/reject")
    def task_reject(c):
        S.reject_task(c["m"].group(1)); c["h"].send_json({"ok": True})

    @route("GET", "/api/events")
    def events(c):
        h = c["h"]
        q = S.bus.subscribe()
        try:
            h.send_response(200)
            h.send_header("Content-Type", "text/event-stream")
            h.send_header("Cache-Control", "no-store")
            h.send_header("X-Accel-Buffering", "no")
            h.end_headers()
            h.wfile.write(b"retry: 3000\n\n"); h.wfile.flush()
            while not S.stop.is_set():
                try:
                    msg = q.get(timeout=15)
                    h.wfile.write(f"event: {msg['type']}\ndata: {json.dumps(msg, default=str)}\n\n".encode())
                except queue.Empty:
                    h.wfile.write(b": keepalive\n\n")
                h.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            S.bus.unsubscribe(q)

    # ================= Claude / agent API (Bearer) =================
    @route("GET", "/api/agent/ping")
    def a_ping(c):
        db = S.db(); S.audit(db, "agent:" + c["agent"], "ping"); db.close()
        S.bus.publish("agent", {"name": c["agent"]})
        c["h"].send_json({"ok": True, "agent": c["agent"], "server_time": now(), "version": VERSION})

    @route("GET", "/api/agent/channels")
    def a_channels(c):
        c["h"].send_json({"channels": [{"id": x["id"], "title": x["title"], "connection": x["connection"], "youtube_channel_id": x["youtube_channel_id"]} for x in S.list_channels()]})

    @route("GET", "/api/agent/videos")
    def a_videos(c):
        q = c["q"]
        c["h"].send_json({"videos": S.list_videos(q.get("channel") or None, q.get("type"), q.get("status"), q.get("q"), limit=200)})

    @route("GET", "/api/agent/videos/([\\w-]+)")
    def a_video(c):
        c["h"].send_json(S.get_video(c["m"].group(1)))

    @route("POST", "/api/agent/videos")
    def a_video_create(c):
        d = c["h"].body()
        key = d.pop("idempotency_key", None)
        if not key or not isinstance(key, str):
            raise ValidationError("Bắt buộc", "idempotency_key")
        existing = S.database.connect()
        try:
            row = existing.one("SELECT video_id FROM claude_tasks WHERE idempotency_key=?", (key,))
        finally:
            existing.close()
        if row and row["video_id"]:
            v = S.get_video(row["video_id"]); v["duplicate"] = True
            return c["h"].send_json(v, 200)
        d.setdefault("production_status", "idea")
        v = S.create_video(d, actor="agent:" + c["agent"], agent=True)
        t, _ = S.create_task({"idempotency_key": key, "kind": "idea", "status": "running", "title": "Tạo nội dung: " + v["title"],
                              "video_id": v["id"], "channel_id": v["channel_id"]}, c["agent"])
        S.update_task_system(t["id"], "done", "Đã tạo")
        c["h"].send_json(v, 201)

    @route("PATCH", "/api/agent/videos/([\\w-]+)")
    def a_video_patch(c):
        c["h"].send_json(S.update_video(c["m"].group(1), c["h"].body(), actor="agent:" + c["agent"], agent=True))

    @route("POST", "/api/agent/videos/([\\w-]+)/link-youtube")
    def a_link_youtube(c):
        """Claude uploaded with its own pipeline: store the YouTube id, then sync so YouTube decides the status."""
        v = S.link_youtube(c["m"].group(1), c["h"].body().get("youtube_video_id"), actor="agent:" + c["agent"])
        db = S.db(); ch = db.one("SELECT is_demo, youtube_channel_id FROM youtube_channels WHERE id=?", (v["channel_id"],)); db.close()
        if ch and not ch["is_demo"] and ch["youtube_channel_id"]:
            def run():
                try:
                    jobs.sync_channel(S, v["channel_id"], analytics=False)
                except Exception:
                    pass
            threading.Thread(target=run, daemon=True).start()
        c["h"].send_json(v)

    @route("POST", "/api/agent/tasks")
    def a_task_create(c):
        t, created = S.create_task(c["h"].body(), c["agent"])
        t["duplicate"] = not created
        c["h"].send_json(t, 201 if created else 200)

    @route("GET", "/api/agent/tasks/([\\w-]+)")
    def a_task_get(c):
        c["h"].send_json(S.get_task(c["m"].group(1)))

    @route("PATCH", "/api/agent/tasks/([\\w-]+)")
    def a_task_patch(c):
        c["h"].send_json(S.update_task(c["m"].group(1), c["h"].body(), "agent:" + c["agent"]))

    @route("POST", "/api/agent/videos/([\\w-]+)/request-upload")
    def a_req_upload(c):
        d = c["h"].body()
        t, created = S.request_action(c["m"].group(1), "upload_request", str(d.get("idempotency_key", "")), None, c["agent"])
        t["duplicate"] = not created
        c["h"].send_json(t, 201 if created else 200)

    @route("POST", "/api/agent/videos/([\\w-]+)/request-schedule")
    def a_req_schedule(c):
        d = c["h"].body()
        t, created = S.request_action(c["m"].group(1), "schedule_request", str(d.get("idempotency_key", "")), d.get("scheduled_at"), c["agent"])
        t["duplicate"] = not created
        c["h"].send_json(t, 201 if created else 200)

    Handler.studio = S
    return Handler, S


def main():
    config_mod.ensure_local_env() if not os.environ.get("RENDER") and not os.environ.get("DATABASE_URL") else None
    cfg = config_mod.load()
    errs = cfg.validate()
    if errs:
        print("Cấu hình chưa đủ:\n - " + "\n - ".join(errs)); sys.exit(1)
    handler, studio = make_app(cfg)
    applied = studio.database.migrate()
    if applied:
        print("Đã áp dụng migration:", ", ".join(applied))
    if not cfg.agent_secret:
        print("CẢNH BÁO: AGENT_SHARED_SECRET trống, API cho Claude bị tắt.")
    if not cfg.google_configured:
        print("Lưu ý: chưa có GOOGLE_CLIENT_ID/SECRET: kết nối YouTube hiển thị 'chưa kết nối' (xem docs/GOOGLE_SETUP.md).")
    jobs.start_scheduler(studio)
    srv = ThreadingHTTPServer((cfg.host, cfg.port), handler)
    srv.daemon_threads = True
    print(f"AI YouTube Studio {VERSION} chạy tại {cfg.public_url} (bind {cfg.host}:{cfg.port}, DB: {'Postgres' if cfg.is_postgres else 'SQLite'})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        studio.stop.set()


if __name__ == "__main__":
    main()
