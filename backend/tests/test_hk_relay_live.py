"""The Hong Kong relay with the real programs on this Mac: Caddy (v2.11.9, the same build as Singapore's), HAProxy and
the board itself under uvicorn. Skipped where caddy or haproxy isn't installed.

Singapore's edge is Caddy listening on 127.0.0.1 and ::1 with the Caddyfile block from deploy/hk-relay/caddy_relay.py.
The relay is HAProxy with deploy/hk-relay/haproxy.cfg, pointed at this Caddy and connecting to it over ::1. So
`allow ::1/128` stands for the Hong Kong address, and visitors on 127.0.0.1 stand for everyone else. Three states:
"relay" (the relay trusted), "nobody" (stage1: the block, nobody trusted), "none" (today's Caddyfile, or a rollback,
while the relay still runs)."""
import os
import re
import shutil
import socket
import subprocess
import sys
import time

import pytest

from tests.test_hk_relay import BACKEND, HK, cr, free_port, make_certificates, probe

pytestmark = pytest.mark.skipif(not (shutil.which("caddy") and shutil.which("haproxy")),
                                reason="needs caddy and haproxy installed")
FORGED = probe.FORGED


def wait_port(host, port, proc, seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        if proc.poll() is not None:
            raise RuntimeError(f"{proc.args[0]} exited with {proc.returncode}")
        try:
            with socket.create_connection((host, port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"nothing listening on {host}:{port}")


@pytest.fixture(scope="module")
def board(tmp_path_factory):
    """The board under uvicorn, as in the container (FORWARDED_ALLOW_IPS=*), and a certificate for example.com."""
    tmp = tmp_path_factory.mktemp("relay-live")
    ca, cert, key = make_certificates(tmp)
    port = free_port()
    env = {**os.environ, "APP_DB": str(tmp / "app.db"), "FORWARDED_ALLOW_IPS": "*",
           "COOKIE_KEY": "a2tra2tra2tra2tra2tra2tra2tra2tra2tra2tra2s="}
    app = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.api:app", "--host", "127.0.0.1", "--port", str(port),
                            "--log-level", "warning"], cwd=BACKEND, env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    wait_port("127.0.0.1", port, app)
    yield {"tmp": tmp, "ca": str(ca), "cert": cert, "key": key, "app_port": port}
    app.terminate()
    app.wait(5)


def caddyfile(state, board, port):
    if state == "none":
        options = "{\n}\n"
    else:
        options = cr.relay_block(["8.8.4.4"] if state == "relay" else [])
        options = options.replace("allow 8.8.4.4/32", "allow ::1/128")  # the relay, here
    options = options.replace("{\n", "{\n\tadmin off\n\tauto_https off\n", 1)
    return (options + f"\nhttps://example.com:{port} {{\n\tbind 127.0.0.1 [::1]\n"
            f"\ttls {board['cert']} {board['key']}\n"
            f"\treverse_proxy 127.0.0.1:{board['app_port']} {{\n\t\tflush_interval -1\n\t}}\n}}\n")


def haproxy_cfg(relay_port, caddy_port):
    """deploy/hk-relay/haproxy.cfg itself, pointed at this Caddy: the Ubuntu-only user/chroot lines dropped, only 443."""
    sections, current = [], []
    for line in (HK / "haproxy.cfg").read_text(encoding="utf-8").splitlines(keepends=True):
        if line[:1].isalpha():  # a section starts: global, defaults, frontend …, backend …
            sections.append(current)
            current = []
        current.append(line)
    sections.append(current)
    keep = [s for s in sections if not s or s[0].strip() not in ("frontend http_in", "backend singapore_http")]
    cfg = "".join("".join(s) for s in keep)
    cfg = re.sub(r"^\s*(chroot|user|group) .*\n", "", cfg, flags=re.M)
    cfg = cfg.replace("bind :443", f"bind 127.0.0.1:{relay_port}")
    return cfg.replace(f"{probe.SINGAPORE}:443", f"[::1]:{caddy_port}")


@pytest.fixture
def chain(board):
    procs = []

    def start(state):
        tmp = board["tmp"]
        caddy_port, relay_port = free_port(), free_port()
        (tmp / f"Caddyfile.{state}").write_text(caddyfile(state, board, caddy_port), encoding="utf-8")
        (tmp / "haproxy.cfg").write_text(haproxy_cfg(relay_port, caddy_port), encoding="utf-8")
        env = {**os.environ, "XDG_DATA_HOME": str(tmp / "caddy-data"), "XDG_CONFIG_HOME": str(tmp / "caddy-config")}
        caddy = subprocess.Popen(["caddy", "run", "--config", str(tmp / f"Caddyfile.{state}"), "--adapter", "caddyfile"],
                                 env=env, stdout=subprocess.DEVNULL, stderr=open(tmp / f"caddy.{state}.log", "w"))
        procs.append(caddy)
        wait_port("127.0.0.1", caddy_port, caddy)
        wait_port("::1", caddy_port, caddy)
        relay = subprocess.Popen(["haproxy", "-f", str(tmp / "haproxy.cfg")], stdout=open(tmp / "haproxy.log", "w"),
                                 stderr=subprocess.STDOUT)
        procs.append(relay)
        wait_port("127.0.0.1", relay_port, relay)

        def ask(where, **kw):
            port = caddy_port if where == "direct" else relay_port
            return probe.request(via=f"127.0.0.1:{port}", cafile=board["ca"], timeout=6, **kw)

        def http2(where):
            port = caddy_port if where == "direct" else relay_port
            out = subprocess.run(["curl", "--noproxy", "*", "-sS", "--http2", "--cacert", board["ca"], "-D", "-",
                                  "-o", "/dev/null", "-w", "version=%{http_version}",
                                  "--resolve", f"example.com:{port}:127.0.0.1",
                                  f"https://example.com:{port}/api/auth/address"],
                                 capture_output=True, text=True, timeout=15).stdout
            return out.split("version=")[-1], "alt-svc" in out.lower()

        return ask, http2

    yield start
    for p in procs:
        p.terminate()
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()


def test_relay_trusted_visitors_keep_their_address_and_forgeries_fail(chain):
    ask, http2 = chain("relay")
    assert ask("direct")["address"] == "127.0.0.1"
    forged = ask("direct", proxy_header=FORGED["proxy_direct"])  # a forged header sent straight to Caddy
    assert forged["ok"] and forged["address"] == "127.0.0.1"  # read and dropped
    assert ask("direct", xff=FORGED["xff"])["address"] == "127.0.0.1"  # Caddy replaces X-Forwarded-For
    via = ask("relay")
    assert via["ok"] and via["address"] == "127.0.0.1"  # from HAProxy's PROXY header: the visitor, not the relay (::1)
    assert ask("relay", xff=FORGED["xff"])["address"] == "127.0.0.1"
    through = ask("relay", proxy_header=FORGED["proxy_relay"])  # a forged header sent through the relay
    assert not through["ok"] and through["address"] is None  # junk in front of TLS: no answer at all
    assert http2("direct") == ("2", False) and http2("relay") == ("2", False)  # HTTP/2, no HTTP/3 offered


def test_stage1_believes_nobody_so_relayed_visitors_show_the_relays_address(chain):
    ask, _ = chain("nobody")
    assert ask("direct")["address"] == "127.0.0.1"
    forged = ask("direct", proxy_header=FORGED["proxy_direct"])
    assert forged["ok"] and forged["address"] == "127.0.0.1"
    via = ask("relay")
    assert via["ok"] and via["address"] == "::1"  # the header dropped: the relay's own connection address
    assert not ask("relay", proxy_header=FORGED["proxy_relay"])["ok"]


def test_todays_caddyfile_with_the_relay_running_breaks_relayed_connections_only(chain):
    """Why a rollback stops the relay (or moves mainland visitors off it) before Singapore's block goes."""
    ask, http2 = chain("none")
    assert ask("direct")["address"] == "127.0.0.1"  # direct visitors are fine
    assert not ask("direct", proxy_header=FORGED["proxy_direct"])["ok"]  # without the wrapper a header is junk
    assert not ask("relay")["ok"]  # the relay's header reaches TLS as junk
    version, alt_svc = http2("direct")
    assert version == "2" and alt_svc  # today: HTTP/3 offered (Alt-Svc), which the relay couldn't carry
