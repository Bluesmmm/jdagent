<div align="center">

<img src="prototype_web_demo/favicon.svg" alt="个人求职助手" width="64" height="64" />

# 个人求职助手

**可自托管、多租户隔离的 AI 求职看板与公司调研工作台**

汇总企业官网、X 及个人招聘平台账号的岗位，按简历与偏好自动评分，并生成带来源链接的公司调研摘要。

<p><a href="README.md">English</a> · <b>简体中文</b></p>

<p>
  <img src="https://img.shields.io/badge/Python-3.12-3f3d38?style=flat-square&logo=python&logoColor=white" alt="Python 3.12" />
  <img src="https://img.shields.io/badge/FastAPI-Backend-d97757?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/SQLite-Storage-3f3d38?style=flat-square&logo=sqlite&logoColor=white" alt="SQLite" />
  <img src="https://img.shields.io/badge/Docker-Compose-d97757?style=flat-square&logo=docker&logoColor=white" alt="Docker Compose" />
  <img src="https://img.shields.io/badge/Multi--Tenant-Isolated-57534e?style=flat-square" alt="Multi-Tenant" />
</p>

<p>
  <a href="#核心功能">核心功能</a> ·
  <a href="#系统架构">系统架构</a> ·
  <a href="#快速开始">快速开始</a> ·
  <a href="#配置说明">配置说明</a> ·
  <a href="#安全与隐私">安全与隐私</a>
</p>

</div>

---

<table>
  <tr>
    <td width="25%" align="center"><b>27 个内置采集器</b><br/><sub>15 套 ATS 与 12 家企业官网</sub></td>
    <td width="25%" align="center"><b>有据调研</b><br/><sub>每条结论附带可核验来源链接</sub></td>
    <td width="25%" align="center"><b>双层记忆</b><br/><sub>硬设置与对话偏好租户隔离</sub></td>
    <td width="25%" align="center"><b>隐私保护</b><br/><sub>简历脱敏与 Cookie 加密存储</sub></td>
  </tr>
</table>

## 核心功能

- **多渠道采集** — 内置 27 个官网采集器并支持 ATS 自动识别（`sniff.py`）；通过隔离的 Chromium 会话按账号读取 **BOSS 直聘、脉脉、LinkedIn、小红书、一亩三分地** 5 个平台；支持 X 直招检索与博主追踪、自定义 URL / RSS / JSON 源以及手动粘贴 JD。
- **个性化评分与翻译** — 首次引导记录目标方向、地区、薪资、工作生活平衡及签证要求；求职意向与排除条件统一配置并即时重筛；非中文 JD 支持按需翻译、结果缓存与原文切换。
- **有依据的公司调研** — 补充公司新闻、员工评价、工作节奏、对标薪酬与面试记录。缺少可核验链接的陈述直接丢弃，不编造结论。
- **双层租户记忆** — 界面开关与权重作为硬记忆，对话中提取的偏好写入各账号独立的 `<username>_memory.md`（软记忆，默认上限 200 行 / 25 KB）。软记忆与硬设置冲突时弹窗提醒，不静默覆盖。
- **每日推荐与简报** — 生成当日匹配岗位简报，并按已关注公司画像批量推荐相似公司及 X 招聘博主（区分行业汇总博主与活跃招聘的团队负责人、Staff、HR）。
- **多账号与平台管理** — 支持邮箱验证码、GitHub OAuth 与密码登录，新账号需管理员审批；可选同步飞书多维表格；管理员可在平台管理页查看模型花费、账号状态、日志与定时任务。

<details>
<summary><b>查看全部 27 个内置官网采集器</b></summary>

- **通用 ATS（15）：** `greenhouse`、`lever`、`ashby`、`workday`、`smartrecruiters`、`workable`、`recruitee`、`moka`、`feishu`、`beisen`、`herp`、`icims`、`oracle`、`successfactors`、`phenom`
- **企业官网（12）：** `alibaba`、`amazon`、`apple`、`google`、`janestreet`、`kakao`、`microsoft`、`morganstanley`、`sea`、`singtel`、`tencent`、`toyota`

