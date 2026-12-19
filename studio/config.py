"""Configuration from environment variables (and an optional local .env file)."""
import os
import re
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _parse_env_file(path: Path) -> dict:
    out = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def ensure_local_env(path: Path | None = None) -> None:
    """Local dev convenience: create .env with random secrets if missing. Never used in hosting
    (hosting platforms provide real environment variables)."""
    path = path or ROOT / ".env"
    if os.environ.get("STUDIO_NO_ENV_FILE") == "1":
        return
    if not path.exists():
        example = ROOT / ".env.example"
        path.write_text(example.read_text(encoding="utf-8") if example.exists() else "", encoding="utf-8")
    text = path.read_text(encoding="utf-8")
    changed = False
    for key in ("APP_SECRET_KEY", "AGENT_SHARED_SECRET"):
        m = re.search(rf"^{key}=(.*)$", text, re.M)
        if m is None:
            text += f"\n{key}={secrets.token_urlsafe(32)}\n"
            changed = True
        elif not m.group(1).strip():
            text = text.replace(m.group(0), f"{key}={secrets.token_urlsafe(32)}")
            changed = True
    if changed:
        path.write_text(text, encoding="utf-8")


def load() -> "Config":
    for k, v in _parse_env_file(ROOT / ".env").items():
        os.environ.setdefault(k, v)
    return Config()


class Config:
    def __init__(self):
        e = os.environ.get
        self.host = e("HOST", "127.0.0.1")
        self.port = int(e("PORT", "8765"))  # hosting platforms inject PORT
        self.public_url = e("PUBLIC_URL", f"http://localhost:{self.port}").rstrip("/")
        self.database_url = e("DATABASE_URL", "")  # postgresql://... (Supabase) or sqlite:///path
        if not self.database_url:
            self.database_url = "sqlite:///" + str(ROOT / "data" / "studio.db")
        self.app_secret = e("APP_SECRET_KEY", "")
        self.agent_secret = e("AGENT_SHARED_SECRET", "")
        self.admin_email = e("ADMIN_EMAIL", "")
        self.admin_password = e("ADMIN_PASSWORD", "")
        self.google_client_id = e("GOOGLE_CLIENT_ID", "")
        self.google_client_secret = e("GOOGLE_CLIENT_SECRET", "")
        self.google_redirect_uri = e("GOOGLE_REDIRECT_URI", self.public_url + "/api/integrations/google/callback")
        self.sync_interval_min = int(e("SYNC_INTERVAL_MIN", "30"))
        self.media_dir = Path(e("MEDIA_DIR", str(ROOT / "media"))).resolve()
        self.default_category_id = e("YOUTUBE_CATEGORY_ID", "22")
        self.demo_mode = e("STUDIO_DEMO", "0") == "1"
        self.disable_background = e("DISABLE_BACKGROUND", "0") == "1"
        self.secure_cookie = self.public_url.startswith("https://")

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith(("postgres://", "postgresql://"))

    @property
    def google_configured(self) -> bool:
        return bool(self.google_client_id and self.google_client_secret)

    def validate(self) -> list[str]:
        """Return fatal configuration problems."""
        errs = []
        if len(self.app_secret) < 16:
            errs.append("APP_SECRET_KEY thiếu hoặc quá ngắn (>=16 ký tự).")
        if not self.admin_password or len(self.admin_password) < 8:
            errs.append("ADMIN_PASSWORD thiếu hoặc quá ngắn (>=8 ký tự): website cần mật khẩu quản trị.")
        return errs
