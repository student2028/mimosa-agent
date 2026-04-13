#!/bin/bash
# ═══════════════════════════════════════════════
#  Cortex Agent Server 启动脚本
#  依赖管理: uv (https://docs.astral.sh/uv/)
#
#  用法:
#    ./start.sh              前台启动 (原有行为)
#    ./start.sh daemon       后台守护模式 (cortexd watchdog)
#    ./start.sh launchd-run  launchd 专用前台守护模式
#    ./start.sh stop         优雅停机
#    ./start.sh restart      重启
#    ./start.sh status       查看进程状态
#    ./start.sh install      安装 launchd 服务 (开机自启)
#    ./start.sh uninstall    卸载 launchd 服务
# ═══════════════════════════════════════════════
UV_DEFAULT_INDEX=https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple/ uv sync -v

set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

# uv 官方安装路径；非登录 SSH/cron 常缺此目录，导致「uv: command not found」
export PATH="${HOME}/.local/bin:${PATH}"

source "$SCRIPT_DIR/scripts/channel_env.sh"

PORT="${PORT:-8000}"
LOG_DIR="$SCRIPT_DIR/logs"
mkdir -p "$LOG_DIR"

# ── 颜色定义 ──
GREEN='\033[0;32m'
CYAN='\033[0;36m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
BOLD='\033[1m'
NC='\033[0m'

# ── 检查 uv ──
check_uv() {
    if ! command -v uv &> /dev/null; then
        echo -e "${RED}✗ uv 未安装，请先安装: curl -LsSf https://astral.sh/uv/install.sh | sh${NC}"
        exit 1
    fi
}

# ── 同步依赖 ──
sync_deps() {
    echo -e "${CYAN}📦 同步 Python 依赖 (uv sync)...${NC}"
    UV_DEFAULT_INDEX="${UV_DEFAULT_INDEX:-https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple/}" \
        uv sync -v 2>&1 || { echo -e "${RED}✗ 依赖安装失败${NC}"; exit 1; }
    echo -e "${GREEN}   ✓ 依赖就绪${NC}"
}

# ── 加载 .env ──
load_env() {
    if [ -f .env ]; then
        set -a
        source .env
        set +a
        PROVIDER="${ACTIVE_PROVIDER:-silicon}"
        # 勿用 PREFIX：与 nvm / Node 构建约定冲突，会导致 source nvm.sh 失败并使 set -e 提前退出
        CORTEX_PROVIDER_UC=$(echo "$PROVIDER" | tr '[:lower:]' '[:upper:]')
        eval "API_BASE=\${${CORTEX_PROVIDER_UC}_API_BASE}"
        eval "MODELS=\${${CORTEX_PROVIDER_UC}_MODELS}"
        eval "DEFAULT_MODEL=\${${CORTEX_PROVIDER_UC}_DEFAULT_MODEL}"
    else
        echo -e "${RED}✗ .env 文件未找到，请先创建 (参考 .env.example)${NC}"
        exit 1
    fi
}

# ── 打印启动信息 ──
print_banner() {
    echo ""
    echo -e "${BOLD}╔══════════════════════════════════════════════════╗${NC}"
    echo -e "${BOLD}║         ${GREEN}Cortex Agent Server${NC}${BOLD}                      ║${NC}"
    echo -e "${BOLD}╠══════════════════════════════════════════════════╣${NC}"
    echo -e "${BOLD}║${NC}  Provider : ${CYAN}${PROVIDER}${NC}"
    echo -e "${BOLD}║${NC}  API Base : ${CYAN}${API_BASE}${NC}"
    echo -e "${BOLD}║${NC}  Models   : ${CYAN}${MODELS}${NC}"
    echo -e "${BOLD}║${NC}  Default  : ${CYAN}${DEFAULT_MODEL}${NC}"
    echo -e "${BOLD}║${NC}  Port     : ${CYAN}${PORT}${NC}"
    echo -e "${BOLD}║${NC}  Logs     : ${CYAN}${LOG_DIR}${NC}"
    echo -e "${BOLD}╠══════════════════════════════════════════════════╣${NC}"
    echo -e "${BOLD}║${NC}  ${GREEN}http://localhost:${PORT}${NC}"
    echo -e "${BOLD}║${NC}  ${GREEN}http://localhost:${PORT}/docs${NC}  (API 文档)"
    echo -e "${BOLD}╚══════════════════════════════════════════════════╝${NC}"
    echo ""
}

