#!/bin/bash
# The way out for 脉脉 (docs/hong-kong-relay.md, 「脉脉：经香港出去」): a small forward proxy (tinyproxy, from Ubuntu's
# own archive) on the Hong Kong relay, which only the board's server in Singapore (192.0.2.10) may use. The
# Singapore server's address can't reach mainland China, and 脉脉 only has servers there; Hong Kong can reach them.
#
# Pages stay encrypted end to end: the board's browser asks the proxy to CONNECT to maimai.cn:443 and speaks TLS with
# 脉脉 through it, so this machine sees which site and how many bytes, never a page, a cookie or a password.
#
# Run on the Hong Kong machine as root (Cloud Assistant: paste the whole file). Self-contained; running it again is
# safe. It does not touch SSH, password logins, the firewall or any other security setting: opening the port to
# Singapore only is a manual step (docs/hong-kong-relay.md).
#
# Rollback: systemctl stop tinyproxy && systemctl disable tinyproxy   (or: apt-get remove -y tinyproxy)
#           and delete the firewall rule for TCP 8888.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a
SINGAPORE=192.0.2.10
PORT=8888
CONF=/etc/tinyproxy/tinyproxy.conf
ORIGINAL=/etc/tinyproxy/tinyproxy.conf.before-relay
FILTER=/etc/tinyproxy/board-relay-deny-http.filter

[ "$(id -u)" -eq 0 ] || { echo "run as root" >&2; exit 1; }
. /etc/os-release
[ "${VERSION_ID:-}" = "24.04" ] || echo "note: written for Ubuntu 24.04, this is ${PRETTY_NAME:-unknown}" >&2

# 1. tinyproxy, from Ubuntu's archive.
if ! command -v tinyproxy >/dev/null; then
  apt-get update -q
  apt-get install -y -q tinyproxy
fi
dpkg-query -W -f='tinyproxy ${Version}\n' tinyproxy
# Deny ordinary HTTP proxy requests; CONNECT is separately limited to port 443.
if [ -L "$FILTER" ] || { [ -e "$FILTER" ] && [ "$(cat "$FILTER")" != '^http://' ]; }; then echo "refusing to overwrite $FILTER" >&2; exit 1; fi
if [ ! -e "$FILTER" ]; then printf '^http://\n' > "$FILTER"; chmod 644 "$FILTER"; fi

# 2. The config: the package's own, kept once as a backup, with these settings in place of its own.
[ -f "$ORIGINAL" ] || cp -p "$CONF" "$ORIGINAL"
new=$(mktemp)
grep -vE '^[[:space:]]*(Port|Listen|Bind|Allow|Deny|ConnectPort|DisableViaHeader|XTinyproxy|BasicAuth|Upstream|MaxClients|Timeout|Filter[^[:space:]]*)([[:space:]]|$)' \
  "$ORIGINAL" > "$new"
cat >> "$new" <<EOF

# --- board relay: begin (deploy/hk-relay/setup-proxy.sh) ---
Port $PORT
# Only the board's server in Singapore, and this machine itself for the check below.
Allow 127.0.0.1
Allow $SINGAPORE
# Deny plain HTTP URLs; restrict CONNECT to port 443 without inspecting TLS.
Filter "$FILTER"
FilterURLs Yes
FilterType ere
FilterDefaultDeny No
FilterCaseSensitive No
ConnectPort 443
# Don't tell sites a proxy is in between (only plain-HTTP requests would carry it).
DisableViaHeader Yes
MaxClients 50
Timeout 600
# --- board relay: end ---
EOF
install -m 644 "$new" "$CONF"
rm -f "$new"

# 3. Start it; if it doesn't come up, put the package's config back.
systemctl enable --quiet tinyproxy
if ! systemctl restart tinyproxy || ! sleep 1 || ! systemctl is-active --quiet tinyproxy; then
  echo "tinyproxy didn't start with the new config; the package's config is back" >&2
  install -m 644 "$ORIGINAL" "$CONF"
  systemctl restart tinyproxy || true
  journalctl -u tinyproxy -n 20 --no-pager >&2 || true
  exit 1
fi
systemctl is-active tinyproxy
ss -ltn "( sport = :$PORT )"
# Fail closed if plain HTTP or CONNECT to a non-443 port is not denied.
plain=$(curl --noproxy '' -sS -m 5 -o /dev/null -w '%{http_code}' -x "http://127.0.0.1:$PORT" http://127.0.0.1/ || true)
tunnel=$(curl --noproxy '' -sS -m 5 -o /dev/null -w '%{http_connect}' -x "http://127.0.0.1:$PORT" https://127.0.0.1:80/ 2>/dev/null || true)
echo "plain HTTP: $plain; CONNECT 80: $tunnel (expected 403 for both)"
if [ "$plain" != 403 ] || [ "$tunnel" != 403 ]; then systemctl stop tinyproxy || true; systemctl disable --quiet tinyproxy || true; echo "proxy policy check failed; inspect service state" >&2; exit 1; fi

# 4. Checks (read only): 脉脉 through the proxy, and straight from here.
curl -sS -o /dev/null -m 20 -x "http://127.0.0.1:$PORT" -w "via the proxy -> maimai.cn: %{http_code} in %{time_total}s\n" \
  https://maimai.cn/platform/login || echo "via the proxy -> maimai.cn: no answer"
curl -sS -o /dev/null -m 20 -w "straight from here -> maimai.cn: %{http_code} in %{time_total}s\n" \
  https://maimai.cn/platform/login || echo "straight from here -> maimai.cn: no answer"
echo "next (manual): open TCP $PORT in this server's firewall to $SINGAPORE only (docs/hong-kong-relay.md)"
