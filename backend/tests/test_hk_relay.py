"""The Hong Kong relay (deploy/hk-relay/, docs/hong-kong-relay.md), checked here without touching any server: the
configs, the Caddyfile change and its rollback, the PROXY v2 header, the real uvicorn's X-Forwarded-For handling, and
the probe's checks against a local stand-in of the whole chain (visitor → relay → Singapore's edge → board).

The stand-in edge does what Caddy v2.11.9's proxy_protocol listener wrapper does with go-proxyproto v0.15.0 (read from
their source, 2026-12-21): a PROXY header from an `allow` address is used; one from anyone else is read and dropped
(fallback_policy ignore); without the wrapper a header is junk in front of TLS. It is a model, not Caddy: the real one
is checked on the server, a step at a time, as docs/hong-kong-relay.md describes."""
import http.client
import importlib.util
import ipaddress
import json
import os
import re
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HK = ROOT / "deploy" / "hk-relay"
BACKEND = ROOT / "backend"


def load(name):
    spec = importlib.util.spec_from_file_location(name, HK / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cr = load("caddy_relay")
probe = load("relay_probe")


def code_lines(path):
    """The file without its comments, for checking what it actually does."""
    return "\n".join(l.split("#")[0] for l in path.read_text(encoding="utf-8").splitlines()
                     if not l.lstrip().startswith("#"))


# ---------- the files ----------
def test_haproxy_only_passes_tcp_through_with_the_visitors_address():
    lines = [l.strip() for l in code_lines(HK / "haproxy.cfg").splitlines() if l.strip()]
    assert "mode tcp" in lines and not any(l.startswith("mode http") for l in lines)
    assert "bind :443" in lines and "bind :80" in lines
    assert f"server singapore {probe.SINGAPORE}:443 send-proxy-v2" in lines
    assert f"server singapore {probe.SINGAPORE}:80 send-proxy-v2" in lines
    tokens = {t for l in lines for t in l.split()}
    assert not tokens & {"ssl", "crt", "ca-file", "http-request", "http-response"}  # never decrypts or rewrites
    assert "timeout tunnel 1h" in lines  # long streams: Ask Me replies, the live login view


def test_setup_installs_haproxy_only_and_leaves_every_security_setting_alone():
    subprocess.run(["bash", "-n", str(HK / "setup.sh")], check=True)
    code = code_lines(HK / "setup.sh")
    for word in ("sshd", "ssh.service", "systemctl reload ssh", "authorized_keys", "PasswordAuthentication",
                 "PermitRootLogin", "ufw", "iptables", "nft ", "passwd", "unattended", "firewall", "ssh-keygen",
                 "sysctl", "useradd", "usermod", "chmod 777"):
        assert word not in code, word
    assert re.findall(r"apt-get install\S*\s+.*", code) == ["apt-get install -y -q haproxy"]
    assert code.index("haproxy -c -f") < code.index("install -m 644")  # checked before it replaces anything
    assert "haproxy.cfg.before-relay" in code and probe.SINGAPORE in code


def test_the_mac_side_script_copies_and_runs_setup_and_never_touches_keys():
    subprocess.run(["zsh", "-n", str(ROOT / "deploy" / "deploy-hk.sh")], check=True)
    code = code_lines(ROOT / "deploy" / "deploy-hk.sh")
    for word in ("ssh-copy-id", "ssh-keygen", "authorized_keys", "PasswordAuthentication", "ufw", "aliyun-sg"):
        assert word not in code, word
    assert "bash /root/hk-relay/setup.sh" in code and "ssh -G aliyun-hk" in code


def test_the_caddyfile_change_goes_before_the_sites_and_rolls_back_to_todays_file():
    deployed = (ROOT / "deploy" / "Caddyfile").read_text(encoding="utf-8")
    found = cr.trusted(deployed)  # whatever stage the deployed file is at, it believes only single public addresses
    assert found is None or all(re.fullmatch(r"\d+\.\d+\.\d+\.\d+/32", ip) for ip in found)
    live = cr.without_relay(deployed)  # the Caddyfile without the relay block: what a rollback gives back
    assert cr.trusted(live) is None
    stage1 = cr.with_relay(live, [])
    assert cr.trusted(stage1) == [] and stage1.index(cr.BEGIN) < stage1.index("example.com {")
    block = stage1[stage1.index(cr.BEGIN):stage1.index(cr.END)]
    assert block.index("proxy_protocol {") < block.index("\t\t\ttls\n")  # PROXY header comes before TLS
    for line in ("timeout 5s", "fallback_policy ignore", "protocols h1 h2"):
        assert line in block
    assert not re.search(r"^\s*allow ", block, re.M)  # nobody believed yet
    stage2 = cr.with_relay(stage1, ["8.8.4.4"])
    assert cr.trusted(stage2) == ["8.8.4.4/32"] and stage2.count(cr.BEGIN) == 1
    assert stage2.count("{") == stage2.count("}")
    assert cr.without_relay(stage2) == live and cr.without_relay(stage1) == live  # rollback: today's file exactly
    for bad in ("10.0.0.1", "127.0.0.1", "8.8.4.0/24", "2001:4860:4860::8888", "not-an-ip"):
        with pytest.raises(ValueError):
            cr.relay_block([bad])


def test_a_proxy_v2_header_is_byte_for_byte_the_spec():
    h = probe.proxy_v2("198.51.100.20", 51234, probe.SINGAPORE, 443)
    assert h[:12] == b"\r\n\r\n\x00\r\nQUIT\n" and len(h) == 28
    assert h[12] == 0x21 and h[13] == 0x11 and h[14:16] == b"\x00\x0c"  # v2 PROXY, TCP over IPv4, 12 bytes
    assert h[16:20] == bytes([198, 51, 100, 20]) and h[20:24] == ipaddress.IPv4Address(probe.SINGAPORE).packed
    assert h[24:28] == struct.pack("!HH", 51234, 443)
    fields, rest = probe.parse_v2(h + b"\x16\x03\x01")
    assert fields == {"command": "PROXY", "family": 0x11, "src": "198.51.100.20", "dst": probe.SINGAPORE,
                      "src_port": 51234, "dst_port": 443}
    assert rest == b"\x16\x03\x01"
    assert probe.parse_v2(b"\x16\x03\x01hello") == (None, b"\x16\x03\x01hello")


# ---------- the board: what it takes as the visitor's address ----------
def test_the_address_check_needs_no_sign_in(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app import api

    monkeypatch.setenv("APP_DB", str(tmp_path / "a.db"))
    assert TestClient(api.app).get("/api/auth/address").json() == {"address": "testclient"}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_uvicorn_takes_the_leftmost_x_forwarded_for_so_caddy_must_replace_it(tmp_path):
    """The container runs uvicorn with FORWARDED_ALLOW_IPS=* (docker-compose.yml). This is the installed uvicorn: it
    believes the first address in X-Forwarded-For. Caddy replaces that header with the address it saw, so a visitor
    can't choose theirs; anything that appended to it instead would let them."""
    port = free_port()
    env = {**os.environ, "APP_DB": str(tmp_path / "u.db"), "FORWARDED_ALLOW_IPS": "*"}
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.api:app", "--host", "127.0.0.1", "--port", str(port),
                             "--log-level", "warning"], cwd=BACKEND, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def address(xff=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/api/auth/address", headers={"X-Forwarded-For": xff} if xff else {})
        return json.loads(conn.getresponse().read())["address"]

    try:
        for _ in range(100):
            try:
                first = address()
                break
            except OSError:
                time.sleep(0.1)
        assert first == "127.0.0.1"
        assert address("198.51.100.20") == "198.51.100.20"  # what Caddy sends: the one address it saw
        assert address("203.0.113.8, 198.51.100.20") == "203.0.113.8"  # leftmost wins
    finally:
        proc.terminate()
        proc.wait(5)


# ---------- the chain, with stand-ins ----------
VISITOR = "198.51.100.20"  # the visitor's public address, as the relay reports it (on this Mac everyone is 127.0.0.1)


def make_certificates(tmp):
    openssl = shutil.which("openssl")
    if not openssl:
        pytest.skip("needs openssl")
    (tmp / "ca.cnf").write_text("[req]\ndistinguished_name = dn\nx509_extensions = v3\nprompt = no\n[dn]\nCN = relay test CA\n"
                                "[v3]\nbasicConstraints = critical, CA:TRUE\nkeyUsage = critical, keyCertSign, cRLSign\n"
                                "subjectKeyIdentifier = hash\n")
    (tmp / "leaf.ext").write_text("subjectAltName = DNS:example.com\nbasicConstraints = CA:FALSE\n"
                                  "keyUsage = critical, digitalSignature\nextendedKeyUsage = serverAuth\n"
                                  "subjectKeyIdentifier = hash\nauthorityKeyIdentifier = keyid\n")
    ec = ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes"]
    run = lambda *a: subprocess.run([openssl, *a], cwd=tmp, check=True, capture_output=True)  # noqa: E731
    run("req", "-x509", "-config", "ca.cnf", *ec, "-keyout", "ca.key", "-out", "ca.pem", "-days", "2")
    run("req", "-new", *ec, "-keyout", "leaf.key", "-out", "leaf.csr", "-subj", "/CN=example.com")
    run("x509", "-req", "-in", "leaf.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial", "-out", "leaf.pem",
        "-days", "2", "-extfile", "leaf.ext")
    return tmp / "ca.pem", tmp / "leaf.pem", tmp / "leaf.key"


def pipe(a, b):
    def copy(src, dst):
        try:
            while data := src.recv(65536):
                dst.sendall(data)
        except OSError:
            pass
        finally:
            for s in (src, dst):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
    for src, dst in ((a, b), (b, a)):
        threading.Thread(target=copy, args=(src, dst), daemon=True).start()


class Server:
    """A listening socket on 127.0.0.1 whose connections go to `handle`, each in a thread."""

    def __init__(self, handle):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        self.handle = handle
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._run, args=(conn,), daemon=True).start()

    def _run(self, conn):
        try:
            self.handle(conn)
        except (OSError, ssl.SSLError, ValueError):
            pass
        finally:
            conn.close()

    def close(self):
        self.sock.close()


class Edge:
    """Singapore's Caddy, as a model. mode: "none" (no proxy_protocol wrapper: today, or after a rollback),
    "nobody" (stage1: the wrapper, nobody trusted), "relay" (the relay's address under `allow`)."""

    def __init__(self, cert, key, mode):
        self.mode, self.relay_peers = mode, set()
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(cert, key)
        self.server = Server(self.handle)

    def _peek(self, conn, n):
        conn.settimeout(5)
        buf = b""
        while len(buf) < n:
            buf = conn.recv(n, socket.MSG_PEEK)
            if not buf or not probe.SIGNATURE_V2.startswith(buf[:12]):
                break  # not (the start of) a PROXY v2 header: go-proxyproto stops looking at the first wrong byte
        return buf

    def handle(self, conn):
        peer = conn.getpeername()
        address = peer[0]
        if self.mode != "none":
            head = self._peek(conn, 16)
            if len(head) >= 16 and head.startswith(probe.SIGNATURE_V2):
                length = struct.unpack("!H", head[14:16])[0]
                raw = b""
                while len(raw) < 16 + length:
                    raw += conn.recv(16 + length - len(raw))
                fields, _ = probe.parse_v2(raw)
                if self.mode == "relay" and peer in self.relay_peers and fields and fields.get("src"):
                    address = fields["src"]  # USE: from an `allow` address
                # IGNORE (anyone else): the header was read and dropped; the connection's own address stays
        tls = self.ctx.wrap_socket(conn, server_side=True)
        request = b""
        while b"\r\n\r\n" not in request:
            chunk = tls.recv(4096)
            if not chunk:
                return
            request += chunk
        # X-Forwarded-For from the visitor is never read: Caddy sets its own (reverse_proxy "Defaults").
        body = json.dumps({"address": address}).encode()
        tls.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: " + str(len(body)).encode()
                    + b"\r\nConnection: close\r\n\r\n" + body)
        tls.close()


