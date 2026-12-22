FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app/backend
COPY backend/requirements.txt .
RUN pip install -r requirements.txt

COPY backend/app ./app
COPY backend/seed ./seed
COPY prototype_web_demo /app/prototype_web_demo

# Runs as an unprivileged user; /data is the bind-mounted database directory (owned by uid 10001 on the host).
RUN useradd --system --uid 10001 --no-create-home app && mkdir -p /data && chown app /data
USER app

ENV APP_DB=/data/app.db FRONTEND_DIR=/app/prototype_web_demo TZ=Asia/Singapore
EXPOSE 8080
CMD ["uvicorn", "app.api:app", "--host", "0.0.0.0", "--port", "8080"]
