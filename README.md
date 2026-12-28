<div align="center">

<img src="prototype_web_demo/favicon.svg" alt="Personal Job Search Assistant" width="64" height="64" />

# Personal Job Search Assistant

**Self-hosted, multi-tenant AI job board and company research workspace**

Aggregates roles from career sites, X, and personal job-board accounts; scores every opening against each user's resume and preferences; and generates source-cited company briefs.

<p><b>English</b> · <a href="README.zh-CN.md">简体中文</a></p>

<p>
  <img src="https://img.shields.io/badge/Python-3.12-3f3d38?style=flat-square&logo=python&logoColor=white" alt="Python 3.12" />
  <img src="https://img.shields.io/badge/FastAPI-Backend-d97757?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/SQLite-Storage-3f3d38?style=flat-square&logo=sqlite&logoColor=white" alt="SQLite" />
  <img src="https://img.shields.io/badge/Docker-Compose-d97757?style=flat-square&logo=docker&logoColor=white" alt="Docker Compose" />
  <img src="https://img.shields.io/badge/Multi--Tenant-Isolated-57534e?style=flat-square" alt="Multi-Tenant" />
</p>

<p>
  <a href="#features">Features</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#quick-start">Quick Start</a> ·
  <a href="#configuration">Configuration</a> ·
  <a href="#security">Security</a>
</p>

</div>

---

<table>
  <tr>
    <td width="25%" align="center"><b>27 Collectors</b><br/><sub>15 ATS &amp; 12 enterprise sites</sub></td>
    <td width="25%" align="center"><b>Cited Research</b><br/><sub>Every claim tied to a source URL</sub></td>
    <td width="25%" align="center"><b>Dual Memory</b><br/><sub>Settings &amp; dialogue preferences</sub></td>
    <td width="25%" align="center"><b>Private by Design</b><br/><sub>PII masking &amp; encrypted cookies</sub></td>
  </tr>
</table>

## Features

- **Multi-channel ingestion** — 27 career-site collectors with ATS auto-detection (`sniff.py`), 5 authenticated job boards (**BOSS Zhipin, Maimai, LinkedIn, Xiaohongshu, 1point3acres**) via isolated Chromium contexts, X direct-hire search & curator accounts, custom URL/RSS/JSON sources, and manual JD paste.
- **Personalized scoring & translation** — Guided onboarding sets target roles, regions, pay, WLB, and visa rules. Unified intent and exclusion controls re-filter immediately; non-Chinese JDs translate on demand with caching and one-click original toggle.
- **Evidence-based research** — Company news, employee sentiment, WLB, comparable compensation, and interview notes. Unsupported claims are dropped rather than fabricated.
- **Dual-layer tenant memory** — Explicit UI settings (hard memory) paired with dialogue-extracted `<username>_memory.md` (soft memory, 200 lines / 25 KB cap). Conflicting preferences prompt for confirmation instead of overwriting silently.
- **Daily discovery** — Top-match digests plus batch recommendations for similar companies and X hiring curators (industry aggregators vs. hiring leads/Staff/HR).
- **Multi-account governance** — Email OTP, GitHub OAuth, and password sign-in with admin approval, optional Feishu Bitable sync, and an admin **Platform** console for spend, logs, and schedules.

<details>
<summary><b>All 27 built-in career-site collectors</b></summary>

- **Shared ATS (15):** `greenhouse`, `lever`, `ashby`, `workday`, `smartrecruiters`, `workable`, `recruitee`, `moka`, `feishu`, `beisen`, `herp`, `icims`, `oracle`, `successfactors`, `phenom`
- **Enterprise sites (12):** `alibaba`, `amazon`, `apple`, `google`, `janestreet`, `kakao`, `microsoft`, `morganstanley`, `sea`, `singtel`, `tencent`, `toyota`

</details>

## Architecture

```mermaid
flowchart TB
    Browser["Web Browser"] --> Caddy["Caddy (HTTPS)"] --> Web["FastAPI & Static UI (web)"]
    Web --> Data[("SQLite · Per-Account Memory · Encrypted Cookies")]
    Web --> Chrome["Isolated Chromium (CDP :9223)"] --> Relay["Optional HK_PROXY"]
    Web --> Bridge["askme_bridge (Unix Socket)"] --> CC["Claude Code / WebSearch"]
    Web --> Ext["GLM API · X API · Feishu Bitable · SMTP / OAuth"]
    Cron["Cron (daily.py / agent_run.py)"] --> Web
```

| View | Route | Purpose |
|---|---|---|
| **Jobs** | `/` | Scored board, research drawer, JD translation, daily digest, manual add |
| **Sources** | `/sources` | Source switches, site logins, followed companies, X curators, custom sources, discovery |
| **Settings** | `/settings` | Job intent & exclusions, hidden history, account linking, memory controls, feedback |
| **Platform** | `/platform` | Admin console for spend, accounts, logs, schedules, and global memory policy |
| **Ask Me** | Floating | Dialogue assistant for preference updates, role queries, and soft-memory capture |

## Quick Start

### Local Development

