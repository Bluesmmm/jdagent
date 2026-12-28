<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/hero-zh-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/hero-zh-light.svg" />
  <img src="assets/hero-zh-light.svg" alt="个人求职助手" width="100%" />
</picture>

<br />

<p><a href="README.md">English</a> · <b>简体中文</b></p>

<p>
  <img src="https://img.shields.io/badge/Python-3.12-3f3d38?style=flat-square&logo=python&logoColor=white" alt="Python 3.12" />
  <img src="https://img.shields.io/badge/FastAPI-Backend-d97757?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/Docker-Ready-3f3d38?style=flat-square&logo=docker&logoColor=white" alt="Docker Ready" />
  <img src="https://img.shields.io/badge/Self--Hosted-Private-d97757?style=flat-square" alt="Self-Hosted Private" />
</p>

<p>
  <a href="#使用流程">使用流程</a> ·
  <a href="#核心亮点">核心亮点</a> ·
  <a href="#产品概览">产品概览</a> ·
  <a href="#工作台">工作台</a> ·
  <a href="#隐私与可信">隐私</a> ·
  <a href="#快速开始">快速开始</a>
</p>

</div>

---

## 使用流程

<table>
  <tr>
    <td width="33%" valign="top">
      <p><b>01 · 连接招聘来源</b></p>
      <sub>关注目标公司、X 招聘博主与个人招聘平台账号，也可随时粘贴任意岗位链接或正文。</sub>
    </td>
    <td width="33%" valign="top">
      <p><b>02 · 查看调研后的匹配结果</b></p>
      <sub>每个岗位按您的简历与偏好排序，附上带来源链接的公司调研摘要，并支持外语 JD 按需翻译。</sub>
    </td>
    <td width="33%" valign="top">
      <p><b>03 · 通过对话持续调整</b></p>
      <sub>在 Ask Me 中提问或表达新偏好；对话提取的记忆不会在未经确认时覆盖已保存的设置。</sub>
    </td>
  </tr>
</table>

## 核心亮点

<table>
  <tr>
    <td width="50%" valign="top">
      <p><b>多渠道岗位统一汇总</b></p>
      <sub>覆盖 27 个内置官网采集器、5 个主流招聘平台（BOSS 直聘、脉脉、LinkedIn、小红书、一亩三分地）、X 直招动态与自定义订阅源。</sub>
    </td>
    <td width="50%" valign="top">
      <p><b>调研结论有据可查</b></p>
      <sub>围绕公司新闻、员工评价、工作节奏、对标薪酬与面试记录生成摘要，每条结论均附可核验的来源链接。</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <p><b>记忆尊重您的设置</b></p>
      <sub>界面开关与对话偏好分开保存；两者发生冲突时先弹窗提醒，由您决定是否修改设置。</sub>
    </td>
    <td width="50%" valign="top">
      <p><b>兼顾个人与小团队使用</b></p>
      <sub>支持邮箱验证码、GitHub 登录与密码登录，新账号需管理员审批，可选同步飞书多维表格并查看用量。</sub>
    </td>
  </tr>
</table>

## 产品概览

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/architecture-zh-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/architecture-zh-light.svg" />
  <img src="assets/architecture-zh-light.svg" alt="产品概览：信息来源、智能处理中心与个人工作台" width="100%" />
</picture>

## 工作台

| 页面 | 路径 | 主要用途 |
| --- | --- | --- |
| **岗位** | `/` | 查看评分排序、公司调研详情、JD 翻译与每日简报 |
| **来源** | `/sources` | 管理官网列表、平台登录、X 博主、自定义源与每日推荐 |
| **设置** | `/settings` | 配置求职意向与排除条件、查看隐藏记录、绑定账号与管理记忆 |
| **平台管理** | `/platform` | 管理员查看账号、模型用量、定时计划、日志与全局记忆策略 |
| **Ask Me** | 浮窗 | 用自然语言查询岗位或公司，随时更新求职偏好 |

## 隐私与可信

- **按账号隔离** — 偏好设置、隐藏记录、自定义源、平台登录与对话记忆互不可见。
- **简历脱敏** — 在识别或分析前尽可能遮蔽姓名、电话、邮箱、证件号、地址、照片与二维码。
- **登录态加密** — 招聘平台会话与数据库分开加密保管，仅凭数据库备份无法恢复登录态。
- **只保留有依据的内容** — 缺少可核验来源的陈述直接丢弃，不编造事实或评分。

## 快速开始

