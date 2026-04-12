#!/bin/bash
# ═══════════════════════════════════════════════
#  Mimosa Server 一键部署脚本
#  将完整的 Mimosa Server 部署到公网服务器
#
#  用法:
#    ./deploy.sh              完整部署 (同步 + 初始化 + 启动)
#    ./deploy.sh sync         仅同步代码
#    ./deploy.sh restart      远程重启服务
#    ./deploy.sh status       查看远程服务状态
#    ./deploy.sh logs         查看远程日志
# ═══════════════════════════════════════════════

set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

# ================= 配置 =================
REMOTE_USER="wqb"
REMOTE_HOST="43.142.141.43"
REMOTE_DIR="~/mimosa-server"
REMOTE_PORT=8000
# =========================================

# 颜色定义
GREEN='\033[0;32m'
CYAN='\033[0;36m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
BOLD='\033[1m'
NC='\033[0m'

# ── 同步代码 ──
sync_code() {
    echo -e "${CYAN}📦 同步 Mimosa Server 到 ${REMOTE_USER}@${REMOTE_HOST}:${REMOTE_DIR}${NC}"

    # 确保远程目录存在
    ssh "$REMOTE_USER@$REMOTE_HOST" "mkdir -p $REMOTE_DIR"

    # rsync 完整的 Server 代码（使用 -R 保持目录结构）
    rsync -avzR --progress \
        --exclude "__pycache__/" \
        --exclude "*.pyc" \
        --exclude "*.pyo" \
        --exclude ".DS_Store" \
        --exclude ".venv/" \
        --exclude ".git/" \
        --exclude ".github/" \
        --exclude ".pytest_cache/" \
        --exclude "app/" \
        --exclude "desktop/" \
        --exclude "eval/" \
        --exclude "tmp/" \
        --exclude "logs/*.log" \
        --exclude ".cortex/checkpoints/" \
        --exclude ".cortex/cortex.db" \
        --exclude ".cortex/memories/" \
        --exclude ".cortex/core_memory.json" \
        --exclude "node_modules/" \
        --exclude "feishu/" \
        --exclude "scripts/" \
        --exclude "docs/" \
        --exclude "tests/" \
        ./server.py \
        ./routes \
        ./cortex \
        ./.env \
        ./pyproject.toml \
        ./uv.lock \
        ./start.sh \
        ./setup_ubuntu.sh \
        ./requirements.txt \
        "$REMOTE_USER@$REMOTE_HOST:$REMOTE_DIR/"

    # 同步 webui（如果存在）
    if [ -d "webui" ]; then
        rsync -avzR --progress \
            --exclude "node_modules/" \
            ./webui \
            "$REMOTE_USER@$REMOTE_HOST:$REMOTE_DIR/"
    fi

    # 远端移除 playwright 依赖（服务器不需要浏览器自动化）
    ssh "$REMOTE_USER@$REMOTE_HOST" "cd $REMOTE_DIR && sed -i '/playwright/d' pyproject.toml 2>/dev/null || true"

    echo -e "${GREEN}✅ 代码同步完成${NC}"
}

# ── 远程初始化环境 ──
remote_setup() {
    echo -e "${CYAN}🔧 远程初始化环境...${NC}"
    ssh "$REMOTE_USER@$REMOTE_HOST" "cd $REMOTE_DIR && chmod +x setup_ubuntu.sh && bash setup_ubuntu.sh"
    echo -e "${GREEN}✅ 环境初始化完成${NC}"
}

# ── 远程启动/重启服务 ──
remote_start() {
    echo -e "${CYAN}🚀 启动远程服务...${NC}"

    # 先关掉旧进程
    ssh "$REMOTE_USER@$REMOTE_HOST" "
        # 杀掉旧的 server.py 进程
        pkill -f 'python.*server.py' 2>/dev/null || true
        sleep 1

        cd $REMOTE_DIR

        # 确保 uv 在 PATH 中
        export PATH=\"\$HOME/.local/bin:\$HOME/.cargo/bin:\$PATH\"

        # 创建 logs 目录
        mkdir -p logs

        # 后台启动
        nohup uv run python server.py > logs/server.log 2>&1 &
        SERVER_PID=\$!
        echo \$SERVER_PID > logs/server.pid
        echo \"Server started with PID \$SERVER_PID\"

        # 等待启动
        sleep 3

        # 健康检查
        if curl -sf http://127.0.0.1:${REMOTE_PORT}/health > /dev/null 2>&1; then
            echo '✅ 服务器启动成功，健康检查通过'
        else
            echo '⚠️  服务器可能还在启动中...'
            sleep 3
            if curl -sf http://127.0.0.1:${REMOTE_PORT}/health > /dev/null 2>&1; then
                echo '✅ 服务器启动成功（延迟启动）'
            else
                echo '❌ 健康检查失败，请检查日志: logs/server.log'
                tail -20 logs/server.log 2>/dev/null
            fi
        fi
    "
}