def relay_to(edge):
    """The Hong Kong relay, as a model of HAProxy with send-proxy-v2: each connection opened to the edge with a PROXY
    header naming the visitor."""
    def handle(conn):
        out = socket.create_connection(("127.0.0.1", edge.server.port), timeout=5)
        edge.relay_peers.add(out.getsockname())  # the relay's own address, as `allow` names it
        out.sendall(probe.proxy_v2(VISITOR, conn.getpeername()[1], "127.0.0.1", edge.server.port))
        pipe(conn, out)
        threading.Event().wait(10)  # the pipe threads close both ends
    return Server(handle)


def clash_to(edge):
    """The local Clash proxy: CONNECT to anywhere goes to the edge (the only way this Mac reaches Singapore)."""
    def handle(conn):
        req = b""
        while b"\r\n\r\n" not in req:
            req += conn.recv(4096)
        out = socket.create_connection(("127.0.0.1", edge.server.port), timeout=5)
        conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
        pipe(conn, out)
        threading.Event().wait(10)
    return Server(handle)


@pytest.fixture
def chain(tmp_path, monkeypatch):
    ca, cert, key = make_certificates(tmp_path)
    made = []

    def build(mode):
        edge = Edge(cert, key, mode)
        relay, clash = relay_to(edge), clash_to(edge)
        made.extend([edge.server, relay, clash])
        monkeypatch.setattr(probe, "CLASH", ("127.0.0.1", clash.port))
        return probe.check(f"127.0.0.1:{relay.port}", cafile=str(ca), timeout=5)

    yield build
    for s in made:
        s.close()


