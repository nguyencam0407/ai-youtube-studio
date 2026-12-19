"""Crypto + auth helpers: token encryption, session cookies, PKCE, constant-time compare."""
import base64
import hashlib
import hmac
import json
import secrets
import time


class TokenCipher:
    """Fernet (AES-128-CBC + HMAC) with a key derived from APP_SECRET_KEY."""

    def __init__(self, secret: str):
        from cryptography.fernet import Fernet

        key = base64.urlsafe_b64encode(hashlib.sha256(("tokens:" + secret).encode()).digest())
        self._f = Fernet(key)

    def encrypt(self, plain: str) -> str:
        return self._f.encrypt(plain.encode()).decode()

    def decrypt(self, token: str) -> str:
        return self._f.decrypt(token.encode()).decode()


def safe_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


class Sessions:
    """Stateless signed session cookie: base64(payload).signature (HMAC-SHA256)."""

    def __init__(self, secret: str, ttl: int = 7 * 86400):
        self._key = hashlib.sha256(("session:" + secret).encode()).digest()
        self.ttl = ttl

    def _sig(self, body: str) -> str:
        return base64.urlsafe_b64encode(hmac.new(self._key, body.encode(), hashlib.sha256).digest()).decode().rstrip("=")

    def issue(self, user: str) -> tuple[str, str]:
        csrf = secrets.token_urlsafe(18)
        body = base64.urlsafe_b64encode(json.dumps({"u": user, "exp": int(time.time()) + self.ttl, "csrf": csrf}).encode()).decode()
        return f"{body}.{self._sig(body)}", csrf

    def verify(self, cookie: str | None) -> dict | None:
        if not cookie or "." not in cookie:
            return None
        body, sig = cookie.rsplit(".", 1)
        if not hmac.compare_digest(sig, self._sig(body)):
            return None
        try:
            data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        except Exception:
            return None
        return data if data.get("exp", 0) > time.time() else None


class RateLimiter:
    """Sliding window per key (login attempts, agent calls)."""

    def __init__(self, limit: int, window: int):
        self.limit, self.window, self.hits = limit, window, {}

    def allow(self, key: str) -> bool:
        t = time.time()
        q = [x for x in self.hits.get(key, []) if t - x < self.window]
        ok = len(q) < self.limit
        if ok:
            q.append(t)
        self.hits[key] = q
        return ok


def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge
