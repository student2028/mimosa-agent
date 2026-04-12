# Contributing to Mimosa

感谢你对 Cortex 项目的兴趣！以下是参与开发的基本指南。

## 📋 前置条件

- Python 3.10+
- [uv](https://docs.astral.sh/uv/) 包管理器
- SQLite 3.35+ (macOS 自带)

## 🚀 快速开始

```bash
# 1. 克隆仓库
git clone <repo-url> && cd mimosa-agent

# 2. 安装依赖
uv sync --extra dev

# 3. 配置环境变量
cp .env.example .env
# 编辑 .env，填入 API Key

# 4. 启动服务
./start.sh

# 5. 运行测试
uv run pytest tests/ -k "not trio" -v
```

## 📁 项目结构

```
mimosa-agent/
├── server.py              # FastAPI 入口 (~1500 行)
├── cortex/                # 核心模块
│   ├── engine.py          # CascadeExecutor 引擎
│   ├── session.py         # 会话管理器
│   ├── arena.py           # 多 Agent 竞技场
│   ├── db.py              # SQLite 持久层
│   ├── config.py          # 配置管理
│   ├── trajectory.py      # 执行轨迹追踪
│   ├── memory/            # 记忆系统 (Core + Archival)
│   ├── scheduler/         # 定时任务调度
│   └── tools/             # 51 内置工具
├── routes/                # 12 个 API 路由模块
│   ├── auth.py            # 认证
│   ├── memories.py        # 记忆 CRUD
│   ├── skills.py          # 技能管理
│   ├── arenas.py          # 竞技场
│   ├── schedules.py       # 定时任务
│   ├── debug.py           # 调试页面
│   └── ...                # 更多
├── tests/                 # 测试 (1219+ passed)
├── webui/                 # 前端 WebUI
└── start.sh               # 启动脚本
```

## 🧪 测试

```bash
# 全部测试
uv run pytest tests/ -k "not trio" -v

# 单个模块
uv run pytest tests/test_memory.py -v
uv run pytest tests/test_arena.py -v
uv run pytest tests/test_cortex.py -v

# CI 等价命令（排除 trio 异步框架测试）
uv run pytest tests/ -k "not trio" --tb=short -q
```

**要求**: 提交 PR 前确保所有测试通过，且不引入新的失败。

## 💻 代码风格

- 使用 Python 类型注解 (`str | None` 而非 `Optional[str]`)
- 数据类使用 `@dataclass`
- 线程安全：所有共享状态用 `threading.Lock` 或 `threading.RLock` 保护
- 异步：FastAPI 路由用 `async def`，CPU 密集操作用 `run_in_executor`
- 持久化：优先 SQLite (WAL 模式)，JSON 仅用于低频配置
- 新路由：放到 `routes/` 目录，使用 `APIRouter`，在 `server.py` 中注册

## 🔧 添加新路由模块

```python
# routes/my_feature.py
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter(tags=["my_feature"])

@router.get("/v1/my-feature")
async def get_feature(request: Request):
    return {"ok": True}
```

然后在 `server.py` 中注册:
```python
from routes.my_feature import router as _my_feature_router
app.include_router(_my_feature_router)
```

## 🔧 添加新工具

1. 在 `cortex/tools/` 下创建或编辑工具文件
2. 工具函数需要返回字符串结果
3. 在 `cortex/tools/registry.py` 中注册
4. 编写对应测试

## 📝 提交规范

```
feat: 添加新功能
fix: 修复 bug
refactor: 代码重构 (不改变行为)
test: 添加/修改测试
docs: 文档更新
chore: 构建/工具链变更
```

## 🔍 API 文档

启动服务后访问:
- **Swagger UI**: http://localhost:8000/docs
- **ReDoc**: http://localhost:8000/redoc

## ⚠️ 注意事项

1. **不要直接修改** `server.py` 中的路由。新端点应放在 `routes/` 模块中
2. **测试优先**：新功能必须有对应测试
3. **向后兼容**：API 变更需保持向后兼容，或在 PR 中说明 breaking changes
4. **安全意识**：所有用户输入必须经过验证，文件路径必须经过安全检查