def by_case(rows):
    return {r["case"].split()[0]: r for r in rows}


def test_with_the_relay_trusted_every_check_holds_and_no_forgery_gets_through(chain):
    rows = by_case(chain("relay"))
    assert all(r["held"] for r in rows.values()), rows
    assert rows["1"]["address"] == "127.0.0.1"  # a direct visitor: its own connection's address
    assert rows["3"]["address"] == rows["4"]["address"] == VISITOR  # through the relay: the visitor's
    assert rows["2"]["address"] == "127.0.0.1"  # a forged header sent straight to Singapore: dropped
    assert rows["5"]["ok"] is False and rows["5"]["address"] is None  # one sent through the relay: no answer at all
    assert not {r["address"] for r in rows.values()} & set(probe.FORGED.values())


def test_before_the_relay_is_trusted_its_visitors_share_its_address(chain):
    rows = by_case(chain("nobody"))
    assert rows["1"]["held"] and rows["2"]["held"]  # direct visitors work as before; forged headers dropped
    assert rows["3"]["ok"] and rows["3"]["address"] == "127.0.0.1" and not rows["3"]["held"]  # the relay's address
    assert rows["5"]["ok"] is False
    assert not {r["address"] for r in rows.values()} & set(probe.FORGED.values())


def test_without_the_block_while_the_relay_still_runs_everything_through_it_fails(chain):
    """Why a rollback stops the relay (or moves mainland visitors off it in DNS) before Singapore's block goes."""
    rows = by_case(chain("none"))
    assert rows["1"]["held"]  # direct visitors are fine
    assert not rows["2"]["ok"] and not rows["3"]["ok"] and not rows["4"]["ok"]  # headers reach TLS as junk
    assert not {r["address"] for r in rows.values()} & set(probe.FORGED.values())