# ── 查看状态 ──
remote_status() {
    echo -e "${CYAN}📊 远程服务状态:${NC}"
    ssh "$REMOTE_USER@$REMOTE_HOST" "
        if pgrep -f 'python.*server.py' > /dev/null 2>&1; then
            PID=\$(pgrep -f 'python.*server.py' | head -1)
            echo -e '✅ 服务运行中 (PID: '\$PID')'
            if curl -sf http://127.0.0.1:${REMOTE_PORT}/health > /dev/null 2>&1; then
                echo '   健康检查: ✅ 通过'
                curl -s http://127.0.0.1:${REMOTE_PORT}/health 2>/dev/null | python3 -m json.tool 2>/dev/null || true
            else
                echo '   健康检查: ⚠️  无响应'
            fi
        else
            echo '❌ 服务未运行'
        fi
    "
}

# ── 查看日志 ──
remote_logs() {
    echo -e "${CYAN}📋 远程服务日志 (最后50行):${NC}"
    ssh "$REMOTE_USER@$REMOTE_HOST" "tail -50 $REMOTE_DIR/logs/server.log 2>/dev/null || echo '暂无日志'"
}

# ══════════════════════════════════════════════════
# 子命令分发
# ══════════════════════════════════════════════════

case "${1:-}" in
    sync)
        sync_code
        ;;

    restart)
        remote_start
        ;;

    status)
        remote_status
        ;;

    logs)
        remote_logs
        ;;

    setup)
        remote_setup
        ;;

    help|--help|-h)
        echo "Mimosa Server 部署工具"
        echo ""
        echo "用法: $0 [命令]"
        echo ""
        echo "命令:"
        echo "  (无参数)   完整部署 (同步 + 初始化 + 启动)"
        echo "  sync       仅同步代码"
        echo "  restart    远程重启服务"
        echo "  status     查看远程服务状态"
        echo "  logs       查看远程日志"
        echo "  setup      仅执行远程环境初始化"
        echo "  help       显示此帮助"
        ;;

    *)
        # 默认: 完整部署
        sync_code
        echo ""
        remote_setup
        echo ""
        remote_start
        echo ""
        echo -e "${BOLD}╔══════════════════════════════════════════════════╗${NC}"
        echo -e "${BOLD}║${NC}  ${GREEN}🎉 部署完成！${NC}"
        echo -e "${BOLD}║${NC}"
        echo -e "${BOLD}║${NC}  公网地址: ${CYAN}http://${REMOTE_HOST}:${REMOTE_PORT}${NC}"
        echo -e "${BOLD}║${NC}  API 文档: ${CYAN}http://${REMOTE_HOST}:${REMOTE_PORT}/docs${NC}"
        echo -e "${BOLD}║${NC}  健康检查: ${CYAN}http://${REMOTE_HOST}:${REMOTE_PORT}/health${NC}"
        echo -e "${BOLD}║${NC}"
        echo -e "${BOLD}║${NC}  管理命令:"
        echo -e "${BOLD}║${NC}    ${CYAN}./deploy.sh status${NC}   查看状态"
        echo -e "${BOLD}║${NC}    ${CYAN}./deploy.sh restart${NC}  重启服务"
        echo -e "${BOLD}║${NC}    ${CYAN}./deploy.sh logs${NC}     查看日志"
        echo -e "${BOLD}║${NC}    ${CYAN}./deploy.sh sync${NC}     仅同步代码"
        echo -e "${BOLD}╚══════════════════════════════════════════════════╝${NC}"
        ;;
esac
