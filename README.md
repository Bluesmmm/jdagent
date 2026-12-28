<div align="center">

<img src="prototype_web_demo/favicon.svg" alt="Personal Job Search Assistant" width="72" height="72" />

# Personal Job Search Assistant

**Self-hosted, multi-tenant AI job board and company research workspace**

Aggregates roles from company career sites, X, and personal job-board accounts; scores every opening against each user's resume, weighted preferences, and dialogue memory; and produces source-cited briefs on company news, employee sentiment, comparable compensation, and interviews.

<p>
  <img src="https://img.shields.io/badge/Python-3.12-3f3d38?style=flat-square&logo=python&logoColor=white" alt="Python 3.12" />
  <img src="https://img.shields.io/badge/Backend-FastAPI-d97757?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/Database-SQLite-3f3d38?style=flat-square&logo=sqlite&logoColor=white" alt="SQLite" />
  <img src="https://img.shields.io/badge/Frontend-Vanilla%20JS-57534e?style=flat-square&logo=javascript&logoColor=white" alt="Vanilla JS" />
  <img src="https://img.shields.io/badge/Deploy-Docker%20Compose-d97757?style=flat-square&logo=docker&logoColor=white" alt="Docker Compose" />
  <img src="https://img.shields.io/badge/Architecture-Multi--Tenant-57534e?style=flat-square" alt="Multi-Tenant" />
</p>

<p>
  <a href="#key-capabilities">Capabilities</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#sources--collectors">Sources</a> ·
  <a href="#quick-start">Quick Start</a> ·
  <a href="#configuration">Configuration</a> ·
  <a href="#operations--cli">Operations & CLI</a> ·
  <a href="#security--privacy">Security & Privacy</a> ·
  <a href="#repository-layout">Layout</a>
</p>

</div>

---

<table>
  <tr>
    <td width="25%" align="center"><b>27 Built-In Collectors</b><br/><sub>Major ATS platforms and custom enterprise career sites with ATS detection</sub></td>
    <td width="25%" align="center"><b>Source-Cited Research</b><br/><sub>News, reviews, salary benchmarks, and interview notes tied to verified URLs</sub></td>
    <td width="25%" align="center"><b>Dual-Layer Memory</b><br/><sub>Tenant-isolated hard settings and soft dialogue memory with conflict prompts</sub></td>
    <td width="25%" align="center"><b>Self-Hosted Privacy</b><br/><sub>Resume PII masking, AES-GCM cookie encryption, and strict per-user isolation</sub></td>
  </tr>
</table>

## Key Capabilities

### Multi-Channel Job Ingestion
- **Company career sites**: 27 built-in ATS and enterprise collectors with automatic ATS detection (`sniff.py`), incremental fetching, deduplication, and automatic expiration (21-day default retention).
- **Authenticated job boards**: Per-account isolated Chromium contexts read **BOSS Zhipin, Maimai, LinkedIn, Xiaohongshu, and 1point3acres** using each user's own session cookies on a low-frequency schedule.
- **X direct hiring & curator accounts**: Searches direct-hire posts tailored to each account's domain, distinguishes industry aggregators from actively hiring team leads/Staff/HR, and extracts specific openings from followed accounts.
- **Custom & manual sources**: Per-account career URLs, RSS/Atom feeds, and JSON API sources with strict SSRF validation, plus manual JD paste/import.

### Personalized Scoring & Filtering
- **Guided onboarding interview**: Establishes target roles, company types, regions, compensation floor, work-life balance floor, and visa requirements in a single structured flow.
- **Unified intent & exclusion controls**: Manage weights, keyword blocklists, and recruiter/agency filters in one place with immediate board re-filtering.
- **On-demand JD translation**: Translates non-Chinese job descriptions into Chinese on demand with content-hash caching and one-click toggle back to the original text.

### Evidence-Based Role Research
- Enriches board roles with **company news, employee sentiment, work-life balance, comparable compensation, and interview notes**.
- **Strict attribution**: Every factual claim must cite a verified source URL; unsupported claims are dropped, and insufficient evidence yields no score rather than fabricated output.

### Tenant-Isolated Dual-Layer Memory
- **Hard memory**: Explicit UI settings, weights, toggles, and hidden-company history with recorded reasons.
- **Soft memory**: Preferences extracted asynchronously from Ask Me and onboarding dialogues into a per-account `<username>_memory.md` file (200 lines / 25 KB default cap, consolidated after 5 minutes of idle time with daily catch-up).
- **Conflict protection**: Extracted preferences that conflict with hard settings (including direction and company-type weights) never overwrite silently; they are queued for explicit user confirmation.

