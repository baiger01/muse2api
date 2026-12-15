# muse2api（协议版）

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.10%2B-blue?logo=python" alt="Python Version" />
  <img src="https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi" alt="FastAPI" />
  <img src="https://img.shields.io/badge/Protocol-Noise%20WebSocket-3ddc97" alt="Pure Protocol" />
  <img src="https://img.shields.io/badge/API-OpenAI%20Compatible-green" alt="OpenAI API Compatible" />
  <img src="https://img.shields.io/badge/License-MIT-orange" alt="License" />
</p>

把 **[muse.ai](https://muse.ai/)** 的对话、生图、生视频与账号体系封装为 **OpenAI 兼容 RESTful API** 的纯协议实现。

与浏览器自动化方案不同，本分支**不需要 Chromium、不需要 CDP、不需要浏览器扩展或油猴脚本**：

- **对话 / 生图 / 生视频**：直接连接 muse.ai 的 Noise 网关（`wss://hatch.metaaivm.com/v1/noise`），完成 `Noise_XX_25519_AESGCM_SHA256` 握手后，在 HTTP-over-Noise 隧道中收发 `/chat/stream`、`/chat/subscribe`、`/fs/raw` 等接口，正文自动 zstd 解压，NDJSON 事件流实时解析。
- **登录**：纯 HTTP 走 muse.ai native auth 流程（`restart → send-otp → confirm-password → two-factor`），支持邮箱验证码登录与成品号卡密批量登录（`邮箱----密码----2FA密钥`，密码 `#PWD_BROWSER:5` 加密 + TOTP），无需读取邮箱。
- **额度 / 邀请码**：直接调用 Next.js server action 读取订阅与词元余额，调用 `/api/hatch/invite-code/redeem` 兑换邀请码。
- **指纹隔离**：每个请求流程随机抽取自洽的浏览器身份（UA + `sec-ch-ua*` + `Accept-Language`），账号之间不共享同一套指纹。

没有无头浏览器、没有 700MB 标签页、没有扩展：**一个账号 = 一条加密 WebSocket**。

> 本项目 fork 自 **[czg86389-hub/muse2api](https://github.com/czg86389-hub/muse2api)**（MIT），保留其 OpenAI 兼容接口与管理台框架，并将引擎重写为纯协议实现；新增卡密批量登录、邮箱验证码登录、额度/邀请码、指纹随机化、批量视频 API、自动测试与全新管理台。

---

## ✨ 核心特性

- 💬 **OpenAI / Anthropic 兼容对话**
  - `POST /v1/chat/completions`：同步与 SSE 流式输出，支持多轮上下文、`system` 提示词与 `image_url` 多模态看图。
  - `POST /v1/responses`：兼容新版 Codex 等客户端（文本/多模态输入）。
  - `POST /v1/messages`：Anthropic Messages 风格（`x-api-key` 鉴权，文本对话；不支持工具调用）。
  - 模型别名自动映射：`gpt-4o`、`gpt-5`、`claude-sonnet-4`、`deepseek-chat` 等自动路由到 Muse 对应能力。

- 🎨 **生图与图像编辑**
  - `POST /v1/images/generations`（文生图）、`POST /v1/images/edits`（参考图改图）。
  - 支持 `1:1 / 16:9 / 9:16 / 4:3 / 3:4` 等画幅，支持单图 / 多图参考素材（`image_url`、`images`、data URL）。
  - 返回 `url` 或 `b64_json`；支持异步 `POST /v1/images/tasks` + `GET /v1/images/tasks/{id}`。
  - 生成结果持久化在 `data/media/`，通过 `/v1/media/{filename}` 访问。

- 🎬 **文生视频 / 图生视频 / 批量视频**
  - `POST /v1/videos` 创建异步任务，`GET /v1/videos/{task_id}` 轮询，`GET /v1/videos/{task_id}/content` 直接取片。
  - 支持参考图（首帧 / 风格参考）、9:16 / 16:9 画幅与时长提示。
  - **`POST /v1/videos/batch`**：一次提交多条提示词 × 每条 N 个视频；每个（提示词 × 序号）是独立任务，统一进入并发队列、由账号池自动轮转分配账号。
  - `GET /v1/videos/batch/{batch_id}` 查看整批进度与逐条结果；`GET /v1/videos/batches` 查看最近批次。

- 👤 **账号体系（纯 HTTP，无浏览器）**
  - **卡密批量登录**：`POST /admin/accounts/card/import`，每行 `邮箱----密码----2FA密钥`；自动走密码加密 + TOTP 二次验证，并处理 TOTP 30 秒窗口重放（自动换窗重试整个流程）。
  - **邮箱验证码登录**：`POST /admin/accounts/otp/send` → `POST /admin/accounts/otp/verify`。
  - **Cookie 导入**：`POST /admin/accounts`，支持单条与批量 `标签 | cookie串`。
  - 导入成功后管理台会自动触发一次「测试」：通过 `/api/session` 校验会话有效性并刷新额度。
  - **额度读取**：`POST /admin/accounts/{aid}/quota`（周限额使用率 + 额外词元余额）。
  - **邀请码兑换**：`POST /admin/accounts/{aid}/invite/redeem`。
  - **账号独立代理**：每个账号可配置 HTTP / SOCKS5 代理与认证，请求失败不会静默回退直连。
  - **多账号池**：并发信号量（`MUSE2API_CONCURRENCY`）、独立排队超时、LRU 公平轮转、任务级故障转移/重试、后台保活。

- 🖥️ **全新管理台（`/admin`）**
  - Ink & Mint 深色配色，统一卡片 / 表格 / 表单 / 徽章风格。
  - 账号池：三 Tab 导入（卡密批量登录 / Cookie 导入 / 邮箱验证码）、额度 / 有效期徽章、一键测试 / 保活 / 邀请码 / 代理设置。
  - 任务记录、媒体库（视频缩略图）、接口测试（生图 / 生视频 / 批量视频窗口）。
  - 接入文档与系统设置（API Key、BASE URL、排队超时）。

---

## 🚀 快速开始

### 依赖

- Python **3.10+**
- `ffmpeg`（可选，视频缩略图需要）
- 不需要 Chromium / Chrome / Edge

### 本地运行

```bash
git clone https://github.com/baiger01/muse2api.git
cd muse2api

python -m venv .venv
# Windows: .venv\Scripts\activate
source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env
# 编辑 .env，至少设置 MUSE2API_KEY（以 m2a_ 开头的随机串）

python -m uvicorn app:app --host 0.0.0.0 --port 18610
```

启动后打开管理台：`http://127.0.0.1:18610/admin`，在右上角填入 API Key 保存即可使用。

API Base URL：`http://127.0.0.1:18610/v1`。

### Docker Compose

```bash
cp .env.example .env
# 编辑 .env 里的 MUSE2API_KEY
docker compose up -d --build
```

数据目录 `./data` 挂载到容器 `/app/data`，保存账号、任务、批量记录与生成媒体。

---

## 👤 账号导入

进入管理台 **账号池 → 添加账号**：

1. **卡密批量登录（推荐）**
   - 粘贴每行一个卡密：`邮箱----密码----2FA密钥`（16 位 base32 TOTP 密钥）。
   - 纯 HTTP 登录，不读邮箱、不打开浏览器；批量逐行执行并显示进度。
   - 每成功一个账号，自动执行一次会话校验 + 额度刷新。
2. **邮箱验证码登录**
   - 输入邮箱 → 发送验证码 → 填入邮件中的 6 位验证码 → 登录并添加（自动测试）。
3. **Cookie 导入**
   - 在已登录 muse.ai 的浏览器中从开发者工具「网络 → 请求标头」复制 `cookie:` 整串（至少包含 `hatch_sess`），粘贴导入。
   - 支持批量格式：`标签 | cookie 串`（每行一个）。

### 常用管理接口

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/admin/accounts` | 账号列表 + 统计 |
| `POST` | `/admin/accounts` | 导入账号（单条 / `batch` 多行文本） |
| `POST` | `/admin/accounts/card/import` | 卡密批量登录（邮箱----密码----2FA密钥） |
| `POST` | `/admin/accounts/otp/send` | 邮箱验证码登录：发送验证码 |
| `POST` | `/admin/accounts/otp/verify` | 邮箱验证码登录：验证并加入账号池 |
| `POST` | `/admin/accounts/{aid}/test` | 校验会话有效性并刷新额度 |
| `POST` | `/admin/accounts/{aid}/quota` | 读取该账号实时额度 |
| `POST` | `/admin/accounts/{aid}/invite/redeem` | 兑现邀请码 |
| `POST` | `/admin/accounts/{aid}/keepalive` | 单账号保活 |
| `POST` | `/admin/accounts/keepalive` | 全账号保活 |
| `PATCH` | `/admin/accounts/{aid}` | 改名 / 启用禁用 |
| `DELETE` | `/admin/accounts/{aid}` | 删除账号 |
| `POST` | `/admin/accounts/{aid}/proxy/test` | 测试账号代理 |
| `GET` | `/admin/tasks` | 任务记录 |
| `GET` | `/admin/media` | 媒体文件列表 |
| `POST` | `/admin/generation-queue` | 设置独立排队时限 |

所有 `/admin/*` 接口都需要 `Authorization: Bearer <MUSE2API_KEY>`。

---

## 📖 API 示例

### 模型

| 模型 ID | 能力 | 调用方式 |
|---|---|---|
| `muse-spark` | 文本 / 代码对话（流式） | `POST /v1/chat/completions` / `/v1/responses` / `/v1/messages` |
| `muse-image` | 文生图 / 图生图 | `POST /v1/images/generations` / `/v1/images/edits` |
| `muse-video` | 文生视频 / 图生视频 | `POST /v1/videos` → 轮询；批量 `POST /v1/videos/batch` |

### 对话

```bash
curl -X POST "http://127.0.0.1:18610/v1/chat/completions" \
  -H "Authorization: Bearer $MUSE2API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "muse-spark",
    "messages": [{"role": "user", "content": "用一句话介绍 TCP"}],
    "stream": false
  }'
```

流式请求加上 `"stream": true`，返回标准 SSE（`data: {...}` / `data: [DONE]`）。

### 生图

```bash
curl -X POST "http://127.0.0.1:18610/v1/images/generations" \
  -H "Authorization: Bearer $MUSE2API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "prompt": "一只戴宇航头盔的柴犬，赛博朋克风格",
    "size": "9:16",
    "response_format": "url"
  }'
```

返回：

```json
{
  "created": 1790148495,
  "data": [{
    "revised_prompt": "一只戴宇航头盔的柴犬，赛博朋克风格",
    "url": "http://127.0.0.1:18610/v1/media/xxxx.webp",
    "kind": "image",
    "bytes": 23860
  }]
}
```

### 视频（异步）

```bash
# ① 创建任务
curl -X POST "http://127.0.0.1:18610/v1/videos" \
  -H "Authorization: Bearer $MUSE2API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"prompt":"一只小猫在草地上走动","duration":5,"size":"9:16"}'
# → {"id":"task_xxx","status":"queued","progress":10,...}

# ② 轮询
curl "http://127.0.0.1:18610/v1/videos/task_xxx" \
  -H "Authorization: Bearer $MUSE2API_KEY"
# → {"status":"completed","url":"/v1/media/xxx.mp4","result":{...}}

# ③ 直接取片（OpenAI Videos 兼容）
curl -L "http://127.0.0.1:18610/v1/videos/task_xxx/content" \
  -H "Authorization: Bearer $MUSE2API_KEY" -o out.mp4
```

### 批量视频（多条提示词 × 每条 N 个视频）

```bash
curl -X POST "http://127.0.0.1:18610/v1/videos/batch" \
  -H "Authorization: Bearer $MUSE2API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "prompts": ["一只小猫在草地上走动", "一只柴犬在月球上奔跑"],
    "count": 2,
    "duration": 5,
    "size": "9:16"
  }'
```

- `prompts` 也可以是每行一个提示词的多行文本；`count` 是每个提示词生成数量（默认 1，上限可用 `MUSE2API_BATCH_MAX_COUNT` 调整，默认 20）。
- 也支持 `items: [{"prompt": "...", "count": 2, "images": [...]}]` 逐条覆盖参数，或 `n` / `videos_per_prompt` 别名。
- 返回 `batch_id` 与 `tasks[]`；轮询 `GET /v1/videos/batch/{batch_id}` 获取整批状态（`queued / processing / completed / partial / failed`）、各状态计数、`urls` 及每个任务的 `status / progress / url / error`。
- 所有任务共用现有并发队列与账号池轮转（不额外并发）。

### Python（OpenAI SDK）

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:18610/v1", api_key="m2a_...")

r = client.chat.completions.create(
    model="muse-spark",
    messages=[{"role": "user", "content": "写一个 Python 快速排序"}],
)
print(r.choices[0].message.content)

img = client.images.generate(model="muse-image", prompt="一只戴宇航头盔的柴犬")
print(img.data[0].url)
```

---

## ⚙️ 环境变量

复制 `.env.example` 为 `.env` 后按需修改：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `MUSE2API_KEY` | 首次启动自动生成 | 管理与 API 鉴权密钥（建议 `m2a_` 开头） |
| `MUSE2API_HOST` / `MUSE2API_PORT` | `0.0.0.0` / `18610` | 监听地址与端口 |
| `MUSE2API_PUBLIC_BASE` | 空 | 对外公开地址（拼接媒体 URL） |
| `MUSE2API_CONCURRENCY` | `2` | 全局最大并发生成任务数 |
| `MUSE2API_IMAGE_TIMEOUT` | `240` | 图片生成时限（秒，不含排队） |
| `MUSE2API_VIDEO_TIMEOUT` | `600` | 视频生成时限（秒，不含排队） |
| `MUSE2API_CHAT_TIMEOUT` | `300` | 对话流时限（秒） |
| `MUSE2API_BATCH_MAX_COUNT` | `20` | 批量视频每个提示词的最大数量 |
| `MUSE2API_BATCH_MAX_TASKS` | `200` | 单次批量视频请求的最大任务数 |
| `MUSE2API_VIDEO_HEDGE` | `1` | 上游过载时是否启用双账号并行竞速（视频） |
| `MUSE2API_QUOTA_ACTION_ID` | 内置 | 额度查询的 Next.js server action hash（muse.ai 发版变化时覆盖） |
| `MUSE2API_REF_IMAGE_LOCAL_FILES` | `0` | 是否允许 API 引用服务器本地图片路径（单用户部署才开） |
| `MUSE2API_REF_IMAGE_PRIVATE_FETCH` | `0` | 是否允许下载内网 URL 作为参考图 |
| `MUSE2API_ESTIMATE_USAGE` | `0` | 对话 `usage` 是否按字符估算 |
| `MUSE2API_MEDIA_RETENTION_DAYS` | `0` | 生成媒体保留天数（0=永久） |
| `MUSE2API_DOWNLOAD_TEMP_TTL` | `7200` | 临时下载目录保留秒数 |
| `MUSE2API_REPOSITORY` / `MUSE2API_REPO_REF` | `baiger01/muse2api` / `main` | 管理台在线更新指向的仓库与分支 |
| `MUSE2API_MANAGED_DEPLOYMENT` | `0` | 镜像托管部署时禁用页面内在线升级 |

> 旧的 Chromium / CDP 相关变量（`MUSE2API_CHROMIUM`、`MUSE2API_CDP_PORT` 等）在协议版中不再使用，保留仅为兼容配置文件。

---

## 🗂 项目结构

| 文件 | 说明 |
|---|---|
| `app.py` | FastAPI 服务：OpenAI 兼容接口、管理接口、账号/任务/媒体/更新逻辑 |
| `proto_client.py` | Noise_XX 握手、AES-GCM 传输帧、HTTP-over-Noise 隧道、zstd 流式解压 |
| `engine_proto.py` | 协议引擎 `ProtoEngine`：会话打开、对话流、生图/生视频、额度、会话校验 |
| `fingerprint.py` | 每次流程随机化的 UA / `sec-ch-ua*` / `Accept-Language` 浏览器身份 |
| `store.py` | 账号池、任务、批量记录的 JSON 持久化（忽略在 `.gitignore`） |
| `config.py` | 配置与环境变量加载 |
| `thumbnails.py` | 视频缩略图（FFmpeg） |
| `admin.html` | 管理台（由 `tools/build_admin.py` 从 `web/` 构建） |
| `web/` | 管理台源码：`index.html` + `styles/` + `js/` + `partials/` |
| `tests/` | 单元/集成测试 |
| `tools/` | 辅助工具：`build_admin.py`、Cookie 脚本、构建与验证脚本 |

---

## 📝 说明与限制

- **Muse 视频**：单条片段约 10 秒且时长不可精确控制；一条消息最多生成 6 条。批量视频接口把每个（提示词 × 序号）拆成独立会话任务，因此不受单条消息 6 条限制。
- **TOTP 重放保护**：同一 30 秒窗口内提交相同 TOTP 会被拒；卡密登录遇到时自动等待下一窗口并重试整个登录流程（不会重复提交混淆报错）。
- **额度查询**：依赖 muse.ai 前端构建中的 Next.js server action ID；上游发版后若失效，可通过 `MUSE2API_QUOTA_ACTION_ID` 覆盖。
- **模型名**：`model` 字段仅用于兼容下游客户端，实际能力由接口路径 + Muse 自动路由决定。
- **不支持工具调用**：`/v1/messages`、`/v1/responses` 为文本/多模态兼容层，不执行 tool calls；`/v1/responses` 的 `usage` 默认恒为 0。
- **上游变更风险**：协议细节（握手、接口字段、额度 action、邀请码接口）依赖 muse.ai 当前实现，上游改版可能导致需要更新；请留意仓库更新。
- **合规**：本项目为个人学习与研究用途的非官方实现，与 Meta / muse.ai 无关；使用产生的账号、额度与合规风险由使用者自行承担，请遵守目标服务条款。

---

## 📄 许可证

[MIT](LICENSE)

本协议版 fork 基于 [czg86389-hub/muse2api](https://github.com/czg86389-hub/muse2api)（MIT License）改写引擎与界面，感谢原项目及其贡献者。