</details>

## 系统架构

```mermaid
flowchart TB
    Browser["浏览器"] --> Caddy["Caddy（HTTPS）"] --> Web["FastAPI 与静态前端（web）"]
    Web --> Data[("SQLite · 账号记忆 · 加密 Cookie")]
    Web --> Chrome["隔离 Chromium（CDP :9223）"] --> Relay["可选代理 HK_PROXY"]
    Web --> Bridge["askme_bridge（Unix Socket）"] --> CC["Claude Code / WebSearch"]
    Web --> Ext["GLM API · X API · 飞书多维表格 · SMTP / OAuth"]
    Cron["定时任务（daily.py / agent_run.py）"] --> Web
```

| 页面 | 路径 | 用途 |
|---|---|---|
| **岗位** | `/` | 岗位评分看板、调研抽屉、JD 翻译、每日简报、手动添加 |
| **来源** | `/sources` | 采集开关、平台登录、关注公司、X 博主、自定义源、每日发现 |
| **设置** | `/settings` | 求职意向与排除条件、隐藏记录、账号绑定、记忆管理、问题反馈 |
| **平台管理** | `/platform` | 管理员查看模型花费、账号、日志、定时计划与全局记忆参数 |
| **Ask Me** | 浮窗 | 对话调整偏好、查询岗位与公司，并参与软记忆提取 |

## 快速开始

### 本地开发