**本地体验** — 需要 Python 3.12 与 [`uv`](https://docs.astral.sh/uv/)，前端无需构建。

```bash
cd backend
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt -r requirements-dev.txt
export GLM_API_KEY="your-glm-api-key"
.venv/bin/python -m app.cli init && .venv/bin/uvicorn app.api:app --port 8080
```

**私有化部署** — 配置 `/root/app.env`，替换 `deploy/` 中的占位域名后通过 Docker Compose 启动。

```bash
docker compose up -d --build
cp deploy/jobboard.cron /etc/cron.d/jobboard
cp deploy/jobboard.logrotate /etc/logrotate.d/jobboard
```

<details>
<summary><b>技术参考（采集器清单、环境变量、定时任务、命令行与目录）</b></summary>

**内置官网采集器（27）**

- **通用 ATS（15）：** `greenhouse`、`lever`、`ashby`、`workday`、`smartrecruiters`、`workable`、`recruitee`、`moka`、`feishu`、`beisen`、`herp`、`icims`、`oracle`、`successfactors`、`phenom`
- **企业官网（12）：** `alibaba`、`amazon`、`apple`、`google`、`janestreet`、`kakao`、`microsoft`、`morganstanley`、`sea`、`singtel`、`tencent`、`toyota`

**环境变量**（密钥同样支持对应的 `*_FILE` 文件路径）

| 分类 | 变量 | 说明 |
| --- | --- | --- |
| 基础 | `APP_DB`、`FRONTEND_DIR`、`PUBLIC_URL`、`COOKIE_KEY` | SQLite 路径、静态前端目录、OAuth 回调域名、Cookie 的 AES-GCM 密钥 |
| 模型 | `GLM_API_KEY`、`GLM_BASE_URL`、`SCORE_MODEL`、`ANALYSIS_MODEL`、`ANALYSIS_FALLBACK_MODEL`、`MEMORY_MODEL` | 默认 `glm-5.3-flash` 评分与记忆，`glm-5.4` 分析（`SCORE_WORKERS=4`） |
| 登录 | `SMTP_HOST`、`SMTP_PORT`、`SMTP_USER`、`SMTP_PASSWORD`、`MAIL_FROM`、`GITHUB_CLIENT_ID`、`GITHUB_CLIENT_SECRET` | 邮箱验证码（`465` SSL / STARTTLS）与 GitHub OAuth |
| 集成 | `X_BEARER_TOKEN`、`FEISHU_BASE_TOKEN`、`FEISHU_APP_TOKEN`、`FEISHU_TABLE_ID` | X 只读 API 与飞书多维表格公司同步 |
| 运行时 | `BROWSER_CDP`、`ASKME_SOCKET`、`HK_PROXY`、`SITE_PROXY_<KEY>` | `browser:9223`、`/askme/askme.sock` 及可选 HTTP 代理 |

**默认运行策略**（可在平台管理页修改）

- `careersIntervalHours=3` · `xIntervalHours=6` · `agentTimes=["09:30","15:30"]`
- `jobMaxAgeDays=21` · `hideRetentionDays=3`
- `memoryMaxLines=200` · `memoryMaxBytes=25600` · `memoryIdleSeconds=300` · `memoryTtlDays=45`

**定时任务**（`deploy/jobboard.cron`，Asia/Singapore）

| 时间 | 命令 | 说明 |
| --- | --- | --- |
| 每 3 小时 | `python -m app.daily web` | 同步飞书列表、采集官网与自定义源、清理过期岗位、评分与调研 |
| 09:30 / 15:30 | `python -m app.daily x` | 抓取 X 直招与关注博主推荐岗位并评分 |
| 09:30 / 15:30 | `python -m app.agent_run` | 通过隔离 Chromium 会话按账号采集登录平台 |
| 05:30 | `python -m app.daily discover` | 汇总隐藏原因、整理软记忆、推荐相似公司与博主 |
| 04:50 | SQLite 在线备份 | `sqlite3.backup` 快照备份，保留 14 天 |

**命令行工具**（在 `backend/` 下执行 `python -m app.cli ...`）

- `init` · `collect [--company NAME]` · `score [--limit N] [--ignore-filters]` · `show [--limit N] [--all]`
- `enrich-x [--limit N] [--force] [--score]` · `import-jobs --file PATH` · `cost` · `prune [--days N] [--dry-run]`
- `sync-companies` / `add-companies` · `add-user` / `reset-password` / `make-admin`

**离线测试与安全机制**

- 在 `backend/` 下运行 `.venv/bin/python -m pytest -q`（无需联网与模型调用）。
- 自定义源 URL 及每次重定向均校验为公网 HTTP/S 地址（SSRF 防护）。
- `askme_bridge` 仅通过 `uid 10001` 可访问的 Unix Socket 提供服务，除可选 `WebSearch` 外关闭全部工具。
- `tools/publish_public.py` 在导出公开副本前自动替换真实域名与地址，并扫描常见密钥特征。

**目录结构**

```text
assets/               # 浅色/深色横幅与架构图（中英文）
backend/              # FastAPI 接口、采集器、评分、记忆、命令行与测试
prototype_web_demo/   # 原生 JS 前端与登录页
browser/              # 隔离 Chromium 容器（Xvfb + CDP）
deploy/               # Caddyfile、cron、systemd、部署与代理脚本
tools/                # 脱敏导出工具（publish_public.py）
docker-compose.yml    # web 与 browser 服务编排
```

</details>

## 后续规划

- [ ] 扩大跨来源关键词搜索召回
- [ ] 减少重复评分开销
- [ ] 为长 Ask Me 对话增加自动摘要
- [ ] 支持按岗位定制简历建议
- [ ] 增加邮件 / 飞书提醒与飞书登录

---

<div align="center">
  <sub>个人求职助手 · <a href="README.md">English</a> · 欢迎提交 Issue 与建议</sub>
</div>