### Daily Discovery & Briefings
- **Daily digest**: Summarizes top matches, fresh additions, and priority companies for the day.
- **Company & blogger discovery**: Recommends similar companies in batches based on each account's followed-company profile, alongside relevant X hiring curators.

### Multi-Account & Platform Governance
- Supports **email verification codes, GitHub OAuth, and password sign-in** with account linking/replacement and admin approval for new accounts.
- Dedicated **Platform** console for administrators to monitor LLM spend, account status, ingestion/audit logs, schedules, and global memory policy.
- Optional **Feishu Bitable** synchronization for maintaining target company lists, plus built-in user feedback submission.

---

## Architecture

```mermaid
flowchart TB
    User["Web Browser"] --> Caddy["Caddy Reverse Proxy (HTTPS)"]
    Caddy --> Web["FastAPI Server & Static UI (web)"]

    subgraph Storage["Data & Isolation Layer"]
        DB[("SQLite Database (app.db)")]
        Mem["Per-Account Memory (<username>_memory.md)"]
        Enc["AES-GCM Encrypted Site Cookies"]
    end

    Web --> DB
    Web --> Mem
    Web --> Enc

    subgraph Workers["Scheduling & Execution Layer"]
        Cron["Cron Jobs (daily.py / agent_run.py)"]
        Browser["Isolated Chromium Container (CDP :9223)"]
        Bridge["askme_bridge (Unix Socket)"]
        Relay["Optional HK Relay Proxy (HK_PROXY)"]
    end

    Cron --> Web
    Web --> Browser
    Browser --> Relay
    Web --> Bridge

    subgraph External["Models & External Services"]
        GLM["GLM API (Scoring / OCR / Memory / Fallback)"]
        CC["Claude Code / WebSearch"]
        XAPI["X API"]
        Feishu["Feishu Bitable"]
        Auth["SMTP / GitHub OAuth"]
    end

    Bridge --> CC
    Web --> GLM
    Web --> XAPI
    Web --> Feishu
    Web --> Auth
```

### Application Views

| View | Route | Purpose |
|---|---|---|
| **Jobs** | `/` | Scored job board, role details and research drawer, JD translation, daily digest, manual add |
| **Sources** | `/sources` | Source switches, authenticated site logins, followed companies, X curators, custom sources, discovery batches |
| **Settings** | `/settings` | Job intent (weights & exclusions), hidden history, account linking, preference memory controls, feedback |
| **Platform** | `/platform` | Admin-only console for spend, accounts, ingestion/audit logs, schedules, and global memory parameters |
| **Ask Me** | Floating widget | Conversational assistant for adjusting preferences and querying roles/companies; feeds soft memory extraction |

---

## Sources & Collectors

| Category | Coverage | Mechanism |
|---|---|---|
| **Shared ATS Platforms** | 15 major systems | Incremental HTTP collectors with decoupled parsing |
| **Enterprise Career Sites** | 12 major employers | Dedicated collectors plus automatic ATS detection (`sniff.py`) |
| **Authenticated Job Boards** | BOSS Zhipin, Maimai, LinkedIn, Xiaohongshu, 1point3acres | Isolated per-account Chromium contexts on scheduled intervals |
| **Social & Curator Feeds** | X direct-hire posts, industry aggregators, team leads / Staff / HR | X API search, post-to-role extraction, external JD link enrichment |
| **Custom & Manual Sources** | Career URLs, RSS/Atom, JSON APIs, pasted JDs | Strictly tenant-isolated with SSRF validation on outbound requests |

<details>
<summary><b>View all 27 built-in career-site collectors</b></summary>

- **Shared ATS (15):** `greenhouse`, `lever`, `ashby`, `workday`, `smartrecruiters`, `workable`, `recruitee`, `moka`, `feishu`, `beisen`, `herp`, `icims`, `oracle`, `successfactors`, `phenom`
- **Enterprise Sites (12):** `alibaba`, `amazon`, `apple`, `google`, `janestreet`, `kakao`, `microsoft`, `morganstanley`, `sea`, `singtel`, `tencent`, `toyota`

</details>

---

## Quick Start

### Local Development & Testing

