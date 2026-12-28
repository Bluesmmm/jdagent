<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/hero-en-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/hero-en-light.svg" />
  <img src="assets/hero-en-light.svg" alt="Personal Job Search Assistant" width="100%" />
</picture>

<br />

<p><b>English</b> · <a href="README.zh-CN.md">简体中文</a></p>

<p>
  <img src="https://img.shields.io/badge/Python-3.12-3f3d38?style=flat-square&logo=python&logoColor=white" alt="Python 3.12" />
  <img src="https://img.shields.io/badge/FastAPI-Backend-d97757?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/Docker-Ready-3f3d38?style=flat-square&logo=docker&logoColor=white" alt="Docker Ready" />
  <img src="https://img.shields.io/badge/Self--Hosted-Private-d97757?style=flat-square" alt="Self-Hosted Private" />
</p>

<p>
  <a href="#how-it-works">How It Works</a> ·
  <a href="#highlights">Highlights</a> ·
  <a href="#product-overview">Overview</a> ·
  <a href="#workspace">Workspace</a> ·
  <a href="#trust--privacy">Trust</a> ·
  <a href="#get-started">Get Started</a>
</p>

</div>

---

## How It Works

<table>
  <tr>
    <td width="33%" valign="top">
      <p><b>01 · Connect your sources</b></p>
      <sub>Follow target companies, X hiring curators, and personal job-board accounts—or paste any role directly.</sub>
    </td>
    <td width="33%" valign="top">
      <p><b>02 · Review researched matches</b></p>
      <sub>Every opening is ranked against your resume and preferences, paired with cited company briefs and on-demand translation.</sub>
    </td>
    <td width="33%" valign="top">
      <p><b>03 · Refine through dialogue</b></p>
      <sub>Adjust priorities or ask questions in Ask Me. Learned preferences never overwrite your saved settings without asking.</sub>
    </td>
  </tr>
</table>

## Highlights

<table>
  <tr>
    <td width="50%" valign="top">
      <p><b>One feed across every channel</b></p>
      <sub>Pulls openings from 27 built-in career-site collectors, 5 major job boards (BOSS Zhipin, Maimai, LinkedIn, Xiaohongshu, 1point3acres), X direct-hire posts, and custom feeds.</sub>
    </td>
    <td width="50%" valign="top">
      <p><b>Evidence over guesswork</b></p>
      <sub>Each researched brief covers news, employee sentiment, work-life balance, comparable pay, and interviews—every claim links back to a verified source.</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <p><b>Memory that respects your rules</b></p>
      <sub>Explicit preferences live separately from chat-derived memory. Whenever the two disagree, you receive a prompt before anything changes.</sub>
    </td>
    <td width="50%" valign="top">
      <p><b>Ready for personal or team use</b></p>
      <sub>Supports email codes, GitHub sign-in, and passwords with admin approval, optional Feishu table sync, and a built-in usage console.</sub>
    </td>
  </tr>
</table>

## Product Overview

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/architecture-en-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/architecture-en-light.svg" />
  <img src="assets/architecture-en-light.svg" alt="Product overview: Sources, Intelligence Core, and Your Workspace" width="100%" />
</picture>

## Workspace

| Area | Path | What You Do Here |
| --- | --- | --- |
| **Jobs** | `/` | Browse ranked openings, read cited briefs, translate JDs, and view daily digests |
| **Sources** | `/sources` | Manage career sites, account logins, X curators, custom feeds, and daily discovery |
| **Settings** | `/settings` | Set intent and exclusions, review hidden roles, link accounts, and control memory |
| **Platform** | `/platform` | Admin view for accounts, model usage, schedules, logs, and memory policy |
| **Ask Me** | Floating | Ask about roles or companies and update preferences in plain language |

## Trust & Privacy

- **Isolated per account** — Preferences, hidden history, custom feeds, logins, and dialogue memory belong strictly to each user.
- **Resume privacy first** — Personal identifiers (name, phone, email, ID, address, photo, QR code) are masked before OCR or analysis whenever possible.
- **Protected login sessions** — Stored job-board sessions are encrypted separately from the database so backups alone cannot restore access.
- **Verified sources only** — Unsupported claims are dropped instead of inventing facts or scores.

## Get Started