# ── 杀掉旧进程 ──
kill_old_port() {
    if lsof -ti:$PORT > /dev/null 2>&1; then
        echo -e "${YELLOW}⚠ 端口 $PORT 被占用，正在关闭旧进程...${NC}"
        lsof -ti:$PORT | xargs kill -9 2>/dev/null || true
        sleep 1
    fi
}

stop_channel_process() {
    CHANNEL_NAME="$1"
    PID_FILE="$2"
    if [ -f "$PID_FILE" ]; then
        OLD_PID="$(cat "$PID_FILE" 2>/dev/null || true)"
        if [ -n "$OLD_PID" ] && kill -0 "$OLD_PID" 2>/dev/null; then
            echo -e "${YELLOW}⚠ 检测到旧的${CHANNEL_NAME}进程，正在关闭...${NC}"
            kill "$OLD_PID" 2>/dev/null || true
            sleep 1
        fi
        rm -f "$PID_FILE"
    fi
}

cleanup_channels() {
    stop_channel_process "飞书 Channel " "$LOG_DIR/feishu.pid"
    stop_channel_process "微信 Channel " "$LOG_DIR/wechat.pid"
}

print_channel_status() {
    CHANNEL_NAME="$1"
    PID_FILE="$2"

    if [ -f "$PID_FILE" ]; then
        CHANNEL_PID="$(cat "$PID_FILE" 2>/dev/null || true)"
        if [ -n "$CHANNEL_PID" ] && kill -0 "$CHANNEL_PID" 2>/dev/null; then
            echo -e "${GREEN}   ${CHANNEL_NAME}: ✅ 运行中 (PID $CHANNEL_PID)${NC}"
            return
        fi
    fi

    echo -e "${YELLOW}   ${CHANNEL_NAME}: ⏸ 未运行${NC}"
}

# ── 启动飞书 Channel ──
start_feishu() {
    FEISHU_DIR="$SCRIPT_DIR/feishu"
    if [ -f "$FEISHU_DIR/package.json" ]; then
        ensure_channel_env "$FEISHU_DIR"
        if ! channel_dependencies_ready "$FEISHU_DIR"; then
            echo -e "${YELLOW}⏭  飞书 Channel 依赖未安装，跳过 (请先执行: cd feishu && npm install)${NC}"
            return 0
        fi
        FEISHU_LOG="$LOG_DIR/feishu.log"
        FEISHU_PID_FILE="$LOG_DIR/feishu.pid"
        stop_channel_process "飞书 Channel " "$FEISHU_PID_FILE"

        echo -e "${CYAN}🐦 启动飞书 Channel → 日志: logs/feishu.log${NC}"
        
        # 尝试加载 NVM；nvm 在部分环境下会返回非零，勿让 set -e 中断整条启动链
        export NVM_DIR="$HOME/.nvm"
        set +e
        [ -s "$NVM_DIR/nvm.sh" ] && \. "$NVM_DIR/nvm.sh"
        set -e
        if ! command -v node &>/dev/null; then
            echo -e "${RED}未找到 node，无法启动飞书 Channel（请安装 Node 或将 nvm 的 node 加入 PATH）${NC}"
            return 0
        fi
        NODE_BIN="$(command -v node)"

        # Node 25+：避免 npx tsx 主入口加载上级目录 TS 时出现错误 ESM 导出；用原生 strip-types
        (cd "$FEISHU_DIR" && exec "$NODE_BIN" --experimental-strip-types entry.ts >> "$FEISHU_LOG" 2>&1) &
        FEISHU_PID=$!
        echo "$FEISHU_PID" > "$FEISHU_PID_FILE"
        echo -e "${GREEN}   飞书 PID: $FEISHU_PID${NC}"
        sleep 1
        if ! kill -0 "$FEISHU_PID" 2>/dev/null; then
            echo -e "${RED}飞书 Channel 启动后立即退出，请查看 logs/feishu.log${NC}"
            rm -f "$FEISHU_PID_FILE"
        fi
    else
        echo -e "${YELLOW}⏭  飞书 Channel 未安装，跳过 (缺少 feishu/package.json)${NC}"
    fi
}

