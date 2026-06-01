# Mimosa

[English](README.md) | [简体中文](README_zh.md)

Mimosa 是一个围绕 Cortex 执行引擎构建的、可自行托管的 Agent 栈（Agent Stack）。该仓库包含 Python 后端、WebUI、Flutter 应用程序、桌面外壳以及在一个代码库中的即时通讯桥接器（Messaging Bridges）。

## 你可以运行什么

- `server.py` + `webui/`: FastAPI 后端和浏览器 UI
- `app/`: 适用于移动端和桌面端的 Flutter 客户端
- `desktop/`: 加载本地 WebUI 的 Tauri 外壳
- `wechat/`: 即时通讯桥接器

## 快速开始

这是最快获得可用本地设置的方法。

### 1. 安装先决条件

- Python 3.10+
- 用于 Python 依赖管理的 [`uv`](https://docs.astral.sh/uv/)
- `.env.example` 中支持的 LLM 提供商的 API 密钥

### 2. 创建本地环境配置文件

```bash
cp .env.example .env
```

编辑 `.env` 并至少设置：

- `ACTIVE_PROVIDER`
- 匹配的 `{PROVIDER}_API_KEY`
- 如果你使用兼容的端点，可选择设置 `{PROVIDER}_API_BASE`

### 3. 启动后端和 WebUI

```bash
./start.sh
```

该命令将：

- 使用 `uv` 安装 Python 依赖
- 加载 `.env`
- 在 `http://127.0.0.1:8000` 启动 FastAPI 服务器
- 在 `/` 提供 WebUI 服务

在浏览器中打开 [http://127.0.0.1:8000](http://127.0.0.1:8000)。

### 4. 理解身份验证

在首次启动时，除非你提供 `CORTEX_API_KEY`，否则 Mimosa 会创建 `.cortex/auth_token`。

- 对 `127.0.0.1` 或 `localhost` 的本地浏览器访问可以自动获取该令牌（Token）
- 远程客户端必须发送 `Authorization: Bearer <token>`
- 你可以使用以下命令查看当前令牌：

```bash
cat .cortex/auth_token
```


## 设计哲学 (Design Philosophy)

Mimosa 现在的设计目标是作为一个**纯粹、轻量、高内聚**的单体 Agent 框架。
在近期的架构精简中，我们刻意移除了以下复杂的垂直领域功能，以保证核心引擎的极简和健壮：
- ❌ **移除多 Agent 协作 (Swarm/Arena)**：专注于单 Agent 的深度推理与工具调用，避免多模型状态机带来的复杂性。
- ❌ **移除定时调度 (Scheduler/Cron)**：不再内置后台常驻的定时任务系统，建议使用系统级的 crontab 或外部调度器触发。
- ❌ **移除桌面自动化 (Computer Use)**：专注于 Web 和终端操作，剥离了与特定操作系统深度绑定的鼠标/键盘控制。
- ❌ **移除量化特化逻辑 (Quant/WorldQuant)**：移除了特定业务领域的强校验逻辑（如 Submission Contract），回归通用的提示词驱动。

## 运行目标

### 后端 + WebUI

在主要的本地产品体验中使用此项。

```bash
./start.sh
```

常用变体命令：

```bash
./start.sh daemon
./start.sh status
./start.sh stop
./start.sh restart
```

后端服务提供：

- 位于 `/` 的 WebUI
- 位于 `/docs` 的 OpenAPI 文档
- 位于 `/v1/*` 的 REST 和 SSE API

默认情况下，调试路由（debug routes）是禁用的。只有在本地环境中明确需要它们时，才设置 `MIMOSA_ENABLE_DEBUG_ROUTES=1`。

### Flutter 应用程序

Flutter 客户端位于 [app/README.md](app/README.md)。

简短版本：

1. 首先启动后端。
2. 使用 Flutter 启动应用程序。
3. 在应用程序设置中，设置：
   - 后端 URL
   - 来自 `.cortex/auth_token` 的 Bearer 令牌

根据应用程序运行的位置，使用以下后端 URL：

- 同一台机器：`http://127.0.0.1:8000`
- Android 模拟器：`http://10.0.2.2:8000`
- 处于同一局域网（LAN）的实体手机：`http://<你的计算机IP>:8000`

### 桌面外壳

Tauri 外壳从 `http://localhost:8000` 加载本地 Mimosa WebUI，因此在启动桌面应用程序之前，后端必须已经运行。

```bash
./start.sh
cd desktop
npm install
npm run tauri dev
```

更多细节请参见 [desktop/README.md](desktop/README.md)。

### 微信桥接器 (WeChat Bridge)

微信桥接器将消息转发到本地 Mimosa 后端。

```bash
cd wechat
npm install
npm start
```

说明：

- 如果缺少 `wechat/.env`，`./start.sh` 将自动从 `wechat/.env.example` 创建它，或者回退到 `CORTEX_API_BASE=http://127.0.0.1:8000`
- 首次启动时，桥接器会打印用于登录的 iLink 二维码
- `./start.sh` 可以与后端一起管理微信桥接器

## 身份验证

所有非公开的 API 路由都需要 Bearer 令牌。

令牌优先级：

1. `CORTEX_API_KEY`
2. `.cortex/auth_token`
3. 首次启动时自动生成

示例：

```bash
curl -H "Authorization: Bearer YOUR_TOKEN" http://127.0.0.1:8000/v1/models
curl "http://127.0.0.1:8000/v1/models?token=YOUR_TOKEN"
```

公开或特殊路径：

- `GET /health`
- `GET /`
- `GET /webui/*`
- `GET /v1/auth/token`（仅限回环/本地客户端）
- `POST /v1/auth/verify`

## 项目结构

```text
.
├── server.py          # FastAPI 入口
├── start.sh           # 启动包装脚本 → scripts/start.sh
├── cortex/            # Agent 运行时
├── host/              # MimosaState 引导
├── routes/            # API 路由模块
├── scripts/           # 运维脚本（启动、部署、launchd）
├── webui/             # 浏览器 UI
├── app/               # Flutter 客户端
├── desktop/           # Tauri 外壳
├── wechat/            # 微信桥接
├── docs/              # 架构、规则、指南
└── tests/
```

## 测试

运行 Python 测试套件：

```bash
python -m pytest tests/ -v
```

Flutter 应用程序在 `app/test/` 下有其自身的测试。

## 环境变量

常见变量：

| 变量 | 描述 |
|----------|-------------|
| `ACTIVE_PROVIDER` | 从 `.env` 选择的提供商配置 |
| `{PROVIDER}_API_KEY` | 所选提供商的 API 密钥 |
| `{PROVIDER}_API_BASE` | 可选的兼容 API 端点 |
| `{PROVIDER}_MODELS` | 可选的逗号分隔模型列表 |
| `PORT` | 后端端口，默认 `8000` |
| `CORTEX_API_KEY` | 显式用于 API 访问的 Bearer 令牌 |
| `CORTEX_PUBLIC_BASE_URL` | 生成链接中使用的公共服务器 URL |
| `MIMOSA_ENABLE_DEBUG_ROUTES` | 设置为 `1` 时启用调试路由 |

披露指南请参见 [SECURITY.md](SECURITY.md)。
