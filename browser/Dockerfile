# The server's own browser: a real Chromium on a virtual screen. Sites you log in to (BOSS直聘, 脉脉, LinkedIn) are
# opened here, so your logins live in its profile (/srv/app-browser on the host) and never leave your server.
# Only the web container reaches its DevTools port; nothing is published outside.
FROM debian:bookworm-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends chromium xvfb socat fonts-noto-cjk fonts-noto-color-emoji ca-certificates tzdata \
 && rm -rf /var/lib/apt/lists/*

RUN useradd --system --uid 10002 --create-home browser && mkdir -p /profile && chown browser /profile
COPY browser/start.sh /usr/local/bin/start-browser
RUN chmod 755 /usr/local/bin/start-browser

USER browser
ENV DISPLAY=:99 TZ=Asia/Singapore LANG=zh_CN.UTF-8
EXPOSE 9223
CMD ["start-browser"]
