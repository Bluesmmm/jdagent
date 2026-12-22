#!/bin/sh
# A virtual screen, then Chromium with its DevTools port on 127.0.0.1:9222, passed on at :9223 for the web container.
set -e
rm -f /tmp/.X99-lock /profile/SingletonLock /profile/SingletonSocket /profile/SingletonCookie
Xvfb :99 -screen 0 1280x900x24 -nolisten tcp &
sleep 1
socat TCP-LISTEN:9223,fork,reuseaddr TCP:127.0.0.1:9222 &
# --no-sandbox: Chromium's own sandbox can't start inside this container; the container is the boundary instead
# (its own unprivileged user, no published ports, only your three job sites are visited).
exec chromium \
  --no-sandbox --disable-dev-shm-usage --no-first-run --no-default-browser-check --password-store=basic \
  --disable-features=Translate --lang=zh-CN --window-size=1280,900 \
  --user-data-dir=/profile --remote-debugging-port=9222 \
  about:blank