# ── 启动微信 Channel ──
start_wechat() {
    WECHAT_DIR="$SCRIPT_DIR/wechat"
    if [ -f "$WECHAT_DIR/package.json" ]; then
        ensure_channel_env "$WECHAT_DIR"
        if ! channel_dependencies_ready "$WECHAT_DIR"; then
            echo -e "${YELLOW}⏭  微信 Channel 依赖未安装，跳过 (请先执行: cd wechat && npm install)${NC}"
            return 0
        fi
        WECHAT_LOG="$LOG_DIR/wechat.log"
        WECHAT_PID_FILE="$LOG_DIR/wechat.pid"
        stop_channel_process "微信 Channel " "$WECHAT_PID_FILE"

        echo -e "${CYAN}💬 启动微信 Channel → 日志: logs/wechat.log${NC}"

        export NVM_DIR="$HOME/.nvm"
        set +e
        [ -s "$NVM_DIR/nvm.sh" ] && \. "$NVM_DIR/nvm.sh"
        set -e
        if ! command -v node &>/dev/null; then
            echo -e "${RED}未找到 node，无法启动微信 Channel${NC}"
            return 0
        fi
        NODE_BIN="$(command -v node)"

        (cd "$WECHAT_DIR" && exec "$NODE_BIN" --experimental-strip-types entry.ts >> "$WECHAT_LOG" 2>&1) &
        WECHAT_PID=$!
        echo "$WECHAT_PID" > "$WECHAT_PID_FILE"
        echo -e "${GREEN}   微信 PID: $WECHAT_PID${NC}"
        sleep 1
        if ! kill -0 "$WECHAT_PID" 2>/dev/null; then
            echo -e "${RED}微信 Channel 启动后立即退出，请查看 logs/wechat.log${NC}"
            rm -f "$WECHAT_PID_FILE"
        fi
    else
        echo -e "${YELLOW}⏭  微信 Channel 未安装，跳过 (缺少 wechat/package.json)${NC}"
    fi
}

# ── 仅在未运行时拉起 IM Channel（守护进程定期补齐；避免误杀仍在运行的进程）──
maybe_start_feishu() {
    FEISHU_DIR="$SCRIPT_DIR/feishu"
    [ -f "$FEISHU_DIR/package.json" ] || return 0
    FEISHU_PID_FILE="$LOG_DIR/feishu.pid"
    if [ -f "$FEISHU_PID_FILE" ]; then
        local p
        p="$(cat "$FEISHU_PID_FILE" 2>/dev/null || true)"
        if [ -n "$p" ] && kill -0 "$p" 2>/dev/null; then
            return 0
        fi
    fi
    start_feishu
}

maybe_start_wechat() {
    WECHAT_DIR="$SCRIPT_DIR/wechat"
    [ -f "$WECHAT_DIR/package.json" ] || return 0
    WECHAT_PID_FILE="$LOG_DIR/wechat.pid"
    if [ -f "$WECHAT_PID_FILE" ]; then
        local p
        p="$(cat "$WECHAT_PID_FILE" 2>/dev/null || true)"
        if [ -n "$p" ] && kill -0 "$p" 2>/dev/null; then
            return 0
        fi
    fi
    start_wechat
}

# ── launchd 安装/卸载 ──
PLIST_NAME="com.cortex.agent.plist"
LAUNCHD_DIR="$HOME/Library/LaunchAgents"

