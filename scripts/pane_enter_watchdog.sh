#!/bin/bash
# pane_enter_watchdog.sh — 常駐背景守門員，自動按 Enter 通過新隊員 pane 的 dev-channels dialog
#
# 設計：
# - 每 2 秒掃 list-panes，找出所有非 MAIN、非 plugin 的 terminal pane
# - 對每個「首次發現」的 pane，在接下來 20 秒內每 2 秒打一次 Enter（共 10 次）
# - 20 秒後該 pane 不再被打擾（claude CLI 已穩定接收輸入，避免送出空 prompt）
# - 若 broker 已看到該 pane 對應的 summary（隊員已 register），立即停止打 Enter
# - watchdog 自身存活上限 30 分鐘，到期自動退出避免遺留
#
# 啟動：在 zellij session 內由 claude_main_wrapper.sh 背景 spawn
# 停止：session 結束時隨 zellij 一起死，或手動 kill

set -u

# locale: 強制 UTF-8，避免 C/POSIX locale 下 grep 中文 summary 失敗
export LC_ALL=C.UTF-8
export LANG=C.UTF-8

# ZAT_ROOT：本 repo 根目錄（環境變數 ZAT_ROOT 可覆寫；否則以本腳本位置推導，不再寫死部署路徑）
ZAT_ROOT="${ZAT_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
ZJ=$HOME/bin/zellij.exe
source "${ZAT_ROOT}/lib/zj_action.sh"
# log 路徑加 session 後綴：避免兩個 zellij session 並發寫亂同一檔案
SESSION_TAG="${ZELLIJ_SESSION_NAME:-no_session}"
LOG="$HOME/.claude/.pane_enter_watchdog_${SESSION_TAG}.log"
MAX_RUNTIME=1800   # 30 分鐘
PER_PANE_DURATION=60  # 每個新 pane 處理窗口（秒）：持續按 Enter 直到 broker register 或超時
SCAN_INTERVAL=2

START=$(date +%s)
exec >>"$LOG" 2>&1
echo "[$(date '+%H:%M:%S')] watchdog 啟動 (PID=$$, session=${ZELLIJ_SESSION_NAME:-unknown})"

# pane_id → 首次發現的 epoch
declare -A pane_first_seen

# pane_id → 是否已完成（WORKING 或超時）
declare -A pane_done

# pane_id → title
declare -A pane_title

while true; do
    NOW=$(date +%s)
    ELAPSED=$((NOW - START))
    # 時鍾倒退保護（NTP 同步 / VM snapshot restore 可能導致）
    if [ "$ELAPSED" -lt 0 ]; then
        echo "[$(date '+%H:%M:%S')] 時鍾倒退 (elapsed=${ELAPSED})，重設 START"
        START=$NOW
        ELAPSED=0
    fi
    if [ "$ELAPSED" -ge "$MAX_RUNTIME" ]; then
        echo "[$(date '+%H:%M:%S')] watchdog 達 ${MAX_RUNTIME}s 上限，退出"
        exit 0
    fi

    # Session 耦合：如果指派的 zellij session 不存在了，立即退出避免變孤兒
    # 也避免對其他 zellij session 誤打 Enter
    # 必須帶 -n -s：list-sessions 預設會輸出 ANSI 色碼，行首是 \x1b[32m...，
    # 不加 -n 的話 grep "^name" 永遠匹配不到，會把活著的 session 誤判成已死。
    # 短 grace period（3s）防 zellij attach --create 還在初始化的小窗口。
    if [ -n "${ZELLIJ_SESSION_NAME:-}" ] && [ "$ELAPSED" -ge 3 ]; then
        if ! "$ZJ" list-sessions -n -s 2>/dev/null | grep -Fxq "$ZELLIJ_SESSION_NAME"; then
            echo "[$(date '+%H:%M:%S')] session ${ZELLIJ_SESSION_NAME} 已不存在，watchdog 退出"
            exit 0
        fi
    fi

    # 抓所有非 MAIN、非 plugin 的 terminal pane
    pane_info=$("$ZJ" action list-panes --json --all 2>/dev/null | python -c "
import json, sys
try: data = json.load(sys.stdin)
except: sys.exit(0)
panes = data if isinstance(data, list) else []
if isinstance(data, dict):
    for v in data.values():
        if isinstance(v, list): panes.extend(v)
for p in panes:
    if p.get('is_plugin'): continue
    title = p.get('title') or ''
    if not title: continue
    pid = p.get('id')
    if pid is None: continue
    print('%s|%s' % (pid, title))
" 2>/dev/null)

    while IFS='|' read -r pid title; do
        [ -z "$pid" ] && continue
        # 首次發現：記錄時間 + title
        if [ -z "${pane_first_seen[$pid]:-}" ]; then
            pane_first_seen[$pid]=$NOW
            pane_title[$pid]=$title
            echo "[$(date '+%H:%M:%S')] 發現新 pane id=$pid title=$title，開始 ${PER_PANE_DURATION}s 監控"
        fi

        AGE=$((NOW - pane_first_seen[$pid]))

        # 持續監控（不標記完成），處理 mid-session dialog（如 rate limit）
        # zj_screen_state 偵測到 DIALOG 時自動按 Enter
        state=$(zj_screen_state "$pid")
        case "$state" in
            DIALOG)
                echo "[$(date '+%H:%M:%S')] pane id=$pid ($title) DIALOG → 已按 Enter" ;;
            RATE_LIMITED)
                # zj_screen_state 已按 Enter，這裡只記 log
                if [ -z "${pane_done[$pid]:-}" ] || [ "${pane_done[$pid]}" != "rate_limited" ]; then
                    echo "[$(date '+%H:%M:%S')] pane id=$pid ($title) RATE_LIMITED（已自動確認 Stop and wait）"
                    pane_done[$pid]="rate_limited"
                fi
                ;;
            WORKING)
                # 首次到 WORKING 只印一次 log
                if [ -z "${pane_done[$pid]:-}" ]; then
                    pane_done[$pid]=1
                    echo "[$(date '+%H:%M:%S')] pane id=$pid ($title) 已在工作（持續監控 dialog）"
                fi
                ;;
        esac
    done <<< "$pane_info"

    sleep "$SCAN_INTERVAL"
done
