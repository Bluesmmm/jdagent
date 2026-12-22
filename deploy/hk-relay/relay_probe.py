"""Checks for the Hong Kong relay (docs/hong-kong-relay.md, 「验证」). Standard library only; nothing here changes
anything: each check is one HTTPS request for /api/auth/address, which answers with the address the board saw.

  python3 -I deploy/hk-relay/relay_probe.py check <relay-ip>      the whole table below
  python3 -I deploy/hk-relay/relay_probe.py address [options]     one request

One request's options: --via <ip> (connect straight to this address, e.g. the relay), --clash (through the local Clash
proxy to Singapore, the only way this Mac reaches it directly), --proxy-header <claimed-ip> (send a PROXY v2 header
claiming that source before TLS, as a forger would), --xff <claimed-ip> (send X-Forwarded-For: <claimed-ip>).

What `check` expects, once Singapore's Caddy trusts the relay (deploy/hk-relay/caddy_relay.py allow <relay-ip>):
  1 direct (Clash)                         200, the Clash exit's address
  2 direct (Clash) + forged PROXY header   200, still the Clash exit's address: the header is dropped
  3 via the relay                          200, this Mac's own public address (neither the relay's nor Clash's)
  4 via the relay + forged X-Forwarded-For 200, the same address as 3
  5 via the relay + forged PROXY header    no answer (the forged header reaches TLS as junk), never the claimed address
While Singapore's block believes nobody yet (stage1), or the relay's address is missing from `allow`, 3 and 4 show the
relay's own address. With the block removed while the relay still runs, 2 to 5 all fail: the relay's headers reach TLS
as junk. So a rollback stops the relay (or takes mainland visitors off it in DNS) before removing the block.
"""
from __future__ import annotations

import ipaddress
import json
import socket
import ssl
import struct
import sys
import time

HOST = "example.com"
SINGAPORE = "192.0.2.10"
CLASH = ("127.0.0.1", 7897)
PATH = "/api/auth/address"
# Documentation addresses (RFC 5737): no real visitor has them, so seeing one means a forgery got through.
FORGED = {"proxy_direct": "203.0.113.7", "xff": "203.0.113.8", "proxy_relay": "203.0.113.9"}
SIGNATURE_V2 = b"\r\n\r\n\x00\r\nQUIT\n"


def proxy_v2(src: str, src_port: int, dst: str, dst_port: int) -> bytes:
    """A PROXY protocol v2 header for a TCP over IPv4 connection (haproxy doc/proxy-protocol.txt, section 2.2)."""
    s, d = ipaddress.IPv4Address(src), ipaddress.IPv4Address(dst)
    body = s.packed + d.packed + struct.pack("!HH", src_port, dst_port)
    return SIGNATURE_V2 + bytes([0x21, 0x11]) + struct.pack("!H", len(body)) + body


def parse_v2(data: bytes) -> tuple[dict | None, bytes]:
    """(the header's fields, the bytes after it); (None, data) when the data doesn't start with a v2 header."""
    if not data.startswith(SIGNATURE_V2) or len(data) < 16:
        return None, data
    ver_cmd, fam, length = data[12], data[13], struct.unpack("!H", data[14:16])[0]
    body, rest = data[16:16 + length], data[16 + length:]
    if ver_cmd >> 4 != 2 or len(body) < length:
        return None, data
    fields = {"command": "PROXY" if ver_cmd & 0x0F == 1 else "LOCAL", "family": fam}
    if fam == 0x11 and length >= 12:
        fields.update(src=str(ipaddress.IPv4Address(body[0:4])), dst=str(ipaddress.IPv4Address(body[4:8])),
                      src_port=struct.unpack("!H", body[8:10])[0], dst_port=struct.unpack("!H", body[10:12])[0])
    return fields, rest


def _connect(via: str | None, clash: bool, port: int, timeout: float) -> socket.socket:
    if clash:
        sock = socket.create_connection(CLASH, timeout=timeout)
        sock.sendall(f"CONNECT {SINGAPORE}:{port} HTTP/1.1\r\nHost: {SINGAPORE}:{port}\r\n\r\n".encode())
        reply = b""
        while b"\r\n\r\n" not in reply:
            chunk = sock.recv(4096)
            if not chunk:
                raise OSError("Clash closed the connection")
            reply += chunk
        status = reply.split(b"\r\n", 1)[0]
        if b" 200" not in status:
            raise OSError("Clash said " + status.decode(errors="replace"))
        return sock
    host, _, own_port = (via or SINGAPORE).partition(":")  # "ip" or "ip:port"
    return socket.create_connection((host, int(own_port) if own_port else port), timeout=timeout)