install_launchd() {
    echo -e "${CYAN}📋 安装 launchd 服务...${NC}"
    mkdir -p "$LAUNCHD_DIR"
    launchctl unload "$LAUNCHD_DIR/$PLIST_NAME" 2>/dev/null || true
    cp "$SCRIPT_DIR/$PLIST_NAME" "$LAUNCHD_DIR/$PLIST_NAME"
    launchctl load "$LAUNCHD_DIR/$PLIST_NAME"
    echo -e "${GREEN}✓ 已安装到 $LAUNCHD_DIR/$PLIST_NAME${NC}"
    echo -e "${CYAN}  启动: launchctl start com.cortex.agent${NC}"
    echo -e "${CYAN}  停止: launchctl stop com.cortex.agent${NC}"
    echo -e "${CYAN}  状态: launchctl list | grep cortex${NC}"
}

uninstall_launchd() {
    echo -e "${YELLOW}🗑  卸载 launchd 服务...${NC}"
    launchctl unload "$LAUNCHD_DIR/$PLIST_NAME" 2>/dev/null || true
    rm -f "$LAUNCHD_DIR/$PLIST_NAME"
    echo -e "${GREEN}✓ 已卸载${NC}"
}

# ══════════════════════════════════════════════════
# 子命令分发
# ══════════════════════════════════════════════════

