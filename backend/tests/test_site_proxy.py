"""脉脉 through the Hong Kong relay. The board's browser contexts for a site with a proxy (config.site_proxies) go out
through it, both the live login view and the 9:30 / 15:30 look; other sites' contexts go straight out. The Hong Kong
side (deploy/hk-relay/setup-proxy.sh) only installs and configures tinyproxy, for the Singapore server alone.

The Singapore server's address can't reach mainland China (2026-12-22: maimai.cn's only address, 116.205.76.100, and
114.114.114.114 both time out from there), and 脉脉 only has servers there."""
import re
import subprocess

import pytest
from fastapi.testclient import TestClient

from app import db
from app.browser import DOWN, BrowserError, context_params, plain_error
from app.config import load_settings, site_proxies
from tests.test_hk_relay import HK, ROOT, code_lines, cr, probe

RELAY_PROXY = "http://192.0.2.20:8888"
SETUP = HK / "setup-proxy.sh"


# ---------- the board ----------
def test_site_proxies_come_from_the_environment_and_odd_values_are_left_out():
    env = {"SITE_PROXY_MAIMAI": f" {RELAY_PROXY} ", "SITE_PROXY_LINKEDIN": "socks5://10.0.0.2:1080",
           "SITE_PROXY_BOSS": "http://user:secret@1.2.3.4:8888",  # no passwords in an address
           "SITE_PROXY_A": "https://1.2.3.4:443", "SITE_PROXY_B": "http://1.2.3.4", "SITE_PROXY_C": "",
           "OTHER_PROXY": RELAY_PROXY}
    assert site_proxies(env) == {"maimai": RELAY_PROXY, "linkedin": "socks5://10.0.0.2:1080"}


def test_a_context_with_a_proxy_asks_the_browser_for_it():
    assert context_params() == {"disposeOnDetach": False}
    assert context_params(RELAY_PROXY) == {"disposeOnDetach": False, "proxyServer": RELAY_PROXY}


def test_the_agent_opens_domestic_sites_through_the_proxy_and_overseas_straight(monkeypatch):
    from app import agent_run, browser

    calls = []

    def fake_call(base, method, params=None, timeout=10.0):
        calls.append((method, params))
        return {"browserContextId": f"ctx-{len(calls)}"}

    monkeypatch.setattr(browser, "browser_call", fake_call)
    monkeypatch.setattr(agent_run, "devtools_url", lambda settings: "http://cdp")
    for key in ("BOSS", "MAIMAI", "XHS"):
        monkeypatch.setenv(f"SITE_PROXY_{key}", RELAY_PROXY)
    for key in ("LINKEDIN", "1P3A"):
        monkeypatch.delenv(f"SITE_PROXY_{key}", raising=False)
    server = agent_run.ServerBrowser(load_settings())
    for site in ("boss", "maimai", "xhs", "linkedin", "1p3a"):
        server.context([], site)
    made = [params for method, params in calls if method == "Target.createBrowserContext"]
    assert made == [
        {"disposeOnDetach": False, "proxyServer": RELAY_PROXY},
        {"disposeOnDetach": False, "proxyServer": RELAY_PROXY},
        {"disposeOnDetach": False, "proxyServer": RELAY_PROXY},
        {"disposeOnDetach": False},
        {"disposeOnDetach": False},
    ]


@pytest.fixture
def signed_in(tmp_path, monkeypatch):
    from app import api
    from app.auth import Throttle, create_user

    monkeypatch.setenv("APP_DB", str(tmp_path / "p.db"))
    for key in ("BOSS", "MAIMAI", "XHS"):
        monkeypatch.setenv(f"SITE_PROXY_{key}", RELAY_PROXY)
    for key in ("LINKEDIN", "1P3A"):
        monkeypatch.delenv(f"SITE_PROXY_{key}", raising=False)
    monkeypatch.setattr(api, "throttle", Throttle())
    conn = db.connect(tmp_path / "p.db")
    create_user(conn, "owner", "owner-password", admin=True)
    conn.close()
    client = TestClient(api.app)
    assert client.post("/api/auth/login", json={"username": "owner", "password": "owner-password"}).status_code == 200
    return client, api


def test_the_live_login_view_opens_domestic_sites_through_the_proxy(signed_in, monkeypatch):
    client, api = signed_in
    made = []

    async def fake_call(base, method, params=None, timeout=10.0):
        if method == "Target.createBrowserContext":
            made.append(params)
        return {"browserContextId": "ctx-1"}

    async def no_page(base, url, context=None):
        raise BrowserError("测试里没有浏览器")

    monkeypatch.setattr(api, "devtools_url", lambda settings: "http://cdp")
    monkeypatch.setattr(api, "abrowser_call", fake_call)
    monkeypatch.setattr(api.LiveSession, "open", no_page)
    for site in ("boss", "maimai", "xhs", "linkedin", "1p3a"):
        with client.websocket_connect(f"/api/browser/{site}/live?mode=login") as live:
            assert live.receive_json() == {"type": "error", "message": "测试里没有浏览器"}
    assert made == [
        {"disposeOnDetach": False, "proxyServer": RELAY_PROXY},
        {"disposeOnDetach": False, "proxyServer": RELAY_PROXY},
        {"disposeOnDetach": False, "proxyServer": RELAY_PROXY},
        {"disposeOnDetach": False},
        {"disposeOnDetach": False},
    ]