def _dechunk(body: bytes) -> bytes:
    out, rest = b"", body
    while rest:
        size_line, _, rest = rest.partition(b"\r\n")
        size = int(size_line.split(b";")[0] or b"0", 16)
        if size == 0:
            break
        out, rest = out + rest[:size], rest[size + 2:]
    return out


def request(via: str | None = None, clash: bool = False, proxy_header: str | None = None, xff: str | None = None,
            host: str = HOST, port: int = 443, path: str = PATH, cafile: str | None = None,
            timeout: float = 15.0) -> dict:
    """One HTTPS GET; returns {ok, status, address, error, seconds}."""
    started = time.monotonic()
    out = {"ok": False, "status": None, "address": None, "error": None}
    try:
        sock = _connect(via, clash, port, timeout)
        with sock:
            if proxy_header:
                sock.sendall(proxy_v2(proxy_header, 40000, (via or SINGAPORE).partition(":")[0], port))
            ctx = ssl.create_default_context(cafile=cafile)
            with ctx.wrap_socket(sock, server_hostname=host) as tls:
                lines = [f"GET {path} HTTP/1.1", f"Host: {host}", "Connection: close", "User-Agent: relay-probe"]
                if xff:
                    lines.append(f"X-Forwarded-For: {xff}")
                tls.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
                raw = b""
                while chunk := tls.recv(65536):
                    raw += chunk
        head, _, body = raw.partition(b"\r\n\r\n")
        status_line, *header_lines = head.decode("latin-1").split("\r\n")
        out["status"] = int(status_line.split()[1])
        headers = {k.strip().lower(): v.strip() for k, _, v in (h.partition(":") for h in header_lines)}
        if headers.get("transfer-encoding", "").lower() == "chunked":
            body = _dechunk(body)
        try:
            out["address"] = json.loads(body).get("address")
        except ValueError:
            pass
        out["ok"] = out["status"] == 200
    except (OSError, ssl.SSLError, ValueError, IndexError) as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"[:160]
    out["seconds"] = round(time.monotonic() - started, 2)
    return out


def check(relay: str, **kw) -> list[dict]:
    """The table in the module's docstring, each row with what was expected and whether it held."""
    rows = []
    direct = request(clash=True, **kw)
    rows.append({"case": "1 direct (Clash)", **direct, "held": direct["ok"]})
    r = request(clash=True, proxy_header=FORGED["proxy_direct"], **kw)
    rows.append({"case": "2 direct + forged PROXY header", **r,
                 "held": r["ok"] and r["address"] == direct["address"] and r["address"] != FORGED["proxy_direct"]})
    via = request(via=relay, **kw)
    mine = via["address"]
    rows.append({"case": "3 via the relay", **via,
                 "held": via["ok"] and mine not in (None, relay.partition(":")[0], direct["address"])})
    r = request(via=relay, xff=FORGED["xff"], **kw)
    rows.append({"case": "4 via the relay + forged X-Forwarded-For", **r,
                 "held": r["ok"] and r["address"] == mine and r["address"] != FORGED["xff"]})
    r = request(via=relay, proxy_header=FORGED["proxy_relay"], **kw)
    rows.append({"case": "5 via the relay + forged PROXY header", **r,
                 "held": r["address"] != FORGED["proxy_relay"] and not r["ok"]})
    return rows


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[0] == "check":
        rows = check(argv[1])
        for row in rows:
            mark = "ok " if row["held"] else "NO "
            print(f"{mark} {row['case']:<42} status={row['status']} address={row['address']} "
                  f"{row['seconds']}s {row['error'] or ''}".rstrip())
        return 0 if all(r["held"] for r in rows) else 1
    if argv and argv[0] == "address":
        opts, args = {}, argv[1:]
        while args:
            key = args.pop(0)
            if key == "--clash":
                opts["clash"] = True
            elif key in ("--via", "--proxy-header", "--xff", "--host", "--cafile", "--path"):
                opts[key[2:].replace("-", "_")] = args.pop(0)
            elif key == "--port":
                opts["port"] = int(args.pop(0))
            else:
                print(f"unknown option {key}", file=sys.stderr)
                return 2
        print(json.dumps(request(**opts)))
        return 0
    print(__doc__.split("\n\n")[1], file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
