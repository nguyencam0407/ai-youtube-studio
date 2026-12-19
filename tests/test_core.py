"""Tests use a fake network seam for Google (never real credentials) and a temp SQLite DB."""
import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

os.environ["STUDIO_NO_ENV_FILE"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from studio import jobs  # noqa: E402
from studio.config import Config  # noqa: E402
from studio.server import make_app  # noqa: E402
from studio.services import Conflict, Studio, ValidationError  # noqa: E402
from studio.youtube import Google, map_video_status, parse_duration  # noqa: E402


def iso(delta_hours):
    return (datetime.now(timezone.utc) + timedelta(hours=delta_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeGoogle:
    """Scripted responses for the single network seam."""

    def __init__(self):
        self.calls, self.videos = [], {}
        self.refresh_error = False
        self.channel_id = "UC_real_channel_1"
        self.uploaded = 0

    def __call__(self, method, url, headers=None, body=None, timeout=60):
        self.calls.append((method, url.split("?")[0]))
        j = lambda o, st=200: (st, {"content-type": "application/json"}, json.dumps(o).encode())
        if url.startswith("https://oauth2.googleapis.com/token"):
            form = urllib.parse.parse_qs(body.decode())
            if form["grant_type"][0] == "refresh_token" and self.refresh_error:
                return j({"error": "invalid_grant"}, 400)
            return j({"access_token": "AT-" + str(len(self.calls)), "refresh_token": "RT-secret-value", "expires_in": 3600, "scope": getattr(self, "granted_scope", "openid email https://www.googleapis.com/auth/youtube https://www.googleapis.com/auth/youtube.upload")})
        if "openidconnect" in url:
            return j({"sub": "sub-123", "email": "owner@example.com"})
        if "/channels?" in url:
            return j({"items": [{"id": self.channel_id, "snippet": {"title": "Real Channel", "customUrl": "@real", "thumbnails": {"default": {"url": "https://img/x.jpg"}}},
                                 "statistics": {"subscriberCount": "1200", "viewCount": "99000", "videoCount": "3"},
                                 "contentDetails": {"relatedPlaylists": {"uploads": "UU_up"}}}]})
        if "/playlistItems" in url:
            return j({"items": [{"contentDetails": {"videoId": k}} for k in self.videos]})
        if "/upload/youtube/v3/videos" in url and method == "POST":
            return 200, {"location": "https://upload.example/session1", "content-type": "text/plain"}, b""
        if url.startswith("https://upload.example/session1"):
            self.uploaded += 1
            meta = self.last_meta
            vid = "yt_" + str(self.uploaded)
            self.videos[vid] = {"id": vid, "snippet": {"title": meta["snippet"]["title"], "description": "", "publishedAt": iso(-1)},
                                "status": {"privacyStatus": meta["status"]["privacyStatus"], "uploadStatus": "uploaded",
                                           **({"publishAt": meta["status"]["publishAt"]} if "publishAt" in meta["status"] else {})},
                                "statistics": {"viewCount": "5"}, "contentDetails": {"duration": "PT45S"}}
            return j(self.videos[vid], 200)
        if "/youtube/v3/videos?" in url and method == "GET":
            ids = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["id"][0].split(",")
            return j({"items": [self.videos[i] for i in ids if i in self.videos]})
        if "/youtube/v3/videos?" in url and method == "PUT":
            data = json.loads(body)
            self.videos[data["id"]]["status"].update(data["status"])
            return j(self.videos[data["id"]])
        if "youtubeanalytics" in url:
            return j({"rows": [["2026-12-10", 100, 300, 5, 1], ["2026-12-11", 120, 360, 6, 0]]})
        return j({"error": {"message": "unexpected " + url}}, 404)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["PUBLIC_URL"] = "http://localhost:9999"
        self.cfg = Config()
        self.cfg.database_url = "sqlite:///" + str(Path(self.tmp.name) / "t.db")
        self.cfg.app_secret = "unit-test-secret-key-0123456789"
        self.cfg.agent_secret = "agent-secret-for-tests"
        self.cfg.admin_password = "correct horse battery"
        self.cfg.google_client_id, self.cfg.google_client_secret = "cid", "csecret"
        self.cfg.media_dir = Path(self.tmp.name) / "media"
        self.cfg.media_dir.mkdir()
        self.cfg.disable_background = True
        self.fake = FakeGoogle()
        base = Studio(self.cfg)
        base.google = Google(self.cfg, base.database, base.cipher, sleep=lambda s: None, net=self.fake)
        self.st = base
        self.st.database.migrate()

    def tearDown(self):
        self.st.stop.set()
        self.tmp.cleanup()

    def connect_channel(self):
        url = self.st.begin_google()
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["state"][0]
        aid, n = self.st.finish_google("code123", state)
        ch = [c for c in self.st.list_channels(managed=False)][0]
        self.st.select_channels(aid, [ch["id"]])
        return aid, ch["id"]


class TestVideos(Base):
    def setUp(self):
        super().setUp()
        self.ch = self.st.create_local_channel({"title": "Local plan"})

    def test_crud_and_validation(self):
        v = self.st.create_video({"channel_id": self.ch, "title": "  Hello ", "content_type": "short"})
        self.assertEqual(v["title"], "Hello"); self.assertEqual(v["production_status"], "idea")
        v = self.st.update_video(v["id"], {"description": "d", "tags": ["a", "b"], "production_status": "script"})
        self.assertEqual(v["tags"], ["a", "b"])
        with self.assertRaises(ValidationError):
            self.st.create_video({"channel_id": self.ch, "title": "", "content_type": "short"})
        with self.assertRaises(ValidationError):
            self.st.create_video({"channel_id": "nope", "title": "x", "content_type": "short"})
        with self.assertRaises(ValidationError):
            self.st.create_video({"channel_id": self.ch, "title": "x", "content_type": "weird"})
        with self.assertRaises(ValidationError):
            self.st.update_video(v["id"], {"thumbnail_url": "javascript:alert(1)"})
        self.st.delete_video(v["id"])
        self.assertEqual(self.st.list_videos(), [])

    def test_planned_is_not_scheduled_and_manual_yt_states_refused(self):
        v = self.st.create_video({"channel_id": self.ch, "title": "x", "content_type": "long", "production_status": "planned"})
        self.assertEqual(v["production_status"], "planned")
        for bad in ("scheduled", "published"):
            with self.assertRaises(ValidationError):
                self.st.update_video(v["id"], {"production_status": bad})
            with self.assertRaises(ValidationError):
                self.st.create_video({"channel_id": self.ch, "title": "y", "content_type": "long", "production_status": bad})

    def test_filters(self):
        c2 = self.st.create_local_channel({"title": "Other"})
        self.st.create_video({"channel_id": self.ch, "title": "Alpha cats", "content_type": "short"})
        self.st.create_video({"channel_id": c2, "title": "Beta dogs", "content_type": "long"})
        self.assertEqual(len(self.st.list_videos(channel=c2)), 1)
        self.assertEqual(len(self.st.list_videos(ctype="short")), 1)
        self.assertEqual(self.st.list_videos(q="DOGS")[0]["title"], "Beta dogs")

    def test_media_path_traversal_blocked(self):
        with self.assertRaises(ValidationError):
            self.st.create_video({"channel_id": self.ch, "title": "x", "content_type": "short", "video_file_path": "../../etc/passwd"})

    def test_delete_channel_with_videos_refused(self):
        self.st.create_video({"channel_id": self.ch, "title": "x", "content_type": "short"})
        with self.assertRaises(Conflict):
            self.st.delete_channel(self.ch)


class TestTasksAndAgent(Base):
    def setUp(self):
        super().setUp()
        self.ch = self.st.create_local_channel({"title": "C"})
        self.v = self.st.create_video({"channel_id": self.ch, "title": "V", "content_type": "short"})

    def test_idempotent_task(self):
        d = {"idempotency_key": "k1", "kind": "produce", "title": "T", "video_id": self.v["id"]}
        t1, c1 = self.st.create_task(d); t2, c2 = self.st.create_task(d)
        self.assertTrue(c1); self.assertFalse(c2); self.assertEqual(t1["id"], t2["id"])

    def test_task_lifecycle_and_terminal(self):
        t, _ = self.st.create_task({"idempotency_key": "k2", "kind": "render", "title": "T"})
        t = self.st.update_task(t["id"], {"status": "running", "progress": 40})
        self.assertIsNotNone(t["started_at"])
        t = self.st.update_task(t["id"], {"status": "done"})
        self.assertEqual(t["progress"], 100)
        with self.assertRaises(Conflict):
            self.st.update_task(t["id"], {"status": "running"})

    def test_agent_cannot_approve_or_publish(self):
        for bad in ("approved", "planned", "scheduled", "published"):
            with self.assertRaises(ValidationError):
                self.st.update_video(self.v["id"], {"production_status": bad}, actor="agent:claude", agent=True)
        self.st.update_video(self.v["id"], {"production_status": "review"}, actor="agent:claude", agent=True)
        with self.assertRaises(ValidationError):
            self.st.update_video(self.v["id"], {"made_for_kids": True}, actor="agent:claude", agent=True)

    def test_request_upload_requires_human_approval(self):
        t, created = self.st.request_action(self.v["id"], "upload_request", "up-1")
        self.assertEqual(t["status"], "awaiting_approval")
        with self.assertRaises(Conflict):  # agent cannot push it forward itself
            self.st.update_task(t["id"], {"status": "running"})
        t2, created2 = self.st.request_action(self.v["id"], "upload_request", "up-1")
        self.assertFalse(created2)
        self.st.reject_task(t["id"])
        self.assertEqual(self.st.get_task(t["id"])["status"], "cancelled")


class TestYouTubeLogic(Base):
    def test_status_mapping(self):
        sched = {"status": {"privacyStatus": "private", "publishAt": iso(5), "uploadStatus": "processed"}}
        self.assertEqual(map_video_status(sched)["production_status"], "scheduled")
        past = {"status": {"privacyStatus": "private", "publishAt": iso(-5), "uploadStatus": "processed"}}
        self.assertIsNone(map_video_status(past)["production_status"])  # a past time never implies Published
        pub = {"status": {"privacyStatus": "public", "uploadStatus": "processed"}, "snippet": {"publishedAt": "2026-12-01T00:00:00Z"}}
        self.assertEqual(map_video_status(pub)["production_status"], "published")
        self.assertEqual(map_video_status({"status": {"privacyStatus": "private", "uploadStatus": "rejected"}})["production_status"], "failed")
        self.assertEqual(parse_duration("PT1M5S"), 65)

    def test_oauth_stores_encrypted_tokens_and_separates_account_from_channel(self):
        aid, cid = self.connect_channel()
        db = self.st.db()
        tok = db.one("SELECT * FROM oauth_tokens WHERE google_account_id=?", (aid,))
        acc = db.one("SELECT * FROM google_accounts WHERE id=?", (aid,))
        ch = db.one("SELECT * FROM youtube_channels WHERE id=?", (cid,))
        db.close()
        self.assertNotIn("RT-secret-value", tok["refresh_token_enc"])
        self.assertEqual(self.st.cipher.decrypt(tok["refresh_token_enc"]), "RT-secret-value")
        self.assertNotEqual(acc["id"], ch["id"]); self.assertEqual(ch["youtube_channel_id"], "UC_real_channel_1")
        self.assertNotIn("refresh", json.dumps(self.st.list_accounts()))

    def test_missing_youtube_scope_is_rejected_and_not_connected(self):
        self.fake.granted_scope ="openid https://www.googleapis.com/auth/userinfo.email"
        url = self.st.begin_google()
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["state"][0]
        with self.assertRaises(ValidationError):
            self.st.finish_google("c", state)
        self.assertEqual(self.st.list_accounts(), [])

    def test_oauth_state_is_single_use(self):
        url = self.st.begin_google()
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["state"][0]
        self.st.finish_google("c", state)
        with self.assertRaises(ValidationError):
            self.st.finish_google("c", state)
        with self.assertRaises(ValidationError):
            self.st.finish_google("c", "forged")

    def test_revoked_token_marks_account_for_reconnect(self):
        aid, cid = self.connect_channel()
        db = self.st.db(); db.run("UPDATE oauth_tokens SET access_expires_at='2000-01-01T00:00:00Z' WHERE google_account_id=?", (aid,)); db.close()
        self.fake.refresh_error = True
        with self.assertRaises(Exception):
            jobs.sync_channel(self.st, cid)
        ch = [c for c in self.st.list_channels() if c["id"] == cid][0]
        self.assertEqual(ch["connection"], "needs_reauth"); self.assertEqual(ch["sync_status"], "needs_reauth")

    def test_sync_imports_videos_and_analytics(self):
        aid, cid = self.connect_channel()
        self.fake.videos["abc"] = {"id": "abc", "snippet": {"title": "Imported", "publishedAt": "2026-11-01T00:00:00Z"},
                                   "status": {"privacyStatus": "public", "uploadStatus": "processed"}, "statistics": {"viewCount": "42"},
                                   "contentDetails": {"duration": "PT30S"}}
        out = jobs.sync_channel(self.st, cid)
        self.assertEqual(out["videos"], 1); self.assertEqual(out["analytics_days"], 2)
        v = self.st.list_videos()[0]
        self.assertEqual((v["production_status"], v["content_type"], v["view_count"]), ("published", "short", 42))
        d = self.st.dashboard()
        self.assertEqual(d["kpi"]["published"], 1); self.assertEqual(len(d["series"]), 2)

    def test_agent_link_youtube_then_sync_confirms_status(self):
        aid, cid = self.connect_channel()
        v = self.st.create_video({"channel_id": cid, "title": "Own pipeline", "content_type": "short", "production_status": "review"}, agent=True)
        with self.assertRaises(ValidationError):
            self.st.link_youtube(v["id"], "bad id")
        self.fake.videos["AbCdEfGhIj1"] = {"id": "AbCdEfGhIj1", "snippet": {"title": "Own pipeline", "publishedAt": "2026-12-01T00:00:00Z"},
                                           "status": {"privacyStatus": "public", "uploadStatus": "processed"}, "statistics": {"viewCount": "7"},
                                           "contentDetails": {"duration": "PT40S"}}
        jobs.sync_channel(self.st, cid)  # sync imports it first as a separate row
        self.assertEqual(len(self.st.list_videos()), 2)
        linked = self.st.link_youtube(v["id"], "AbCdEfGhIj1")
        self.assertEqual(linked["production_status"], "review")  # Claude never sets Published itself
        self.assertEqual(len(self.st.list_videos()), 1)  # imported duplicate folded in
        jobs.sync_channel(self.st, cid)
        v2 = self.st.get_video(v["id"])
        self.assertEqual((v2["production_status"], v2["view_count"], v2["upload_state"]), ("published", 7, "done"))
        other = self.st.create_video({"channel_id": cid, "title": "Other", "content_type": "short"}, agent=True)
        self.st.link_youtube(other["id"], "ZZZZZZZZZZ1")
        with self.assertRaises(Conflict):
            self.st.link_youtube(other["id"], "AbCdEfGhIj2")

    def _upload_ready(self):
        aid, cid = self.connect_channel()
        (self.cfg.media_dir / "a.mp4").write_bytes(b"x" * 1000)
        v = self.st.create_video({"channel_id": cid, "title": "Up", "content_type": "short", "video_file_path": "a.mp4",
                                  "production_status": "approved", "scheduled_at": iso(48)})
        orig = self.fake.__call__
        fake = self.fake

        def capture(method, url, headers=None, body=None, timeout=60):
            if "/upload/youtube/v3/videos" in url and method == "POST":
                fake.last_meta = json.loads(body)
            if url.startswith("https://upload.example") and method == "PUT" and headers.get("Content-Range", "").startswith("bytes */"):
                return 308, {}, b""
            return orig(method, url, headers, body, timeout)
        self.st.google.net = capture
        return v

    def _wait(self, vid):
        for _ in range(100):
            if self.st.get_video(vid)["upload_state"] in ("done", "failed"):
                return self.st.get_video(vid)
            time.sleep(0.05)
        self.fail("upload timeout")

    def test_upload_sets_scheduled_only_after_youtube_confirms(self):
        v = self._upload_ready()
        jobs.start_upload(self.st, v["id"])
        v = self._wait(v["id"])
        self.assertEqual(v["upload_state"], "done"); self.assertEqual(v["production_status"], "scheduled")
        self.assertEqual(v["youtube_status"], "private"); self.assertTrue(v["youtube_publish_at"])
        self.assertTrue(v["youtube_video_id"])

    def test_upload_without_schedule_stays_private_not_scheduled(self):
        v = self._upload_ready()
        jobs.start_upload(self.st, v["id"], schedule=False)
        v = self._wait(v["id"])
        self.assertEqual(v["production_status"], "approved"); self.assertEqual(v["youtube_status"], "private")

    def test_no_duplicate_upload(self):
        v = self._upload_ready()
        jobs.start_upload(self.st, v["id"])
        self._wait(v["id"])
        with self.assertRaises(Conflict):
            jobs.start_upload(self.st, v["id"])
        self.assertEqual(self.fake.uploaded, 1)

    def test_approved_upload_request_runs_task_to_done(self):
        v = self._upload_ready()
        t, _ = self.st.request_action(v["id"], "upload_request", "up-x")
        self.st.approve_task(t["id"])
        self._wait(v["id"])
        for _ in range(40):
            if self.st.get_task(t["id"])["status"] == "done":
                break
            time.sleep(0.05)
        self.assertEqual(self.st.get_task(t["id"])["status"], "done")

    def test_demo_or_unconnected_channel_cannot_upload_or_sync(self):
        ch = self.st.create_local_channel({"title": "L"})
        (self.cfg.media_dir / "a.mp4").write_bytes(b"x")
        v = self.st.create_video({"channel_id": ch, "title": "x", "content_type": "short", "video_file_path": "a.mp4", "production_status": "approved"})
        with self.assertRaises(Conflict):
            jobs.start_upload(self.st, v["id"])
        with self.assertRaises(Conflict):
            jobs.sync_channel(self.st, ch)


class TestHTTP(Base):
    def setUp(self):
        super().setUp()
        handler, _ = make_app(self.cfg, self.st)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.port = self.srv.server_address[1]
        self.cookie = self.csrf = None

    def tearDown(self):
        self.srv.shutdown(); self.srv.server_close()
        super().tearDown()

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = dict(headers or {})
        if body is not None:
            h["Content-Type"] = "application/json"
        c.request(method, path, json.dumps(body) if body is not None else None, h)
        r = c.getresponse(); raw = r.read(); hd = dict(r.getheaders()); c.close()
        try:
            return r.status, json.loads(raw), hd
        except ValueError:
            return r.status, raw, hd

    def login(self):
        st, js, hd = self.req("POST", "/api/login", {"password": "correct horse battery"})
        self.assertEqual(st, 200)
        self.cookie = hd["Set-Cookie"].split(";")[0]; self.csrf = js["csrf"]

    def ui(self, method, path, body=None):
        return self.req(method, path, body, {"Cookie": self.cookie, "X-CSRF-Token": self.csrf})

    def agent(self, method, path, body=None, token="agent-secret-for-tests"):
        return self.req(method, path, body, {"Authorization": "Bearer " + token})

    def test_ui_requires_login_and_csrf(self):
        self.assertEqual(self.req("GET", "/api/videos")[0], 401)
        self.assertEqual(self.req("POST", "/api/login", {"password": "wrong"})[0], 401)
        self.login()
        self.assertEqual(self.ui("GET", "/api/videos")[0], 200)
        self.assertEqual(self.req("POST", "/api/channels", {"title": "x"}, {"Cookie": self.cookie})[0], 403)  # no CSRF header
        self.assertEqual(self.ui("POST", "/api/channels", {"title": "x"})[0], 201)
        st, html, hd = self.req("GET", "/")
        self.assertEqual(st, 200); self.assertIn("Content-Security-Policy", hd)

    def test_agent_api_auth_validation_and_idempotency(self):
        self.login()
        cid = self.ui("POST", "/api/channels", {"title": "Chan"})[1]["id"]
        self.assertEqual(self.agent("GET", "/api/agent/ping", token="bad")[0], 401)
        self.assertEqual(self.req("GET", "/api/agent/ping")[0], 401)
        self.assertEqual(self.agent("GET", "/api/agent/ping")[0], 200)
        body = {"idempotency_key": "idea-1", "channel_id": cid, "title": "Idea A", "content_type": "short"}
        s1, v1, _ = self.agent("POST", "/api/agent/videos", body)
        s2, v2, _ = self.agent("POST", "/api/agent/videos", body)
        self.assertEqual((s1, s2), (201, 200)); self.assertEqual(v1["id"], v2["id"]); self.assertTrue(v2["duplicate"])
        self.assertEqual(len(self.ui("GET", "/api/videos")[1]["videos"]), 1)
        self.assertEqual(self.agent("POST", "/api/agent/videos", {**body, "idempotency_key": "i2", "title": ""})[0], 422)
        self.assertEqual(self.agent("PATCH", f"/api/agent/videos/{v1['id']}", {"production_status": "published"})[0], 422)
        self.assertEqual(self.agent("PATCH", f"/api/agent/videos/{v1['id']}", {"title": "New title", "production_status": "script"})[0], 200)
        s, t, _ = self.agent("POST", f"/api/agent/videos/{v1['id']}/request-upload", {"idempotency_key": "r1"})
        self.assertEqual((s, t["status"]), (201, "awaiting_approval"))
        self.assertEqual(self.agent("PATCH", f"/api/agent/tasks/{t['id']}", {"status": "done"})[0], 409)

    def test_login_rate_limit(self):
        codes = [self.req("POST", "/api/login", {"password": "bad"})[0] for _ in range(12)]
        self.assertEqual(codes[-1], 429)

    def test_callback_without_login_redirects(self):
        st, _, hd = self.req("GET", "/api/integrations/google/callback?code=x&state=y")
        self.assertEqual(st, 302); self.assertIn("auth=required", hd["Location"])

    def test_sse_stream_delivers_events(self):
        self.login()
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request("GET", "/api/events", headers={"Cookie": self.cookie})
        r = c.getresponse()
        self.assertEqual(r.status, 200)
        r.fp.readline()  # retry line
        time.sleep(0.2)
        self.st.bus.publish("videos", {"id": "z"})
        buf = b""
        for _ in range(6):
            buf += r.fp.readline()
            if b"videos" in buf:
                break
        c.close()
        self.assertIn(b"event: videos", buf)


if __name__ == "__main__":
    unittest.main(verbosity=2)
