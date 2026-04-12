#!/bin/bash
# ═══════════════════════════════════════════════
#  Cortex Agent CLI (Mimosa) 启动脚本
#  依赖管理: uv (https://docs.astral.sh/uv/)
# ═══════════════════════════════════════════════

set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

# ── 颜色定义 ──
GREEN='\033[0;32m'
CYAN='\033[0;36m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

# ── 检查 uv ──
if ! command -v uv &> /dev/null; then
    echo -e "${RED}✗ uv 未安装，请先安装: curl -LsSf https://astral.sh/uv/install.sh | sh${NC}"
    exit 1
fi

# ── 加载环境变量 ──
if [ -f .env ]; then
    set -a
    source .env
    set +a
else
    echo -e "${YELLOW}⚠ .env 文件未找到，将使用默认配置。建议参考 .env.example 创建。${NC}"
fi

# ── 启动 CLI ──
echo -e "${CYAN}🚀 正在启动 Mimosa 纯命令行版本...${NC}"

# 直接运行 main.py
exec uv run python main.py "$@"
