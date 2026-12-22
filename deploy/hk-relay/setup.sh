#!/bin/bash
# Sets up the Hong Kong relay: installs HAProxy from Ubuntu's own archive, checks deploy/hk-relay/haproxy.cfg, puts it
# in place and starts it, then checks the way to Singapore. Run on that machine as root; deploy/deploy-hk.sh copies
# this folder to /root/hk-relay and runs it there.
#
# It does not touch SSH, password logins, the firewall or any other security setting: those are manual steps, each to
# be confirmed on its own (docs/hong-kong-relay.md, 「手动步骤」). Running it again is safe: it only updates the config.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a
here=$(cd "$(dirname "$0")" && pwd)
singapore=192.0.2.10

[ "$(id -u)" -eq 0 ] || { echo "run as root" >&2; exit 1; }
. /etc/os-release
[ "${VERSION_ID:-}" = "24.04" ] || echo "note: written for Ubuntu 24.04, this is ${PRETTY_NAME:-unknown}" >&2

# 1. HAProxy, from Ubuntu's archive.
if ! command -v haproxy >/dev/null; then
  apt-get update -q
  apt-get install -y -q haproxy
fi
haproxy -v | head -1

# 2. The config: checked before it replaces anything; the package's own config is kept once as a backup.
haproxy -c -f "$here/haproxy.cfg"
[ -f /etc/haproxy/haproxy.cfg.before-relay ] || cp -p /etc/haproxy/haproxy.cfg /etc/haproxy/haproxy.cfg.before-relay
install -m 644 "$here/haproxy.cfg" /etc/haproxy/haproxy.cfg
systemctl enable --quiet haproxy
systemctl reload-or-restart haproxy
systemctl is-active haproxy
ss -ltn '( sport = :80 or sport = :443 )'

# 3. Checks (read only). Straight to Singapore, without the relay:
curl -sS -o /dev/null -m 15 -w "Hong Kong -> Singapore: %{http_code} in %{time_total}s\n" \
  --resolve "example.com:443:$singapore" https://example.com/login || echo "Hong Kong -> Singapore: no answer"
# Through this relay: the address Singapore reports is 127.0.0.1 once it trusts this machine's PROXY header, and this
# machine's own public address before that (the header is then dropped).
curl -sS -m 15 --resolve example.com:443:127.0.0.1 https://example.com/api/auth/address; echo