case "${1:-}" in
    launchd-run)
        # launchd 专用: 前台运行守护器，但由 shell 负责管理各 Channel 生命周期
        check_uv
        sync_deps
        load_env
        print_banner
        echo -e "${CYAN}🚀 以 launchd 前台模式启动 (统一管理 Cortex / 飞书 / 微信)...${NC}"
        echo ""
        start_feishu
        start_wechat

        SHUTDOWN_REQUESTED=0
        DAEMON_PID=""

        handle_launchd_signal() {
            SHUTDOWN_REQUESTED=1
            if [ -n "$DAEMON_PID" ] && kill -0 "$DAEMON_PID" 2>/dev/null; then
                echo -e "${YELLOW}⚠ 正在停止 launchd 前台守护器...${NC}"
                kill -TERM "$DAEMON_PID" 2>/dev/null || true
            fi
        }

        trap handle_launchd_signal INT TERM
        trap cleanup_channels EXIT

        uv run python cortex/daemon.py start &
        DAEMON_PID=$!

        set +e
        wait "$DAEMON_PID"
        EXIT_CODE=$?
        set -e

        if [ "$SHUTDOWN_REQUESTED" -eq 1 ] && [ -n "$DAEMON_PID" ] && kill -0 "$DAEMON_PID" 2>/dev/null; then
            set +e
            wait "$DAEMON_PID"
            EXIT_CODE=$?
            set -e
        fi

        DAEMON_PID=""

        if [ "$SHUTDOWN_REQUESTED" -eq 1 ]; then
            exit 0
        fi

        exit "$EXIT_CODE"
        ;;

    daemon)
        # 后台守护模式: 通过 cortex/daemon.py watchdog 启动
        check_uv
        sync_deps
        load_env
        print_banner
        echo -e "${CYAN}🛡️  以守护模式启动 (cortexd watchdog)...${NC}"
        echo -e "${CYAN}   健康检查: 每 30s → http://localhost:${PORT}/health${NC}"
        echo -e "${CYAN}   崩溃重启: 指数退避, 最多 20 次${NC}"
        echo -e "${CYAN}   日志轮转: 10MB × 5 份${NC}"
        echo ""
        start_feishu
        start_wechat
        exec uv run python cortex/daemon.py start --daemon
        ;;

    stop)
        # 优雅停机：先停守护器+子进程，再清端口；避免只杀 server 后守护器仍占用 .pid.lock
        echo -e "${CYAN}⏹  停止 Cortex Agent...${NC}"
        uv run python cortex/daemon.py stop 2>/dev/null || python3 cortex/daemon.py stop 2>/dev/null || true

        if lsof -ti:$PORT > /dev/null 2>&1; then
            PID=$(lsof -ti:$PORT | head -1)
            echo -e "${YELLOW}  发送 SIGTERM 到端口 $PORT (PID $PID) ...${NC}"
            lsof -ti:$PORT | xargs kill -15 2>/dev/null || true
            sleep 2
            if lsof -ti:$PORT > /dev/null 2>&1; then
                echo -e "${RED}  SIGTERM 超时, 发送 SIGKILL...${NC}"
                lsof -ti:$PORT | xargs kill -9 2>/dev/null || true
            fi
        fi

        # 残留守护进程（例如 .pid 被删但 watchdog 仍持有 flock）
        if pgrep -f "cortex/daemon.py" >/dev/null 2>&1; then
            echo -e "${YELLOW}⚠ 清理残留守护进程 (cortex/daemon.py)...${NC}"
            pkill -15 -f "cortex/daemon.py" 2>/dev/null || true
            sleep 1
            pkill -9 -f "cortex/daemon.py" 2>/dev/null || true
        fi
        rm -f "$SCRIPT_DIR/.cortex/cortexd.pid.lock" 2>/dev/null || true
        cleanup_channels

        echo -e "${GREEN}✓ 已停止${NC}"
        ;;

    restart)
        # 重启
        "$0" stop
        sleep 1
        "$0" "${2:-daemon}"
        ;;

    status)
        # 查看状态
        if [ -f "$SCRIPT_DIR/.cortex/cortexd.pid" ]; then
            set +e
            uv run python cortex/daemon.py status 2>/dev/null || python3 cortex/daemon.py status
            STATUS_EXIT=$?
            set -e
            print_channel_status "飞书 Channel " "$LOG_DIR/feishu.pid"
            print_channel_status "微信 Channel " "$LOG_DIR/wechat.pid"
            exit "$STATUS_EXIT"
        else
            if lsof -ti:$PORT > /dev/null 2>&1; then
                PID=$(lsof -ti:$PORT | head -1)
                echo -e "${GREEN}✅ 服务器运行中 (PID $PID, 端口 $PORT)${NC}"
                # 简易健康检查
                if curl -sf "http://127.0.0.1:$PORT/health" > /dev/null 2>&1; then
                    echo -e "${GREEN}   健康: ✅${NC}"
                else
                    echo -e "${RED}   健康: ⚠️ 无响应${NC}"
                fi
                print_channel_status "飞书 Channel " "$LOG_DIR/feishu.pid"
                print_channel_status "微信 Channel " "$LOG_DIR/wechat.pid"
            else
                echo -e "${RED}❌ 服务器未运行${NC}"
                exit 1
            fi
        fi
        ;;

    install)
        install_launchd
        ;;

    uninstall)
        uninstall_launchd
        ;;

    channels)
        # 仅补齐已退出或未启动的飞书/微信（不整包重启 Cortex）
        mkdir -p "$LOG_DIR"
        maybe_start_feishu
        maybe_start_wechat
        ;;

    help|--help|-h)
        echo "Cortex Agent Server 管理工具"
        echo ""
        echo "用法: $0 [命令]"
        echo ""
        echo "命令:"
        echo "  (无参数)   前台启动 (Ctrl+C 停止)"
        echo "  daemon     后台守护模式 (watchdog + 健康检查 + 崩溃重启)"
        echo "  launchd-run launchd 专用前台模式 (内部使用)"
        echo "  stop       优雅停机 (SIGTERM → 等待 → SIGKILL)"
        echo "  restart    重启服务"
        echo "  channels   仅拉起已退出的飞书/微信 Channel（主服务由守护器托管时可单独执行）"
        echo "  status     查看进程状态"
        echo "  install    安装 launchd 服务 (macOS 开机自启)"
        echo "  uninstall  卸载 launchd 服务"
        echo "  help       显示此帮助"
        ;;

    *)
        # 默认: 前台启动 (原有行为)
        check_uv
        sync_deps
        load_env
        kill_old_port
        print_banner
        start_feishu
        start_wechat
        trap cleanup_channels EXIT
        exec uv run python server.py 2>&1 | tee -a "$LOG_DIR/server.log"
        ;;
esac
