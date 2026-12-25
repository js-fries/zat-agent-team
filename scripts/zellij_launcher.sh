#!/bin/bash
# zellij_launcher.sh — 攔截 zellij 啟動，先跑每日版本檢查再 exec
# 安裝方式：.bashrc 加 `alias zellij="<repo>/scripts/zellij_launcher.sh"`

# ZAT_ROOT：本 repo 根目錄（環境變數 ZAT_ROOT 可覆寫；否則以本腳本位置推導，不再寫死部署路徑）
export ZAT_ROOT="${ZAT_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
ZJ=$HOME/bin/zellij.exe
bash "${ZAT_ROOT}/scripts/version_check.sh" 2>/dev/null || true

run_zellij() {
    local lab="${IME_NPU_LAB:-/d/Users/your-user/Desktop/AI_Agent/tool_ime_npu_lab}"   # 選配的私人 lab 整合：可用環境變數 IME_NPU_LAB 覆寫，檔案不存在即自動跳過
    local python="$lab/.venv/Scripts/python.exe"
    local proxy="$lab/pty_npu_proxy.py"
    if [[ ${IME_NPU_NO_PROXY:-} != 1 && ${IME_NPU_IN_PROXY:-} != 1 && -x "$python" && -f "$proxy" ]]; then
        exec "$python" "$(cygpath -w "$proxy")" --zellij "$(cygpath -w "$ZJ")" "$@"
    fi
    exec "$ZJ" "$@"
}

# 自動命名：使用者跑 `zellij --layout claude-solo` 又沒帶 --session 時，
# 用 `zellij attach --create NAME options --default-layout claude-solo`
# 保證「不存在則新建」語意。直接用 `zellij --session NAME --layout X` 會被
# zellij 視為「attach 到 NAME」、不存在就報錯（2026-04-24 實證）。
# 帶秒數避免一分鐘內重啟撞名；其他 zellij 子指令（attach/list-sessions/...）不動
has_session=0
has_layout_solo=0
first_arg=""
for a in "$@"; do
    [ -z "$first_arg" ] && first_arg="$a"
    case "$a" in
        --session|-s) has_session=1 ;;
        --session=*) has_session=1 ;;
        claude-solo) has_layout_solo=1 ;;
    esac
done

# 只在「--layout claude-solo」且沒帶 --session 時用 attach --create 模式
use_attach_create=0
case "$first_arg" in
    --layout|-l)
        if [ "$has_session" -eq 0 ] && [ "$has_layout_solo" -eq 1 ]; then
            use_attach_create=1
        fi
        ;;
esac

if [ "$use_attach_create" -eq 1 ]; then
    session_name="claude-team-$(date +%m%d-%H%M%S)"
    run_zellij attach --create "$session_name" options --default-layout claude-solo
else
    run_zellij "$@"
fi
