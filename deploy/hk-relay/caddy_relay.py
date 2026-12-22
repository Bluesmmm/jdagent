"""The Hong Kong relay's part of deploy/Caddyfile (Singapore): a global block that makes Caddy read the PROXY protocol
header the relay sends, and believe it only from the relay's own address. docs/hong-kong-relay.md has the steps.

  python3 -I deploy/hk-relay/caddy_relay.py stage1          Caddy reads PROXY headers but believes nobody's yet
  python3 -I deploy/hk-relay/caddy_relay.py allow 1.2.3.4   ... and believes the relay at 1.2.3.4
  python3 -I deploy/hk-relay/caddy_relay.py remove          back to the Caddyfile without the block (rollback)
  python3 -I deploy/hk-relay/caddy_relay.py show            what deploy/Caddyfile has now

Each command prints the new Caddyfile; add --write to save it to deploy/Caddyfile. Nothing reaches the server until
deploy/deploy.sh runs (which checks the file with `caddy validate` first).

How Caddy v2.11 treats a connection with the block in place (modules/caddyhttp/proxyprotocol, go-proxyproto v0.15.0):
- From an address under `allow`: a PROXY header's source address becomes the visitor's address.
- From anywhere else (fallback_policy ignore): a PROXY header, if one is sent, is read and dropped, and the
  connection's own address is used. Browsers never send one, so for them nothing changes.
- Either way Caddy sets X-Forwarded-For for the board itself and ignores one a visitor sends.
"""
from __future__ import annotations

import ipaddress
import re
import sys
from pathlib import Path

CADDYFILE = Path(__file__).resolve().parents[1] / "Caddyfile"
BEGIN = "# --- relay: begin (deploy/hk-relay/caddy_relay.py, docs/hong-kong-relay.md) ---"
END = "# --- relay: end ---"
_BLOCK = re.compile(re.escape(BEGIN) + r".*?" + re.escape(END) + r"\n?\n?", re.S)  # with the blank line after it


def relay_block(allow: list[str]) -> str:
    """The global options block. `allow`: the relay's IPv4 addresses (each as /32); empty believes nobody."""
    cidrs = []
    for ip in allow:
        addr = ipaddress.ip_address(ip.split("/")[0])
        if addr.version != 4 or addr.is_private or addr.is_loopback or addr.is_unspecified:
            raise ValueError(f"not a public IPv4 address: {ip}")
        if "/" in ip and not ip.endswith("/32"):
            raise ValueError(f"only single addresses (/32) are trusted: {ip}")
        cidrs.append(f"{addr}/32")
    allow_line = (f"\t\t\t\tallow {' '.join(cidrs)}\n" if cidrs
                  else "\t\t\t\t# allow <the relay's address>/32 — none yet: nobody's PROXY header is believed\n")
    return (f"{BEGIN}\n"
            "{\n"
            "\tservers {\n"
            "\t\t# Visitors from mainland China come through the Hong Kong relay, which starts each connection with a\n"
            "\t\t# PROXY protocol header carrying the visitor's address. Only the addresses under `allow` are believed;\n"
            "\t\t# anyone else's header is dropped and the connection's own address is used.\n"
            "\t\tlistener_wrappers {\n"
            "\t\t\tproxy_protocol {\n"
            "\t\t\t\ttimeout 5s\n"
            f"{allow_line}"
            "\t\t\t\tfallback_policy ignore\n"
            "\t\t\t}\n"
            "\t\t\ttls\n"
            "\t\t}\n"
            "\t\t# No HTTP/3: it runs over UDP, which the relay doesn't carry, so browsers coming through it would\n"
            "\t\t# first try a way that can't work.\n"
            "\t\tprotocols h1 h2\n"
            "\t}\n"
            "}\n"
            f"{END}\n")


def without_relay(text: str) -> str:
    """The Caddyfile with the relay block taken out (rollback)."""
    return _BLOCK.sub("", text)


def with_relay(text: str, allow: list[str]) -> str:
    """The Caddyfile with the relay block (replacing an earlier one): after the opening comments, before any site,
    since Caddy wants its global options first."""
    text = without_relay(text)
    lines = text.splitlines(keepends=True)
    head = 0
    while head < len(lines) and (lines[head].startswith("#") or not lines[head].strip()):
        head += 1
    return "".join(lines[:head]) + relay_block(allow) + "\n" + "".join(lines[head:])


def trusted(text: str) -> list[str] | None:
    """The addresses the Caddyfile's relay block believes ([] when it believes nobody), or None without a block."""
    m = _BLOCK.search(text)
    if not m:
        return None
    allow = re.search(r"^\s*allow\s+(.+)$", m.group(0), re.M)
    return allow.group(1).split() if allow else []


def main(argv: list[str]) -> int:
    write = "--write" in argv
    args = [a for a in argv if a != "--write"]
    if not args or args[0] not in ("stage1", "allow", "remove", "show"):
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    text = CADDYFILE.read_text(encoding="utf-8")
    if args[0] == "show":
        found = trusted(text)
        print("no relay block" if found is None else f"relay block, trusting: {' '.join(found) or 'nobody'}")
        return 0
    if args[0] == "allow" and len(args) < 2:
        print("allow needs the relay's address", file=sys.stderr)
        return 2
    new = without_relay(text) if args[0] == "remove" else with_relay(text, args[1:] if args[0] == "allow" else [])
    if write:
        CADDYFILE.write_text(new, encoding="utf-8")
        print(f"wrote {CADDYFILE}", file=sys.stderr)
    else:
        sys.stdout.write(new)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
