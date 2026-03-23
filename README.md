# GitHub / X（Twitter）→ 微信公众号自动化发布（Python版）

一个用于**定时检索信息、自动生成文章并发布到微信公众号草稿箱**的 Python 工程。  
支持多来源采集：

- `GitHub` 热门仓库
- `X 官方 API`（稳定、合规）
- `X 非官方爬虫备选`（复用你本机 Chrome 已登录会话）

并支持：

- 去重与运行状态持久化
- 定时任务（Cron）
- 自动 Git 提交（可选推送）
- 全流程自动化（采集 → 筛选 → 成文 → 发布）

---

## 1. 功能概览

- ✅ Python 架构重构（替代原 Node.js 单文件流程）
- ✅ 多内容源可切换：`github | x_official | x_unofficial | mix`
- ✅ 官方 API + 非官方爬虫双通道（官方失败可回退）
- ✅ 从你关注/推荐信息流抓取（非官方模式）
- ✅ 自动生成公众号 HTML 草稿
- ✅ 定时调度（APScheduler + Cron）
- ✅ 去重防重复发布（本地状态文件）
- ✅ Git 自动版本管理（自动 commit，可选 push）

---

## 2. 目录结构

```github-trending-wechat/README.md#L1-40
github-trending-wechat/
├── main.py
├── requirements.txt
├── .env.example
├── .gitignore
├── app/
│   ├── __init__.py
│   ├── config.py
│   ├── logger.py
│   ├── models.py
│   ├── bootstrap.py
│   ├── pipeline.py
│   ├── scheduler.py
│   ├── sources/
│   │   ├── __init__.py
│   │   ├── base.py
│   │   ├── github_source.py
│   │   ├── x_official_source.py
│   │   └── x_unofficial_impl.py
│   └── services/
│       ├── article_builder.py
│       ├── wechat_publisher.py
│       ├── state_store.py
│       └── git_service.py
└── data/
```

---

## 3. 环境要求

- Python 3.10+
- macOS / Linux（推荐）
- 公众号开发者配置（`WECHAT_APP_ID` / `WECHAT_APP_SECRET`）
- 若使用 X 官方 API：需要 `X_BEARER_TOKEN`
- 若使用 X 非官方备选：本机 Chrome 已登录 X 账号

---

## 4. 安装与初始化

## 4.1 安装依赖

