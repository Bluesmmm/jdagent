#!/bin/zsh
# Deploy from this Mac to the server: sync code as `dev`, rebuild and restart as root.
# Usage: deploy/deploy.sh   (needs Clash running; uses the aliyun-sg / aliyun-sg-dev entries in ~/.ssh/config)
set -euo pipefail
cd "$(dirname "$0")/.."

rsync -az --delete \
  --exclude '.git' --exclude '.venv' --exclude 'backend/data' --exclude '__pycache__' --exclude '.pytest_cache' \
  --exclude '.DS_Store' --exclude 'apikey*.md' --exclude '*.env' --exclude 'prototype_web_demo/dist' \
  ./ aliyun-sg-dev:/srv/app/

# 邮箱 and GitHub sign-in: the settings in apikey-smtp.md / apikey-github.md (repo root, never synced or committed),
# read one file at a time by deploy/signin_settings.py (which prints only key names and problems, never a value), go
# into /root/app.env through ssh's stdin, so they are never shown or put on a command line. When they change, the web
# container is restarted below to pick them up.
settings=$(python3 -I deploy/signin_settings.py apikey-smtp.md apikey-github.md)
if [[ -n $settings ]]; then
  print -r -- "$settings" | ssh aliyun-sg 'set -e; umask 077
    new=$(mktemp); cp /root/app.env "$new"
    while IFS= read -r line; do
      key=${line%%=*}
      grep -v "^$key=" "$new" > "$new.x" || true
      mv "$new.x" "$new"
      printf "%s\n" "$line" >> "$new"
    done
    if cmp -s "$new" /root/app.env; then rm -f "$new"; else cat "$new" > /root/app.env; rm -f "$new"; touch /root/.app-env-changed; echo "sign-in settings updated"; fi'
fi

ssh aliyun-sg 'set -e
  install -d -o 10001 -g 10001 -m 750 /srv/app-data
  # The key that encrypts each account'"'"'s saved BOSS直聘 / 脉脉 / LinkedIn login: made once, never printed.
  grep -q "^COOKIE_KEY=" /root/app.env || { umask 077; echo "COOKIE_KEY=$(head -c 32 /dev/urandom | base64)" >> /root/app.env; }
  install -d -o 10002 -g 10002 -m 700 /srv/app-browser
  install -m 644 /srv/app/deploy/jobboard.cron /etc/cron.d/jobboard
  install -m 644 /srv/app/deploy/jobboard.logrotate /etc/logrotate.d/jobboard
  if command -v caddy >/dev/null; then  # https://example.com
    if ! caddy validate --config /srv/app/deploy/Caddyfile --adapter caddyfile >/tmp/caddy-validate.log 2>&1; then
      echo "deploy/Caddyfile 没通过 caddy validate，服务器上正在用的 Caddy 配置没有动：" >&2
      tail -n 5 /tmp/caddy-validate.log >&2; exit 1
    fi
    install -m 644 /srv/app/deploy/Caddyfile /etc/caddy/Caddyfile && systemctl reload caddy
  fi
  # Ask Me and the interview run on this machine'"'"'s Claude Code, as dev, behind a unix socket.
  install -m 644 /srv/app/deploy/askme-bridge.service /etc/systemd/system/askme-bridge.service
  systemctl daemon-reload && systemctl enable --quiet askme-bridge && systemctl restart askme-bridge
  cd /srv/app && docker compose build -q
  # The 3-hourly careers-site run works inside the web container and dies with it. If one is going on now, it is
  # started again below, with its own line of the cron file.
  flock -n /run/jobboard-web.lock true || rerun=1
  docker compose up -d --remove-orphans 2>&1 | tail -3
  if [ -f /root/.app-env-changed ]; then docker compose up -d --no-deps --force-recreate web 2>&1 | tail -1; rm -f /root/.app-env-changed; fi
  for i in $(seq 1 60); do curl -fsS -o /dev/null http://127.0.0.1:8080/login && break; sleep 1; done
  curl -fsS -o /dev/null -w "login page %{http_code}\n" http://127.0.0.1:8080/login
  if [ -n "${rerun:-}" ]; then
    run=$(sed -n "s/^.* root flock -n \(.*jobboard-web\.lock .*\)$/flock -w 60 \1/p" /etc/cron.d/jobboard)
    setsid sh -c "$run" </dev/null >/dev/null 2>&1 &
    echo "正在跑的公司官网抓取被这次部署打断了，已经重新开始"
  fi
  printf "sign-in ways: "; curl -fsS http://127.0.0.1:8080/api/auth/methods; echo
  curl -fsS -o /dev/null -w "through Caddy %{http_code}\n" --resolve example.com:443:127.0.0.1 https://example.com/login
  docker compose ps --format "{{.Service}} {{.Status}}"'
