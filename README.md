# 您的专属求职助手

可自行部署的求职看板：从公司官网、X 及多个招聘网站采集岗位，依据每位用户的求职方向、地区、薪资要求与简历，由大模型进行匹配评分，每日推荐匹配度最高的岗位，并为每个岗位查阅公司动态、员工评价、可比薪资与面试信息，逐条注明出处。新用户通过一轮问询设定求职偏好，此后可随时通过 Ask Me 对话调整；隐藏过的公司及原因会一并记住，用于后续的推荐与评分。支持多账号，可使用邮箱、GitHub 或账号密码登录。

| 位置 | 内容 |
|---|---|
| `backend/` | Python 3.12、FastAPI、SQLite：采集、评分、接口与登录。说明见 `backend/README.md` |
| `prototype_web_demo/` | 前端，原生 JavaScript |
| `browser/` | 服务器端浏览器，供用户以个人账号登录 BOSS直聘、脉脉、LinkedIn |
| `deploy/`、`docker-compose.yml` | 部署：Docker Compose 和 Caddy；`deploy/hk-relay/` 为中国大陆访问所用的香港中转 |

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