Requires **Python 3.12** and [`uv`](https://docs.astral.sh/uv/). The frontend is vanilla JavaScript with no build step.

```bash
cd backend
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt -r requirements-dev.txt
.venv/bin/python -m pytest -q                         # offline test suite

export GLM_API_KEY="your-glm-api-key"
.venv/bin/python -m app.cli init
.venv/bin/python -m app.cli collect
.venv/bin/python -m app.cli score --limit 10
.venv/bin/uvicorn app.api:app --host 127.0.0.1 --port 8080
```

### Docker Compose

`docker-compose.yml` runs `web` (bound to `127.0.0.1:8080`) and `browser` (internal CDP `:9223`).

1. Prepare `/root/app.env` with required secrets, plus writable `/srv/app-data` (`uid 10001`) and `/srv/app-browser` (`uid 10002`).
2. Replace placeholder domains/addresses (`example.com`, `192.0.2.x`) in `deploy/` configs; set `HK_PROXY` / `SITE_PROXY_*` if needed.
3. Start services and install cron/logrotate:

```bash
docker compose up -d --build
cp deploy/jobboard.cron /etc/cron.d/jobboard
cp deploy/jobboard.logrotate /etc/logrotate.d/jobboard
```

## Configuration

Secrets accept direct values or matching `*_FILE` paths.

| Group | Variables | Default / Purpose |
|---|---|---|
| **Core** | `APP_DB`, `FRONTEND_DIR`, `PUBLIC_URL`, `COOKIE_KEY` | `backend/data/app.db`, `prototype_web_demo/`, OAuth origin, AES-GCM cookie key |
| **Models** | `GLM_API_KEY`, `GLM_BASE_URL`, `SCORE_MODEL`, `ANALYSIS_MODEL`, `ANALYSIS_FALLBACK_MODEL`, `MEMORY_MODEL` | `glm-5.3-flash` scoring/memory, `glm-5.4` analysis (`SCORE_WORKERS=4`) |
| **Auth** | `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `MAIL_FROM`, `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET` | Email OTP (`465` SSL / STARTTLS) and GitHub OAuth |
| **Integrations** | `X_BEARER_TOKEN`, `FEISHU_BASE_TOKEN`, `FEISHU_APP_TOKEN`, `FEISHU_TABLE_ID` | X read-only API and Feishu Bitable company sync |
| **Runtime** | `BROWSER_CDP`, `ASKME_SOCKET`, `HK_PROXY`, `SITE_PROXY_<KEY>` | `browser:9223`, `/askme/askme.sock`, optional HTTP proxies |

<details>
<summary><b>Default policies, cron schedule &amp; CLI reference</b></summary>

**Runtime defaults** (editable in Platform settings):
- `careersIntervalHours=3` · `xIntervalHours=6` · `agentTimes=["09:30","15:30"]`
- `jobMaxAgeDays=21` · `hideRetentionDays=3`
- `memoryMaxLines=200` · `memoryMaxBytes=25600` · `memoryIdleSeconds=300` · `memoryTtlDays=45`

**Scheduled jobs** (`deploy/jobboard.cron`, Asia/Singapore):

| Schedule | Command | Role |
|---|---|---|
| Every 3 h | `python -m app.daily web` | Feishu sync, career sites & custom sources, prune, score, research |
| 09:30 / 15:30 | `python -m app.daily x` | X direct-hire search, curator posts, scoring |
| 09:30 / 15:30 | `python -m app.agent_run` | Authenticated job boards via isolated Chromium |
| 05:30 | `python -m app.daily discover` | Hide-reason summary, memory catch-up, company & curator discovery |
| 04:50 | SQLite online backup | `sqlite3.backup` snapshot with 14-day retention |

**CLI** (run inside `backend/`):
`init` · `collect [--company NAME]` · `score [--limit N] [--ignore-filters]` · `show [--limit N] [--all]` · `enrich-x [--limit N] [--force] [--score]` · `import-jobs --file PATH` · `cost` · `prune [--days N] [--dry-run]` · `sync-companies` / `add-companies` · `add-user` / `reset-password` / `make-admin`

</details>

## Security

- **Tenant isolation** — Preferences, hidden history, custom sources, site cookies, and `<username>_memory.md` are strictly scoped per account.
- **Resume PII redaction** — Text-layer PDFs mask names, phones, emails, IDs, and addresses—and strip photos/QR codes—before GLM-OCR; scans/images redact immediately after OCR.
- **Encrypted cookies** — Job-board sessions use AES-GCM encryption with a dedicated `COOKIE_KEY`; DB backups alone cannot restore sessions.
- **SSRF & least privilege** — Custom URLs and redirects validate against public HTTP/S targets. `askme_bridge` exposes only a `uid 10001`-accessible Unix socket with tools disabled except optional `WebSearch`.
- **Sanitized export** — `tools/publish_public.py` strips real hosts/domains and scans every file for secret patterns before publishing.

## Layout & Roadmap

```text
backend/              # FastAPI backend, collectors, scoring, memory, CLI, tests
prototype_web_demo/   # Vanilla JS web UI and login page (no build step)
browser/              # Isolated Chromium container (Xvfb + CDP)
deploy/               # Caddyfile, cron, systemd unit, deploy & relay scripts
tools/                # Sanitized public export (publish_public.py)
docker-compose.yml    # web + browser orchestration
```

- [ ] Cross-source keyword search recall
- [ ] Lower redundant re-scoring cost
- [ ] Context compression for long Ask Me threads
- [ ] Role-specific resume tailoring
- [ ] Email / Feishu notifications & Feishu OAuth

---

<div align="center">
  <sub>Personal Job Search Assistant · <a href="README.zh-CN.md">简体中文</a> · Issues and suggestions welcome</sub>
</div>