Requires **Python 3.12** and [`uv`](https://docs.astral.sh/uv/). The frontend uses vanilla JavaScript with no build step.

```bash
cd backend
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt -r requirements-dev.txt

# Offline test suite (no network calls, no LLM API calls)
.venv/bin/python -m pytest -q
```

Initialize seed data and launch the board locally:

```bash
export GLM_API_KEY="your-glm-api-key"   # or set GLM_API_KEY_FILE
.venv/bin/python -m app.cli init
.venv/bin/python -m app.cli collect
.venv/bin/python -m app.cli score --limit 10

# Start FastAPI server (serves ../prototype_web_demo by default)
.venv/bin/uvicorn app.api:app --host 127.0.0.1 --port 8080
```

Visit `http://127.0.0.1:8080`. The SQLite database defaults to `backend/data/app.db` (override via `APP_DB`).

### Docker Compose Deployment

`docker-compose.yml` defines the `web` and `browser` services. Production deployments typically front `web` with **Caddy** (`deploy/Caddyfile`) for TLS and run `deploy/askme-bridge.service` for Ask Me and web research.

1. Create `/root/app.env` on the host with required secrets (never commit it) and prepare persistent directories `/srv/app-data` (writable by `uid 10001`) and `/srv/app-browser` (writable by `uid 10002`).
2. Replace placeholder domains and proxy addresses (`example.com`, `192.0.2.x`) with your own deployment values.
3. Build, start containers, and install cron and log rotation configs:

```bash
docker compose up -d --build
cp deploy/jobboard.cron /etc/cron.d/jobboard
cp deploy/jobboard.logrotate /etc/logrotate.d/jobboard
```

- `web` binds strictly to `127.0.0.1:8080` behind Caddy.
- `browser` exposes CDP port `9223` only on the internal Docker network.
- For overseas hosts accessing domestic job boards, configure `deploy/hk-relay/` and set `HK_PROXY` and `SITE_PROXY_*`.

---

## Configuration

Secrets may be supplied directly via environment variables or through matching `*_FILE` paths (stored in `/root/app.env` in production).

| Category | Variable | Default / Description |
|---|---|---|
| **Core** | `APP_DB` | `backend/data/app.db` (`/data/app.db` in Docker) |
| | `FRONTEND_DIR` | `prototype_web_demo/` |
| | `PUBLIC_URL` | External origin, e.g. `https://example.com` (OAuth callbacks) |
| | `COOKIE_KEY` | AES-GCM key encrypting per-account site cookies |
| **Models** | `GLM_API_KEY` / `GLM_API_KEY_FILE` | Zhipu GLM API key |
| | `GLM_BASE_URL` | `https://open.bigmodel.cn/api/paas/v4` |
| | `SCORE_MODEL` | `glm-5.3-flash` (job scoring) |
| | `ANALYSIS_MODEL` / `ANALYSIS_FALLBACK_MODEL` | `glm-5.4` / `glm-5.3-flash` (analysis & fallback) |
| | `MEMORY_MODEL` | `glm-5.3-flash` (soft-memory extraction & consolidation) |
| | `SCORE_WORKERS` | `4` (concurrent scoring workers) |
| | `HTTP_TIMEOUT` / `LLM_TIMEOUT` | `30` / `120` seconds |
| **Auth** | `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `MAIL_FROM` | Email OTP sign-in (SSL on port `465`, STARTTLS otherwise) |
| | `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET` | GitHub OAuth sign-in and account linking |
| **Integrations** | `X_BEARER_TOKEN` / `X_TOKEN_FILE` | X API read-only bearer token |
| | `FEISHU_BASE_TOKEN`, `FEISHU_APP_TOKEN`, `FEISHU_TABLE_ID` | Feishu Bitable company-list synchronization |
| **Browser & Proxy** | `BROWSER_CDP` | `browser:9223` (internal Chromium DevTools address) |
| | `ASKME_SOCKET` | `/askme/askme.sock` (`askme_bridge` Unix socket) |
| | `HK_PROXY` | Optional `http://host:port` proxy for domestic/unreachable hosts |
| | `SITE_PROXY_<KEY>` | Per-site proxy override (`SITE_PROXY_BOSS`, `SITE_PROXY_MAIMAI`, `SITE_PROXY_XHS`) |

<details>
<summary><b>Default runtime policies (editable in Platform settings)</b></summary>

| Parameter | Default | Description |
|---|---|---|
| `careersIntervalHours` | `3` | Career-site collection interval (hours) |
| `xIntervalHours` | `6` | X direct-hire search interval (hours) |
| `agentTimes` | `["09:30", "15:30"]` | Daily run times for authenticated sites (Asia/Singapore) |
| `jobMaxAgeDays` | `21` | Maximum age of retained job postings (days) |
| `hideRetentionDays` | `3` | Default retention for individually hidden jobs (days) |
| `memoryMaxLines` / `memoryMaxBytes` | `200` / `25600` | Soft-memory file limits per account (200 lines / 25 KB) |
| `memoryIdleSeconds` | `300` | Idle delay before soft-memory consolidation (seconds) |
| `memoryTtlDays` | `45` | Default soft-memory TTL (days) |
| `memoryScoringMaxChars` / `memoryDiscoveryMaxChars` | `800` / `800` | Character budget injected into scoring and discovery prompts |

</details>

---

## Operations & CLI

### Scheduled Jobs (`deploy/jobboard.cron`, Asia/Singapore)

| Schedule | Command | Responsibility |
|---|---|---|
| Every 3 hours | `python -m app.daily web` | Sync Feishu list, collect career sites & custom sources, prune stale jobs, score, and research |
| Daily 09:30 / 15:30 | `python -m app.daily x` | Fetch X direct-hire posts and followed-curator recommendations, then score |
| Daily 09:30 / 15:30 | `python -m app.agent_run` | Collect authenticated sites via isolated per-account Chromium contexts |
| Daily 05:30 | `python -m app.daily discover` | Summarize hide reasons, run soft-memory catch-up, recommend companies & X curators |
| Daily 04:50 | SQLite online backup | Snapshot `app.db` via `sqlite3.backup` with 14-day retention |

### CLI Reference (run inside `backend/`)

| Command | Description |
|---|---|
| `python -m app.cli init` | Create tables and load sample companies, placeholder resumes, and default preferences |
| `python -m app.cli collect [--company NAME]` | Fetch company career sites and refresh filters |
| `python -m app.cli score [--limit N] [--ignore-filters]` | Score new or updated job postings |
| `python -m app.cli show [--limit N] [--all]` | Display ranked job postings |
| `python -m app.cli enrich-x [--limit N] [--force] [--score]` | Fetch external JD links from X posts and optionally re-score |
| `python -m app.cli import-jobs --file PATH` | Import external or manual job JSON records (`-` reads stdin) |
| `python -m app.cli cost` | Report LLM usage, token counts, and estimated spend by task and model |
| `python -m app.cli prune [--days N] [--dry-run]` | Delete postings older than the configured retention period |
| `python -m app.cli sync-companies` / `add-companies` | Synchronize or append companies in Feishu Bitable |
| `python -m app.cli add-user` / `reset-password` / `make-admin` | Manage user accounts and admin roles |

---

## Security & Privacy

- **Strict tenant isolation**: Preferences, hidden history, custom sources, site cookies, and `<username>_memory.md` files are scoped per account and never shared across tenants.
- **Resume PII redaction before OCR**: Text-layer PDFs mask names (including pinyin), phone numbers, emails, ID numbers, and addresses—and strip photos and QR codes—before being sent to GLM-OCR. Scanned PDFs and images undergo the same masking immediately after OCR.
- **Encrypted session storage**: Authenticated job-board cookies are encrypted at rest using AES-GCM with a separate `COOKIE_KEY`; database backups alone cannot reconstruct any login session.
- **Least privilege & SSRF defense**: Custom source URLs and every redirect hop are validated against public HTTP/S addresses. `askme_bridge` listens on a Unix socket accessible only to container `uid 10001` and disables all tools except optional `WebSearch`.
- **Sanitized publishing**: `tools/publish_public.py` exports a clean copy to the public repository, replacing real domains/addresses and scanning every file for common secret patterns before committing.

---

## Repository Layout

```text
.
├── backend/                  # Python 3.12 · FastAPI · SQLite backend (see backend/README.md)
│   ├── app/                  # Collectors, scoring, research, memory, auth, API, and CLI
│   ├── seed/                 # Sample company list and placeholder resumes
│   └── tests/                # Offline unit and integration tests
├── prototype_web_demo/       # Vanilla JavaScript web app and login page (no build step)
├── browser/                  # Isolated Chromium container (Xvfb + CDP)
├── deploy/                   # Caddyfile, cron, systemd unit, deploy scripts, and HK relay
├── tools/                    # Sanitized public export utility (publish_public.py)
└── docker-compose.yml        # web + browser service orchestration
```

> **Note:** The public repository is an automatically sanitized snapshot. Deployment hosts and domains are replaced with placeholders (`example.com`, `192.0.2.x`), and secret files, local databases, internal design specs, and task lists are excluded.

---

## Roadmap

- [ ] Improve keyword search and recall across all job sources
- [ ] Reduce redundant re-scoring passes and model cost
- [ ] Add context compression for long Ask Me conversations
- [ ] Support role-specific resume tailoring recommendations
- [ ] Add email/Feishu notifications and Feishu OAuth sign-in

---

<div align="center">
  <sub>Personal Job Search Assistant · Issues and suggestions are welcome</sub>
</div>