def test_the_login_view_never_shows_the_browsers_own_words():
    """Method names and net::ERR_… are for the log; the page gets a plain sentence."""
    assert plain_error(BrowserError("Target.createTarget: Failed to open a new tab")) == DOWN
    assert plain_error(BrowserError("页面无法打开：net::ERR_TUNNEL_CONNECTION_FAILED")) == DOWN
    assert plain_error(BrowserError("页面连接已中断")) == "页面连接已中断"


# ---------- the settings in the repo agree with each other ----------
def test_maimai_goes_to_the_relay_the_singapore_server_trusts_on_the_port_its_proxy_listens_on():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    proxy = re.search(r"^\s*SITE_PROXY_MAIMAI:\s*(\S+)\s*$", compose, re.M).group(1)
    host, port = re.fullmatch(r"http://([\d.]+):(\d+)", proxy).groups()
    assert cr.trusted((ROOT / "deploy" / "Caddyfile").read_text(encoding="utf-8")) == [f"{host}/32"]
    script = SETUP.read_text(encoding="utf-8")
    assert re.search(r"^PORT=(\d+)$", script, re.M).group(1) == port
    assert re.search(r"^SINGAPORE=([\d.]+)$", script, re.M).group(1) == probe.SINGAPORE
    assert re.search(r"^\s*SITE_PROXY_BOSS:\s*(\S+)\s*$", compose, re.M).group(1) == proxy
    assert re.search(r"^\s*SITE_PROXY_XHS:\s*(\S+)\s*$", compose, re.M).group(1) == proxy
    assert not re.search(r"^\s*SITE_PROXY_(LINKEDIN|1P3A):", compose, re.M)  # overseas sites go direct from Singapore
    assert re.search(r"^\s*HK_PROXY:\s*(\S+)\s*$", compose, re.M).group(1) == proxy  # domestic HTTP sites: same way out


# ---------- the Hong Kong side ----------
def test_setup_proxy_installs_tinyproxy_only_and_leaves_every_security_setting_alone():
    subprocess.run(["bash", "-n", str(SETUP)], check=True)
    code = code_lines(SETUP)
    for word in ("ufw", "iptables", "nft ", "sshd", "ssh.service", "authorized_keys", "PasswordAuthentication",
                 "PermitRootLogin", "passwd", "ssh-keygen", "useradd", "usermod", "sysctl", "unattended", "chmod 777"):
        assert word not in code, word
    assert re.findall(r"apt-get install\S*\s+.*", code) == ["apt-get install -y -q tinyproxy"]
    assert code.index("cp -p \"$CONF\" \"$ORIGINAL\"") < code.index("install -m 644 \"$new\" \"$CONF\"")
    assert 'install -m 644 "$ORIGINAL" "$CONF"' in code  # put back when it doesn't start


DEBIAN_DEFAULT = """##
## tinyproxy.conf -- tinyproxy daemon configuration file
##
User tinyproxy
Group tinyproxy
Port 8888
#Listen 192.168.0.1
#Bind 192.168.0.1
Timeout 600
DefaultErrorFile "/usr/share/tinyproxy/default.html"
StatFile "/usr/share/tinyproxy/stats.html"
LogFile "/var/log/tinyproxy/tinyproxy.log"
LogLevel Info
PidFile "/run/tinyproxy/tinyproxy.pid"
MaxClients 100
Allow 127.0.0.1
Allow ::1
ViaProxyName "tinyproxy"
ConnectPort 443
ConnectPort 563
"""


def test_the_proxy_config_keeps_the_packages_own_settings_and_lets_only_singapore_in(tmp_path):
    """The script's own filter and block, run on a config shaped like the package's (Debian / Ubuntu 1.11)."""
    script = SETUP.read_text(encoding="utf-8")
    pattern = re.search(r"grep -vE '([^']+)'", script).group(1)
    block = re.search(r'cat >> "\$new" <<EOF\n(.*?)\nEOF\n', script, re.S).group(1)
    block = block.replace("$PORT", "8888").replace("$SINGAPORE", probe.SINGAPORE)
    base = tmp_path / "tinyproxy.conf"
    base.write_text(DEBIAN_DEFAULT, encoding="utf-8")
    kept = subprocess.run(["grep", "-vE", pattern, str(base)], capture_output=True, text=True, check=True).stdout
    conf = kept + "\n" + block + "\n"
    lines = [l.strip() for l in conf.splitlines() if l.strip() and not l.lstrip().startswith("#")]
    for own in ('User tinyproxy', 'Group tinyproxy', 'PidFile "/run/tinyproxy/tinyproxy.pid"',
                'LogFile "/var/log/tinyproxy/tinyproxy.log"', 'LogLevel Info'):
        assert own in lines, own
    directive = lambda name: [l for l in lines if l.split()[0] == name]  # noqa: E731
    assert directive("Allow") == ["Allow 127.0.0.1", f"Allow {probe.SINGAPORE}"]
    assert directive("ConnectPort") == ["ConnectPort 443"]
    assert directive("Port") == ["Port 8888"] and directive("Timeout") == ["Timeout 600"]
    assert directive("MaxClients") == ["MaxClients 50"] and directive("DisableViaHeader") == ["DisableViaHeader Yes"]
    assert not directive("Listen") and not directive("Upstream") and not directive("BasicAuth")