需要 **Python 3.12** 与 [`uv`](https://docs.astral.sh/uv/)，前端为原生 JavaScript，无需构建。

```bash
cd backend
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt -r requirements-dev.txt
.venv/bin/python -m pytest -q                         # 离线测试集

export GLM_API_KEY="your-glm-api-key"
.venv/bin/python -m app.cli init
.venv/bin/python -m app.cli collect
.venv/bin/python -m app.cli score --limit 10
.venv/bin/uvicorn app.api:app --host 127.0.0.1 --port 8080
```

### Docker Compose 部署

`docker-compose.yml` 包含 `web`（仅监听 `127.0.0.1:8080`）与 `browser`（内部 CDP `:9223`）两个服务。

1. 在宿主机准备 `/root/app.env` 写入密钥，并创建可写目录 `/srv/app-data`（`uid 10001`）与 `/srv/app-browser`（`uid 10002`）。
2. 将 `deploy/` 中的占位域名与地址（`example.com`、`192.0.2.x`）替换为实际配置；海外服务器如需访问国内招聘站点，可配置 `HK_PROXY` 或 `SITE_PROXY_*`。
3. 启动服务并安装定时任务与日志轮转配置：

```bash
docker compose up -d --build
cp deploy/jobboard.cron /etc/cron.d/jobboard
cp deploy/jobboard.logrotate /etc/logrotate.d/jobboard
```

## 配置说明

密钥可直接通过环境变量传入，也可通过对应的 `*_FILE` 变量指向文件。

| 分类 | 变量 | 默认值 / 说明 |
|---|---|---|
| **基础** | `APP_DB`、`FRONTEND_DIR`、`PUBLIC_URL`、`COOKIE_KEY` | `backend/data/app.db`、`prototype_web_demo/`、OAuth 回调域名、Cookie 的 AES-GCM 加密密钥 |
| **模型** | `GLM_API_KEY`、`GLM_BASE_URL`、`SCORE_MODEL`、`ANALYSIS_MODEL`、`ANALYSIS_FALLBACK_MODEL`、`MEMORY_MODEL` | 评分与记忆默认 `glm-5.3-flash`，分析默认 `glm-5.4`（`SCORE_WORKERS=4`） |
| **登录** | `SMTP_HOST`、`SMTP_PORT`、`SMTP_USER`、`SMTP_PASSWORD`、`MAIL_FROM`、`GITHUB_CLIENT_ID`、`GITHUB_CLIENT_SECRET` | 邮箱验证码登录（`465` 端口走 SSL，其余走 STARTTLS）与 GitHub OAuth |
| **外部集成** | `X_BEARER_TOKEN`、`FEISHU_BASE_TOKEN`、`FEISHU_APP_TOKEN`、`FEISHU_TABLE_ID` | X 只读 API 与飞书多维表格公司列表同步 |
| **运行时** | `BROWSER_CDP`、`ASKME_SOCKET`、`HK_PROXY`、`SITE_PROXY_<KEY>` | `browser:9223`、`/askme/askme.sock` 及可选 HTTP 代理 |

<details>
<summary><b>默认策略、定时任务与命令行参考</b></summary>

**运行默认值**（可在平台管理页修改）：
- `careersIntervalHours=3` · `xIntervalHours=6` · `agentTimes=["09:30","15:30"]`
- `jobMaxAgeDays=21` · `hideRetentionDays=3`
- `memoryMaxLines=200` · `memoryMaxBytes=25600` · `memoryIdleSeconds=300` · `memoryTtlDays=45`

**定时任务**（`deploy/jobboard.cron`，Asia/Singapore）：

| 时间 | 命令 | 说明 |
|---|---|---|
| 每 3 小时 | `python -m app.daily web` | 同步飞书表格、采集官网与自定义源、清理过期岗位、评分与调研 |
| 09:30 / 15:30 | `python -m app.daily x` | 抓取 X 直招与关注博主推荐岗位并评分 |
| 09:30 / 15:30 | `python -m app.agent_run` | 通过隔离的 Chromium 按账号采集已登录招聘平台 |
| 05:30 | `python -m app.daily discover` | 汇总隐藏原因、软记忆每日补漏、推荐公司与 X 博主 |
| 04:50 | SQLite 在线备份 | 使用 `sqlite3.backup` 快照备份，保留 14 天 |

**命令行工具**（在 `backend/` 下执行 `python -m app.cli ...`）：
`init` · `collect [--company NAME]` · `score [--limit N] [--ignore-filters]` · `show [--limit N] [--all]` · `enrich-x [--limit N] [--force] [--score]` · `import-jobs --file PATH` · `cost` · `prune [--days N] [--dry-run]` · `sync-companies` / `add-companies` · `add-user` / `reset-password` / `make-admin`

</details>

## 安全与隐私

- **租户隔离** — 偏好设置、隐藏记录、自定义源、平台 Cookie 与 `<username>_memory.md` 按账号分开保存，互不可见。
- **简历脱敏** — 文本型 PDF 在送往 GLM-OCR 前遮蔽姓名、电话、邮箱、证件号与地址，并清除照片和二维码；扫描件与图片在识别后立即执行同样脱敏。
- **会话加密** — 招聘平台登录 Cookie 使用独立 `COOKIE_KEY` 做 AES-GCM 加密，仅凭数据库备份无法恢复登录态。
- **SSRF 防护与最小权限** — 自定义源 URL 及每次重定向均校验为公网 HTTP/S 地址。`askme_bridge` 仅通过 `uid 10001` 可访问的 Unix Socket 提供服务，除可选 `WebSearch` 外关闭全部工具。
- **脱敏发布** — `tools/publish_public.py` 导出公开仓库副本前自动替换真实域名与地址，并扫描常见密钥特征。

## 目录结构与规划

```text
backend/              # FastAPI 后端、采集器、评分、记忆、命令行与测试
prototype_web_demo/   # 原生 JS 前端页面与登录页（无需构建）
browser/              # 隔离 Chromium 容器（Xvfb + CDP）
deploy/               # Caddyfile、cron、systemd、部署与代理脚本
tools/                # 脱敏导出工具（publish_public.py）
docker-compose.yml    # web 与 browser 服务编排
```

- [ ] 改善跨来源关键词搜索召回
- [ ] 减少重复评分与模型开销
- [ ] 为长 Ask Me 对话增加上下文压缩
- [ ] 支持按岗位定制简历修改建议
- [ ] 增加邮件 / 飞书通知与飞书 OAuth 登录

---

<div align="center">
  <sub>个人求职助手 · <a href="README.md">English</a> · 欢迎提交 Issue 与建议</sub>
</div>
