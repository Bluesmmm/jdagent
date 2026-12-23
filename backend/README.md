# 后端

设计见 `../docs/backend-design.md`。已经上线：采集、去重、筛选和打分，看板和接口，多账号（邮箱验证码、GitHub、账号密码登录），问询和 Ask Me，上传简历打码识别，每人自己登录的 BOSS直聘 / 脉脉 / LinkedIn，X 直招和 X 博主，飞书推送，意见与建议，管理员的平台页。平台不限职业、没有固定地区：每个账号有自己的方向、公司类型、地区、薪资单位、公司名单和 X 博主（设计文档 6.1 节）。

## 本地运行

```bash
cd backend
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt -r requirements-dev.txt

.venv/bin/python -m pytest -q                         # 测试不联网、不调用模型

export GLM_API_KEY_FILE=../apikey-rate.md             # 打分用的标准 API key
.venv/bin/python -m app.cli init                      # 建表，导入示例公司、临时简历、默认偏好
.venv/bin/python -m app.cli collect                   # 抓取所有公司的招聘系统
.venv/bin/python -m app.cli score --limit 10          # 给新岗位和 JD 有变化的岗位打分
.venv/bin/python -m app.cli show                      # 按分数列出岗位（加 --all 显示被偏好收起的岗位）
.venv/bin/python -m app.cli cost                      # 模型用量和费用
```

数据库默认在 `data/app.db`（不进 git），可以用 `APP_DB` 改位置。

## 目录

| 位置 | 作用 |
|---|---|
| `app/collectors/` | 29 种招聘系统和公司官网（含 Oracle、SuccessFactors、Phenom），解析和联网请求分开写；`sniff.py` 从招聘页认出用的是哪套系统 |
| `app/pipeline.py` | 采集入库、去重、下线、清理三周前的岗位、筛选、批量打分 |
| `app/daily.py` | 定时任务：`web`（每 3 小时）、`x`（9:30、15:30）、`discover`（每天） |
| `app/agent.py`, `agent_run.py`, `browser.py`, `logins.py` | 用每人自己的登录看 BOSS直聘、脉脉、LinkedIn（9:30、15:30），登录加密保存 |
| `app/x_source.py`, `bloggers.py` | X 直招帖（按每个人的方向搜）；X 博主的推荐、关注和读帖 |
| `app/scoring.py`, `prefs.py`, `userprefs.py` | 打分提示词、筛选规则（地区、薪资币种、签证）、每个账号的偏好 |
| `app/research.py`, `company_site.py`, `websearch.py` | 岗位页的深度分析：公司图标、动态、风评、自由度，可比岗位的薪资，面试；每个要点注明出处（设计文档 6.2 节） |
| `app/places.py` | 城市和国家：岗位在哪、大家想去哪 |
| `app/following.py`, `discovery.py`, `taste.py` | 每个账号的公司名单和找它们的招聘页；推荐新公司 |
| `app/memory.py`, `names.py` | 隐藏记录：隐藏过的岗位与公司及原因，供推荐、评分与 Ask Me 参考；判断两个名称是否为同一家公司、是否为猎头 |
| `app/auth.py`, `signin.py`, `mailer.py` | 账号和会话；邮箱验证码、GitHub 登录、昵称 |
| `app/askme.py`, `interview.py` | Ask Me 和问询（经服务器上的 Claude Code，见 `../deploy/askme_bridge.py`） |
| `app/reader.py`, `redact.py`, `files.py` | 上传文件：先打码，再用 GLM-OCR 识别 |
| `app/feedback.py`, `admin.py` | 意见与建议；管理员的平台页（花费、账号、各项流水） |
| `app/board.py`, `api.py` | 给看板的数据和全部接口 |
| `app/llm.py` | GLM 调用、重试、记账（每次调用记是为哪个账号做的） |
| `app/cli.py` | 手动运行的命令 |
| `seed/` | 公司和招聘系统的对应表、临时简历 |
