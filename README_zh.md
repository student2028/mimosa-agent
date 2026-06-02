# Mimosa

[English](README.md) | [简体中文](README_zh.md)

Mimosa 是一个围绕 Cortex 执行引擎构建的、可自行托管的 Agent 技术栈。
该代码库在一个仓库中包含了 Python 后端、WebUI、Flutter 应用程序、桌面外壳以及微信消息桥接器。

## 你可以运行什么

- `server.py` + `webui/`: FastAPI 后端和浏览器 UI
- `app/`: 适用于移动端和桌面的 Flutter 客户端
- `desktop/`: 加载本地 WebUI 的 Tauri 外壳
- `wechat/`: 微信消息桥接器

## 快速开始

这是获得可用本地环境最快的方法。

### 1. 安装前置依赖

- Python 3.10+
- 用于 Python 依赖管理的 [`uv`](https://docs.astral.sh/uv/)
- `.env.example` 中支持的 LLM 提供商 API 密钥

### 2. 创建本地环境文件

```bash
cp .env.example .env
```

编辑 `.env` 并至少设置以下内容：

- `ACTIVE_PROVIDER`
- 匹配的 `{PROVIDER}_API_KEY`
- （可选）如果您使用兼容的端点，则设置 `{PROVIDER}_API_BASE`

### 3. 启动后端和 WebUI

```bash
./start.sh
```

此命令将：

- 使用 `uv` 安装 Python 依赖
- 加载 `.env`
- 在 `http://127.0.0.1:8000` 启动 FastAPI 服务器
- 在 `/` 提供 WebUI 服务

在您的浏览器中打开 [http://127.0.0.1:8000](http://127.0.0.1:8000)。

### 4. 了解身份验证

在首次启动时，除非您提供了 `CORTEX_API_KEY`，否则 Mimosa 会自动创建 `.cortex/auth_token`。

- 对 `127.0.0.1` 或 `localhost` 的本地浏览器访问会自动获取该 token
- 远程客户端必须发送 `Authorization: Bearer <token>`
- 您可以使用以下命令检查当前的 token：

```bash
cat .cortex/auth_token
```

## 设计哲学

Mimosa 被设计为一个**纯粹、轻量、高内聚**的单体 Agent 框架。
在我们最近的架构清理中，为了保持核心引擎的极简和稳健，我们刻意移除了复杂的垂直领域功能：
- ❌ **移除多 Agent 协作 (Swarm/Arena)**：专注于单 Agent 的深度推理与工具调用，避免多模型状态机带来的复杂性。
- ✅ **内置定时调度器 (Cron)**：在 `server.py` 中内置后台 `scheduler_loop`，并提供 `schedule_cron` / `manage_schedule` 工具及给 WebUI 使用的 `/v1/schedules` REST 接口。
- ❌ **移除桌面自动化 (Computer Use)**：专注于 Web 和终端交互，移除了特定于操作系统的鼠标/键盘控制绑定。
- ❌ **移除量化特化工作流 (WorldQuant)**：剥离了特定领域的严格验证逻辑（例如 Submission Contracts），回归通用的提示词驱动架构。

## 架构

- [项目架构](docs/architecture.md) 解释了顶层运行时层和职责边界。
- [Cortex 包指南](cortex/README.md) 解释了核心 Agent 运行时、扩展点和高风险文件。

## 运行目标

### 后端 + WebUI

使用此项以获得主要的本地产品体验。

```bash
./start.sh
```

有用的变体：

```bash
./start.sh daemon
./start.sh status
./start.sh stop
./start.sh restart
```

后端提供以下服务：

- `/` 下的 WebUI
- `/docs` 下的 OpenAPI 文档
- `/v1/*` 下的 REST 和 SSE API

默认情况下，调试路由是禁用的。只有当您在本地环境中明确需要它们时，才设置 `MIMOSA_ENABLE_DEBUG_ROUTES=1`。

### Flutter 应用程序

Flutter 客户端位于 [app/README.md](app/README.md) 中。

简要步骤：

1. 首先启动后端。
2. 使用 Flutter 启动该应用程序。
3. 在应用程序设置中，设置：
   - 后端 URL
   - 来自 `.cortex/auth_token` 的 Bearer token

根据应用程序运行的位置，使用相应的后端 URL：

- 同一台机器：`http://127.0.0.1:8000`
- Android 模拟器：`http://10.0.2.2:8000`
- 同一局域网内的物理手机：`http://<您的电脑IP>:8000`

### 桌面外壳

Tauri 外壳从 `http://localhost:8000` 加载本地 Mimosa WebUI，因此在启动桌面应用程序之前，后端必须已经处于运行状态。

```bash
./start.sh
cd desktop
npm install
npm run tauri dev
```

更多详情请参阅 [desktop/README.md](desktop/README.md)。

### 微信桥接器

微信桥接器将消息转发到本地 Mimosa 后端。
```bash
cd wechat
npm install
npm start
```

说明：

- 如果缺少 `wechat/.env`，`./start.sh` 会自动从 `wechat/.env.example` 创建它，或者回退到 `CORTEX_API_BASE=http://127.0.0.1:8000`。
- 首次启动时，桥接器会打印一个 iLink 二维码用于登录。
- `./start.sh` 可以将微信桥接器与后端一起管理。

## 身份验证

所有非公开的 API 路由都需要 Bearer token。

Token 优先级：

1. `CORTEX_API_KEY`
2. `.cortex/auth_token`
3. 首次启动时自动生成

示例：

```bash
curl -H "Authorization: Bearer YOUR_TOKEN" http://127.0.0.1:8000/v1/models
curl "http://127.0.0.1:8000/v1/models?token=YOUR_TOKEN"
```

公开或特殊情况的路径：

- `GET /health`
- `GET /`
- `GET /webui/*`
- `GET /v1/auth/token` 仅限本地回环客户端
- `POST /v1/auth/verify`

## 项目结构

```text
.
├── server.py          # FastAPI 入口点
├── start.sh           # 启动器包装 → scripts/start.sh
├── cortex/            # Agent 运行时
├── host/              # MimosaState 引导
├── routes/            # API 路由模块
├── scripts/           # 运维脚本 (start, deploy, launchd)
├── webui/             # 浏览器 UI
├── app/               # Flutter 客户端
├── desktop/           # Tauri 外壳
├── wechat/            # 微信桥接器
├── docs/              # 架构、规则、指南
└── tests/
```

## 测试

运行 Python 测试套件：

```bash
python -m pytest tests/ -v
```

Flutter 应用程序在 `app/test/` 目录下有它自己的测试。

## 环境变量

常见变量：

| 变量 | 描述 |
|----------|-------------|
| `ACTIVE_PROVIDER` | 在 `.env` 中选择的提供商配置 |
| `{PROVIDER}_API_KEY` | 所选提供商的 API 密钥 |
| `{PROVIDER}_API_BASE` | 可选的兼容 API 端点 |
| `{PROVIDER}_MODELS` | 可选的逗号分隔模型列表 |
| `PORT` | 后端端口，默认为 `8000` |
| `CORTEX_API_KEY` | 用于 API 访问的显式 Bearer token |
| `CORTEX_PUBLIC_BASE_URL` | 生成链接中使用的公开服务器 URL |
| `MIMOSA_ENABLE_DEBUG_ROUTES` | 设置为 `1` 时启用调试路由 |

有关披露指引，请参阅 [SECURITY.md](SECURITY.md)。
