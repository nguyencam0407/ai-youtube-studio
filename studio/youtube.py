"""Google OAuth 2.0 + YouTube Data API v3 + YouTube Analytics API client.

Nothing here fabricates data: every function either calls Google or raises.
`transport` is the single network seam (tests replace it with a fake).
"""
import http.client
import json
import re
import threading
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

from .db import now

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
THUMB_URL = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"
ANALYTICS_URL = "https://youtubeanalytics.googleapis.com/v2/reports"
SCOPES = [
    "openid",
    "email",
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]


class YouTubeError(Exception):
    def __init__(self, status, reason="", message=""):
        super().__init__(f"{status} {reason} {message}".strip())
        self.status, self.reason, self.message = status, reason, message


class QuotaExceeded(YouTubeError):
    pass


class AuthRevoked(YouTubeError):
    pass


def transport(method, url, headers=None, body=None, timeout=60):
    """Return (status, lowercase-headers dict, bytes). Uses http.client so 308 is not auto-followed."""
    u = urllib.parse.urlsplit(url)
    cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    conn = cls(u.netloc, timeout=timeout)
    try:
        path = u.path + ("?" + u.query if u.query else "")
        conn.request(method, path, body=body, headers=headers or {})
        r = conn.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    finally:
        conn.close()


class Google:
    """Wraps transport with token handling, retry/backoff, and error classification."""

    def __init__(self, cfg, database, cipher, sleep=time.sleep, net=None):
        self.cfg, self.database, self.cipher, self.sleep = cfg, database, cipher, sleep
        self.net = net or (lambda *a, **k: transport(*a, **k))
        self._locks, self._guard = {}, threading.Lock()

    # ---------------- OAuth ----------------
    def auth_url(self, state: str, challenge: str, login_hint: str | None = None) -> str:
        q = {
            "client_id": self.cfg.google_client_id,
            "redirect_uri": self.cfg.google_redirect_uri,
            "response_type": "code",
            "scope": " ".join(SCOPES),
            "access_type": "offline",
            "prompt": "consent select_account",  # always yield refresh_token + let user pick the brand account
            "include_granted_scopes": "true",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        if login_hint:
            q["login_hint"] = login_hint
        return AUTH_URL + "?" + urllib.parse.urlencode(q)

    def _form(self, url, data):
        body = urllib.parse.urlencode(data).encode()
        st, _, raw = self.net("POST", url, {"Content-Type": "application/x-www-form-urlencoded"}, body)
        try:
            return st, json.loads(raw or b"{}")
        except ValueError:
            return st, {}

    def exchange_code(self, code: str, verifier: str) -> dict:
        st, js = self._form(TOKEN_URL, {
            "code": code, "client_id": self.cfg.google_client_id, "client_secret": self.cfg.google_client_secret,
            "redirect_uri": self.cfg.google_redirect_uri, "grant_type": "authorization_code", "code_verifier": verifier})
        if st != 200:
            raise YouTubeError(st, js.get("error", "oauth"), js.get("error_description", ""))
        return js

    def userinfo(self, access_token: str) -> dict:
        st, _, raw = self.net("GET", USERINFO_URL, {"Authorization": "Bearer " + access_token})
        if st != 200:
            raise YouTubeError(st, "userinfo")
        return json.loads(raw)

    def store_tokens(self, db, account_id: str, tok: dict):
        exp = (datetime.now(timezone.utc) + timedelta(seconds=int(tok.get("expires_in", 3600)))).strftime("%Y-%m-%dT%H:%M:%SZ")
        row = db.one("SELECT refresh_token_enc FROM oauth_tokens WHERE google_account_id=?", (account_id,))
        refresh_enc = self.cipher.encrypt(tok["refresh_token"]) if tok.get("refresh_token") else (row or {}).get("refresh_token_enc")
        access_enc = self.cipher.encrypt(tok["access_token"])
        if row:
            db.run("UPDATE oauth_tokens SET refresh_token_enc=?, access_token_enc=?, access_expires_at=?, updated_at=? WHERE google_account_id=?",
                   (refresh_enc, access_enc, exp, now(), account_id))
        else:
            db.run("INSERT INTO oauth_tokens(google_account_id, refresh_token_enc, access_token_enc, access_expires_at, updated_at) VALUES (?,?,?,?,?)",
                   (account_id, refresh_enc, access_enc, exp, now()))

    def revoke(self, account_id: str):
        db = self.database.connect()
        try:
            row = db.one("SELECT refresh_token_enc FROM oauth_tokens WHERE google_account_id=?", (account_id,))
            if row and row["refresh_token_enc"]:
                try:
                    self._form(REVOKE_URL, {"token": self.cipher.decrypt(row["refresh_token_enc"])})
                except Exception:
                    pass  # best effort; local tokens are deleted regardless
            db.run("DELETE FROM oauth_tokens WHERE google_account_id=?", (account_id,))
        finally:
            db.close()

    def access_token(self, account_id: str, force: bool = False) -> str:
        with self._guard:
            lock = self._locks.setdefault(account_id, threading.Lock())
        with lock:
            db = self.database.connect()
            try:
                acc = db.one("SELECT status FROM google_accounts WHERE id=?", (account_id,))
                if not acc:
                    raise AuthRevoked(401, "no_account", "Tài khoản Google không tồn tại")
                row = db.one("SELECT * FROM oauth_tokens WHERE google_account_id=?", (account_id,))
                if not row or not row["refresh_token_enc"]:
                    self._mark(db, account_id, "needs_reauth", "Thiếu refresh token")
                    raise AuthRevoked(401, "no_token", "Cần kết nối lại")
                if not force and row["access_token_enc"] and row["access_expires_at"]:
                    left = datetime.strptime(row["access_expires_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)
                    if left.total_seconds() > 90:
                        return self.cipher.decrypt(row["access_token_enc"])
                st, js = self._form(TOKEN_URL, {
                    "client_id": self.cfg.google_client_id, "client_secret": self.cfg.google_client_secret,
                    "refresh_token": self.cipher.decrypt(row["refresh_token_enc"]), "grant_type": "refresh_token"})
                if st != 200:
                    if js.get("error") == "invalid_grant":
                        self._mark(db, account_id, "revoked", "Quyền truy cập đã bị thu hồi hoặc hết hạn")
                        raise AuthRevoked(st, "invalid_grant", "Token bị thu hồi/hết hạn: hãy kết nối lại")
                    raise YouTubeError(st, js.get("error", "refresh"), js.get("error_description", ""))
                self.store_tokens(db, account_id, js)
                self._mark(db, account_id, "connected", None)
                return js["access_token"]
            finally:
                db.close()

    @staticmethod
    def _mark(db, account_id, status, err):
        db.run("UPDATE google_accounts SET status=?, last_error=?, updated_at=? WHERE id=?", (status, err, now(), account_id))

    # ---------------- generic API call ----------------
    def call(self, account_id, method, url, params=None, json_body=None, raw_body=None, headers=None, retries=4, ok=(200, 201, 204)):
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        refreshed = False
        for attempt in range(retries + 1):
            h = {"Authorization": "Bearer " + self.access_token(account_id, force=False), **(headers or {})}
            body = raw_body
            if json_body is not None:
                body = json.dumps(json_body).encode()
                h["Content-Type"] = "application/json; charset=UTF-8"
            st, rh, raw = self.net(method, url, h, body)
            if st in ok:
                return json.loads(raw) if raw and rh.get("content-type", "").startswith("application/json") else {"_raw": raw, "_headers": rh}
            reason, msg = _err(raw)
            if st == 401 and not refreshed:
                refreshed = True
                self.access_token(account_id, force=True)
                continue
            if st == 403 and reason in ("quotaExceeded", "dailyLimitExceeded"):
                raise QuotaExceeded(st, reason, msg)
            if st in (429, 500, 502, 503, 504) or (st == 403 and reason in ("rateLimitExceeded", "userRateLimitExceeded")):
                if attempt < retries:
                    self.sleep(min(30, 2 ** attempt))
                    continue
            if st == 401:
                raise AuthRevoked(st, reason or "unauthorized", msg)
            raise YouTubeError(st, reason, msg)
        raise YouTubeError(0, "retries_exhausted")

    # ---------------- Data API ----------------
    def my_channels(self, account_id):
        res = self.call(account_id, "GET", API + "/channels", {"part": "snippet,statistics,contentDetails", "mine": "true", "maxResults": 50})
        return res.get("items", [])

    def uploads(self, account_id, playlist_id, max_pages=10):
        ids, token = [], None
        for _ in range(max_pages):
            p = {"part": "contentDetails", "playlistId": playlist_id, "maxResults": 50}
            if token:
                p["pageToken"] = token
            res = self.call(account_id, "GET", API + "/playlistItems", p)
            ids += [i["contentDetails"]["videoId"] for i in res.get("items", [])]
            token = res.get("nextPageToken")
            if not token:
                break
        return ids

    def videos(self, account_id, ids):
        out = []
        for i in range(0, len(ids), 50):
            res = self.call(account_id, "GET", API + "/videos", {"part": "snippet,status,statistics,contentDetails,processingDetails", "id": ",".join(ids[i:i + 50])})
            out += res.get("items", [])
        return out

    def update_publish_at(self, account_id, video_resource, publish_at_iso):
        """videos.update(part=status): must resend the whole status part."""
        status = {"privacyStatus": "private", "publishAt": publish_at_iso,
                  "selfDeclaredMadeForKids": video_resource["status"].get("selfDeclaredMadeForKids", False)}
        return self.call(account_id, "PUT", API + "/videos", {"part": "status"}, json_body={"id": video_resource["id"], "status": status})

    def update_snippet(self, account_id, video_resource, title, description, tags):
        sn = dict(video_resource["snippet"])
        sn.update({"title": title, "description": description, "tags": tags})
        sn.pop("thumbnails", None)
        return self.call(account_id, "PUT", API + "/videos", {"part": "snippet"}, json_body={"id": video_resource["id"], "snippet": sn})

    def set_thumbnail(self, account_id, video_id, data: bytes, mime="image/jpeg"):
        return self.call(account_id, "POST", THUMB_URL, {"videoId": video_id, "uploadType": "media"}, raw_body=data, headers={"Content-Type": mime})

    def upload_video(self, account_id, meta: dict, path, mime="video/*", chunk=8 * 1024 * 1024, progress=None):
        """Resumable upload. Returns the created video resource. Resumes after transient failures."""
        import os

        size = os.path.getsize(path)
        h = {"X-Upload-Content-Length": str(size), "X-Upload-Content-Type": mime}
        res = self.call(account_id, "POST", UPLOAD_URL, {"uploadType": "resumable", "part": "snippet,status"}, json_body=meta, headers=h)
        loc = res["_headers"].get("location")
        if not loc:
            raise YouTubeError(0, "no_upload_url", "YouTube không trả về upload URL")
        sent, fails = 0, 0
        with open(path, "rb") as f:
            while sent < size:
                f.seek(sent)
                data = f.read(chunk)
                end = sent + len(data) - 1
                hdr = {"Content-Length": str(len(data)), "Content-Range": f"bytes {sent}-{end}/{size}",
                       "Authorization": "Bearer " + self.access_token(account_id)}
                try:
                    st, rh, raw = self.net("PUT", loc, hdr, data, timeout=300)
                except OSError:
                    st, rh, raw = 503, {}, b""
                if st in (200, 201):
                    if progress:
                        progress(100)
                    return json.loads(raw)
                if st == 308:
                    rng = rh.get("range")  # "bytes=0-N"
                    sent = int(rng.split("-")[1]) + 1 if rng else sent
                    fails = 0
                    if progress:
                        progress(min(99, int(sent * 100 / size)))
                    continue
                if st in (500, 502, 503, 504) or st == 0:
                    fails += 1
                    if fails > 5:
                        raise YouTubeError(st, "upload_failed", "Upload thất bại sau nhiều lần thử")
                    self.sleep(min(30, 2 ** fails))
                    # ask the server how much it has
                    st2, rh2, _ = self.net("PUT", loc, {"Content-Length": "0", "Content-Range": f"bytes */{size}", "Authorization": hdr["Authorization"]}, b"")
                    if st2 == 308:
                        rng = rh2.get("range")
                        sent = int(rng.split("-")[1]) + 1 if rng else 0
                    continue
                reason, msg = _err(raw)
                if st == 403 and reason in ("quotaExceeded", "dailyLimitExceeded"):
                    raise QuotaExceeded(st, reason, msg)
                raise YouTubeError(st, reason, msg)
        raise YouTubeError(0, "upload_incomplete")

    # ---------------- Analytics API ----------------
    def analytics_daily(self, account_id, start, end):
        res = self.call(account_id, "GET", ANALYTICS_URL, {
            "ids": "channel==MINE", "startDate": start, "endDate": end, "dimensions": "day", "sort": "day",
            "metrics": "views,estimatedMinutesWatched,subscribersGained,subscribersLost"})
        return res.get("rows", [])


def _err(raw: bytes):
    try:
        e = json.loads(raw)["error"]
        return (e.get("errors") or [{}])[0].get("reason", e.get("status", "")), e.get("message", "")
    except Exception:
        return "", ""


# ---------------- pure mapping logic (unit-tested) ----------------
def parse_duration(iso: str | None) -> int:
    m = re.fullmatch(r"P(?:\d+D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso or "")
    if not m:
        return 0
    h, mi, s = (int(x or 0) for x in m.groups())
    return h * 3600 + mi * 60 + s


def map_video_status(res: dict, now_dt=None) -> dict:
    """Translate a YouTube video resource into internal fields. YouTube is the authority:
    SCHEDULED requires private + a future publishAt; PUBLISHED requires privacyStatus == public."""
    now_dt = now_dt or datetime.now(timezone.utc)
    st = res.get("status", {})
    privacy, upload = st.get("privacyStatus"), st.get("uploadStatus")
    publish_at = st.get("publishAt")
    out = {"youtube_status": privacy or "unknown", "youtube_publish_at": publish_at, "production_status": None, "published_at": None}
    if upload in ("rejected", "failed"):
        out.update(youtube_status=upload, production_status="failed")
    elif privacy == "private" and publish_at and _parse(publish_at) > now_dt:
        out["production_status"] = "scheduled"
    elif privacy == "public" and upload == "processed" or (privacy == "public" and upload == "uploaded"):
        out["production_status"] = "published"
        out["published_at"] = (res.get("snippet") or {}).get("publishedAt")
    elif upload in ("uploaded",) and privacy in ("private", "unlisted"):
        out["youtube_status"] = privacy + "_processing" if res.get("processingDetails", {}).get("processingStatus") == "processing" else privacy
    return out


def _parse(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))
