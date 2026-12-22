# 您的专属求职助手

一个自己部署的求职看板：从公司官网、X 和几个招聘网站读取岗位，按每个人自己的方向、地区、薪资和简历用大模型打分，每天挑出最值得投的。新用户先经过一轮问询定下偏好，之后可以随时用 Ask Me 对话修改看板。支持多账号，可以用邮箱、GitHub 或账号密码登录。

| 位置 | 内容 |
|---|---|
| `backend/` | Python 3.12、FastAPI、SQLite：采集、打分、接口、登录。说明见 `backend/README.md` |
| `prototype_web_demo/` | 前端，原生 JavaScript |
| `browser/` | 服务器上的无头浏览器，用于每个人自己登录的 BOSS直聘、脉脉、LinkedIn |
| `deploy/`、`docker-compose.yml` | 部署：Docker Compose 和 Caddy；`deploy/hk-relay/` 是国内访问用的香港中转 |

## 本地运行

```bash
cd backend
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -r requirements.txt -r requirements-dev.txt
.venv/bin/python -m pytest -q        # 测试不联网、不调用模型
```

## 关于配置

- 密钥不在仓库里：本地放在不进 git 的 `apikey*.md`，服务器上放在 `/root/app.env`。
- GitHub 上的公开版本是一份脱敏副本：服务器地址和域名换成了占位符（`192.0.2.x`、`example.com`）。要自己部署，先换成你自己的。
- 设计文档和部署步骤（`docs/`）没有放进公开版本，说明和代码注释里提到 `docs/` 的地方指的就是它们。
