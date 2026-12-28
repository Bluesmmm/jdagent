"""Settings come from environment variables so the same code runs locally and in Docker."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]


# A site's way out to the internet: domestic sites (BOSS直聘, 脉脉, 小红书) go through the Hong Kong relay
# (docs/hong-kong-relay.md); overseas sites (LinkedIn, 一亩三分地) go straight out from Singapore.
_PROXY = re.compile(r"^(?:http|socks5)://[A-Za-z0-9.-]+:\d{1,5}$")


def site_proxies(env=None) -> dict[str, str]:
    """{site key: proxy} from SITE_PROXY_<KEY> variables, e.g. SITE_PROXY_MAIMAI=http://192.0.2.20:8888. Values
    that aren't scheme://host:port (http or socks5, no user or password) are left out."""
    env = os.environ if env is None else env
    out = {}
    for name, value in env.items():
        if name.startswith("SITE_PROXY_") and _PROXY.match((value or "").strip()):
            out[name[len("SITE_PROXY_"):].lower()] = value.strip()
    return out


def _read_key_file(path: str | None) -> str | None:
    if not path:
        return None
    try:
        return Path(path).expanduser().read_text(encoding="utf-8").strip() or None
    except FileNotFoundError:
        return None


@dataclass(frozen=True)
class Settings:
    db_path: Path
    glm_api_key: str | None
    glm_base_url: str
    score_model: str
    analysis_model: str
    analysis_fallback_model: str
    http_timeout: float
    llm_timeout: float
    score_workers: int
    feishu_token: str | None
    feishu_app: str | None
    feishu_table: str | None
    browser_cdp: str = "browser:9223"  # host:port of the server's own Chromium (the `browser` container)
    x_bearer_token: str | None = None  # X API app-only token (read access)
    # 邮箱登录: the codes go out over SMTP (port 465 is SSL, others STARTTLS). MAIL_FROM is the sender shown.
    smtp_host: str | None = None
    smtp_port: int = 465
    smtp_user: str | None = None
    smtp_password: str | None = None
    mail_from: str | None = None
    # GitHub 登录: an OAuth app whose callback is <PUBLIC_URL>/api/auth/github/callback.
    github_client_id: str | None = None
    github_client_secret: str | None = None
    public_url: str | None = None  # e.g. https://example.com; otherwise taken from the request
    site_proxies: dict = field(default_factory=dict)  # site key -> proxy its browser contexts use (site_proxies())
    hk_proxy: str | None = None  # http://host:port in Hong Kong, for domestic sites and unreachable careers hosts (net.py)
    memory_model: str = "glm-5.3-flash"  # cheap model for dialogue preference extraction & consolidation


def _http_proxy(value: str | None) -> str | None:
    value = (value or "").strip()
    return value if value.startswith("http://") and _PROXY.match(value) else None


def load_settings() -> Settings:
    # GLM_API_KEY wins; GLM_API_KEY_FILE lets local runs read the standard key from apikey-rate.md.
    key = os.environ.get("GLM_API_KEY") or _read_key_file(os.environ.get("GLM_API_KEY_FILE"))
    return Settings(
        db_path=Path(os.environ.get("APP_DB", BACKEND_DIR / "data" / "app.db")),
        glm_api_key=key,
        glm_base_url=os.environ.get("GLM_BASE_URL", "https://open.bigmodel.cn/api/paas/v4").rstrip("/"),
        score_model=os.environ.get("SCORE_MODEL", "glm-5.3-flash"),
        analysis_model=os.environ.get("ANALYSIS_MODEL", "glm-5.4"),
        analysis_fallback_model=os.environ.get("ANALYSIS_FALLBACK_MODEL", "glm-5.3-flash"),
        http_timeout=float(os.environ.get("HTTP_TIMEOUT", "30")),
        llm_timeout=float(os.environ.get("LLM_TIMEOUT", "120")),
        score_workers=int(os.environ.get("SCORE_WORKERS", "4")),
        # Feishu base authorization code (pt-...), the base id from its URL, and the table id.
        feishu_token=os.environ.get("FEISHU_BASE_TOKEN") or _read_key_file(os.environ.get("FEISHU_TOKEN_FILE")),
        feishu_app=os.environ.get("FEISHU_APP_TOKEN"),
        feishu_table=os.environ.get("FEISHU_TABLE_ID"),
        browser_cdp=os.environ.get("BROWSER_CDP", "browser:9223"),
        x_bearer_token=os.environ.get("X_BEARER_TOKEN") or _read_key_file(os.environ.get("X_TOKEN_FILE")),
        smtp_host=os.environ.get("SMTP_HOST") or None,
        smtp_port=int(os.environ.get("SMTP_PORT") or 465),
        smtp_user=os.environ.get("SMTP_USER") or None,
        smtp_password=os.environ.get("SMTP_PASSWORD") or _read_key_file(os.environ.get("SMTP_PASSWORD_FILE")),
        mail_from=os.environ.get("MAIL_FROM") or os.environ.get("SMTP_USER") or None,
        github_client_id=os.environ.get("GITHUB_CLIENT_ID") or None,
        github_client_secret=os.environ.get("GITHUB_CLIENT_SECRET") or _read_key_file(os.environ.get("GITHUB_SECRET_FILE")),
        public_url=(os.environ.get("PUBLIC_URL") or "").rstrip("/") or None,
        site_proxies=site_proxies(),
        hk_proxy=_http_proxy(os.environ.get("HK_PROXY")),
        memory_model=os.environ.get("MEMORY_MODEL", "glm-5.3-flash"),
    )