**Local preview** — requires Python 3.12 and [`uv`](https://docs.astral.sh/uv/); the frontend needs no build step.

```bash
cd backend
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt -r requirements-dev.txt
export GLM_API_KEY="your-glm-api-key"
.venv/bin/python -m app.cli init && .venv/bin/uvicorn app.api:app --port 8080
```

**Self-hosted deployment** — configure `/root/app.env`, update placeholder domains in `deploy/`, and launch with Docker Compose.

```bash
docker compose up -d --build
cp deploy/jobboard.cron /etc/cron.d/jobboard
cp deploy/jobboard.logrotate /etc/logrotate.d/jobboard
```

<details>
<summary><b>Technical reference (collectors, configuration, schedules, CLI &amp; layout)</b></summary>

**Built-in career-site collectors (27)**

- **Shared ATS (15):** `greenhouse`, `lever`, `ashby`, `workday`, `smartrecruiters`, `workable`, `recruitee`, `moka`, `feishu`, `beisen`, `herp`, `icims`, `oracle`, `successfactors`, `phenom`
- **Enterprise sites (12):** `alibaba`, `amazon`, `apple`, `google`, `janestreet`, `kakao`, `microsoft`, `morganstanley`, `sea`, `singtel`, `tencent`, `toyota`

**Environment variables** (secrets also accept `*_FILE` paths)

| Group | Variables | Notes |
| --- | --- | --- |
| Core | `APP_DB`, `FRONTEND_DIR`, `PUBLIC_URL`, `COOKIE_KEY` | SQLite path, static UI dir, OAuth origin, AES-GCM cookie key |
| Models | `GLM_API_KEY`, `GLM_BASE_URL`, `SCORE_MODEL`, `ANALYSIS_MODEL`, `ANALYSIS_FALLBACK_MODEL`, `MEMORY_MODEL` | Defaults: `glm-5.3-flash` scoring/memory, `glm-5.4` analysis (`SCORE_WORKERS=4`) |
| Auth | `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `MAIL_FROM`, `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET` | Email OTP (`465` SSL / STARTTLS) and GitHub OAuth |
| Integrations | `X_BEARER_TOKEN`, `FEISHU_BASE_TOKEN`, `FEISHU_APP_TOKEN`, `FEISHU_TABLE_ID` | X read-only API and Feishu Bitable company sync |
| Runtime | `BROWSER_CDP`, `ASKME_SOCKET`, `HK_PROXY`, `SITE_PROXY_<KEY>` | `browser:9223`, `/askme/askme.sock`, optional HTTP proxies |

**Default runtime policies** (editable in Platform settings)

- `careersIntervalHours=3` · `xIntervalHours=6` · `agentTimes=["09:30","15:30"]`
- `jobMaxAgeDays=21` · `hideRetentionDays=3`
- `memoryMaxLines=200` · `memoryMaxBytes=25600` · `memoryIdleSeconds=300` · `memoryTtlDays=45`

**Scheduled jobs** (`deploy/jobboard.cron`, Asia/Singapore)

| Schedule | Command | Responsibility |
| --- | --- | --- |
| Every 3 h | `python -m app.daily web` | Sync Feishu list, collect career sites & custom sources, prune, score, research |
| 09:30 / 15:30 | `python -m app.daily x` | Fetch X direct-hire posts and curator recommendations, then score |
| 09:30 / 15:30 | `python -m app.agent_run` | Read authenticated job boards via isolated per-account Chromium contexts |
| 05:30 | `python -m app.daily discover` | Summarize hide reasons, consolidate memory, recommend companies & curators |
| 04:50 | SQLite online backup | `sqlite3.backup` snapshot with 14-day retention |

**CLI commands** (run inside `backend/` with `python -m app.cli ...`)

- `init` · `collect [--company NAME]` · `score [--limit N] [--ignore-filters]` · `show [--limit N] [--all]`
- `enrich-x [--limit N] [--force] [--score]` · `import-jobs --file PATH` · `cost` · `prune [--days N] [--dry-run]`
- `sync-companies` / `add-companies` · `add-user` / `reset-password` / `make-admin`

**Offline tests & security notes**

- Run `.venv/bin/python -m pytest -q` inside `backend/` (no network or model calls required).
- Custom feed URLs and redirects validate against public HTTP/S targets (SSRF protection).
- `askme_bridge` listens on a `uid 10001` Unix socket with all tools disabled except optional `WebSearch`.
- `tools/publish_public.py` replaces real hosts/domains and scans every file for secret patterns before publishing.

**Repository layout**

```text
assets/               # Light/dark brand banners and architecture diagrams (EN & ZH)
backend/              # FastAPI API, collectors, scoring, memory, CLI, and tests
prototype_web_demo/   # Vanilla JS web interface and login page
browser/              # Isolated Chromium container (Xvfb + CDP)
deploy/               # Caddyfile, cron, systemd unit, deploy & relay scripts
tools/                # Sanitized public export utility (publish_public.py)
docker-compose.yml    # web + browser service orchestration
```

</details>

## Roadmap

- [ ] Broader cross-source keyword search
- [ ] Fewer redundant re-scoring passes
- [ ] Longer Ask Me conversations with automatic summarization
- [ ] Role-specific resume tailoring suggestions
- [ ] Email / Feishu alerts and Feishu sign-in

---

<div align="center">
  <sub>Personal Job Search Assistant · <a href="README.zh-CN.md">简体中文</a> · Feedback and issues are welcome</sub>
</div>