```github-trending-wechat/README.md#L1-10
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## 4.2 Playwright 浏览器依赖（非官方爬虫必需）

```github-trending-wechat/README.md#L1-10
python -m playwright install chromium
```

## 4.3 配置环境变量

复制模板并填写：

```github-trending-wechat/README.md#L1-10
cp .env.example .env
```

---

## 5. 核心配置说明（.env）

以下是最关键配置（完整项见 `.env.example`）：

## 5.1 内容来源模式

- `CONTENT_SOURCE=github`
- `CONTENT_SOURCE=x_official`
- `CONTENT_SOURCE=x_unofficial`
- `CONTENT_SOURCE=mix`

## 5.2 微信公众号发布

- `WECHAT_APP_ID=`
- `WECHAT_APP_SECRET=`
- `AUTO_PUBLISH=true|false`

> `AUTO_PUBLISH=false` 时，只生成本地草稿与缓存，不调用微信发布。

## 5.3 X 官方 API 模式

- `X_BEARER_TOKEN=`
- `X_USERS=OpenAI,GoogleDeepMind,vercel`
- `X_INCLUDE_REPLIES=false`
- `X_INCLUDE_RETWEETS=false`
- `X_MAX_TWEETS_PER_USER=20`

## 5.4 X 非官方备选（Chrome 会话复用）

你提到自己一直在 Google Chrome 登录 X，这正好可用。请配置：

- `ENABLE_X_UNOFFICIAL_FALLBACK=true`
- `X_UNOFFICIAL_SOURCE_MODE=following|recommended|mixed`
- `CHROME_USER_DATA_DIR=/Users/<你的用户名>/Library/Application Support/Google/Chrome`
- `CHROME_PROFILE_DIR=Default`（或 `Profile 1`）
- `CRAWLER_HEADLESS=true`
- `X_UNOFFICIAL_MAX_POSTS=40`

> `following`：优先抓你关注博主流  
> `recommended`：优先抓系统推荐流  
> `mixed`：两者合并

---

## 6. 运行方式

## 6.1 单次运行

```github-trending-wechat/README.md#L1-10
python main.py
```

当 `ENABLE_SCHEDULER=false` 时，执行一次后退出。

## 6.2 定时运行（自动化）

```github-trending-wechat/README.md#L1-10
ENABLE_SCHEDULER=true
SCHEDULE_CRON=0 8 * * *
TIMEZONE=Asia/Shanghai
```

启动后常驻调度，按 Cron 执行采集与发布。

---

## 7. 自动化流程说明

每次任务执行流程：

1. 根据 `CONTENT_SOURCE` 采集内容
2. 官方 API 失败时（若开启）回退到非官方爬虫
3. 统一标准化为 `ContentItem`
4. 去重过滤（避免重复发文）
5. 生成公众号 HTML 草稿
6. 自动发布到草稿箱（如 `AUTO_PUBLISH=true`）
7. 更新本地状态缓存
8. 自动 Git 提交（可选 push）

---

## 8. 去重与状态文件

默认在 `data/` 下维护：

- `posted_ids.json`：已发布 ID 集合（防重复）
- `raw_cache.json`：原始采集缓存
- `run_history.json`：运行历史记录
- `selected_<run_id>.json`：本次选中内容快照
- `draft_<run_id>.json`：本次文章草稿快照

---

## 9. Git 版本管理（自动提交）

配置项：

- `ENABLE_GIT_AUTOCOMMIT=true`
- `GIT_BRANCH=main`
- `ENABLE_GIT_PUSH=false`（默认不推远端）
- `GIT_REMOTE=origin`

效果：

- 每次成功运行后自动 `git add/commit`
- 若开启 `ENABLE_GIT_PUSH=true`，会自动 push

---

## 10. 推荐实战配置（你的场景）

你希望抓取你关注和系统推荐博主，并自动发公众号，建议：

```github-trending-wechat/.env.example#L1-30
CONTENT_SOURCE=x_official
ENABLE_X_UNOFFICIAL_FALLBACK=true
X_UNOFFICIAL_SOURCE_MODE=mixed

ENABLE_SCHEDULER=true
SCHEDULE_CRON=0 */2 * * *
AUTO_PUBLISH=true

CHROME_USER_DATA_DIR=/Users/<you>/Library/Application Support/Google/Chrome
CHROME_PROFILE_DIR=Default
```

解释：

- 先走官方 API（稳定）
- 官方异常时自动走爬虫备选
- 每 2 小时自动检索并生成/发布

---

## 11. 安全与合规建议

- 不要在代码里硬编码密钥
- `.env` 不要提交到 Git
- 非官方爬虫仅作备选，注意平台条款和账号风控
- 发布前建议保留人工抽检（尤其是观点性内容）
- 若开启 AI 改写，务必增加事实核验步骤

---

## 12. 常见问题

## Q1：官方 API 报权限/配额错误怎么办？
- 检查 `X_BEARER_TOKEN` 是否有效
- 检查账号套餐是否支持对应接口
- 可临时依赖非官方备选通道

## Q2：非官方爬虫提示未登录？
- 检查 `CHROME_USER_DATA_DIR` 与 `CHROME_PROFILE_DIR` 是否正确
- 确保对应 Chrome 配置文件下 X 仍是登录态
- 首次建议 `CRAWLER_HEADLESS=false` 观察页面状态

## Q3：为什么没有发布到公众号？
- 检查 `AUTO_PUBLISH=true`
- 检查微信配置与账号权限
- 查看日志中的微信接口返回 `errcode/errmsg`

---

## 13. 快速开始（最短路径）

```github-trending-wechat/README.md#L1-20
# 1) 安装
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium

# 2) 配置
cp .env.example .env
# 编辑 .env，至少填：
# WECHAT_APP_ID / WECHAT_APP_SECRET / X_BEARER_TOKEN
# CHROME_USER_DATA_DIR（若开启非官方备选）

# 3) 运行
python main.py
```

---

如果你要下一步继续推进，建议先做两件事：

1. 把 `.env` 按你的账号实参填完整（尤其是 Chrome 配置目录）  
2. 先 `AUTO_PUBLISH=false` 做 1~2 天观察，确认质量后再打开自动发布。