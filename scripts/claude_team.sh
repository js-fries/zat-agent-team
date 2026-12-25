#!/bin/bash
# claude_team.sh — 主 Claude 動態管理 zellij 隊員 pane
# 用法：
#   claude_team.sh add <name> [right|down]      # 新增一個隊員 pane 並自動跑 claude
#   claude_team.sh add-many <n>                  # 一次開 n 個隊員（alpha/beta/gamma/delta...）
#   claude_team.sh close <name>                  # 關閉指定名字的 pane
#   claude_team.sh close-all                     # 關閉所有隊員（保留 MAIN）
#   claude_team.sh list                          # 列出當前 pane 狀態
#
# 前提：此腳本必須在 zellij session 內執行（ZELLIJ_SESSION_NAME 會自動存在）

# [claude code 2026-05-31] 移除 set -e。
# 根因：本腳本充滿輪詢（curl broker / grep / zellij action / python diff）這類「合法非零回傳」的命令，
# set -e 會在任一未加 `|| true` 的非零處殺掉整個腳本 → add-many 建到一半就死、隊員 pane rename 來不及跑（名字亂碼）。
# 腳本本身已大量用 `|| true` / `2>/dev/null` 防禦，移除 set -e 後行為更穩健（add/add-many/tell/read 不再中途夭折）。
set +e

if [ -z "$ZELLIJ_SESSION_NAME" ]; then
    echo "ERROR: 不在 zellij session 內。請先執行 'zellij --layout claude-solo'" >&2
    exit 1
fi

# 最多 7 個隊員（+ MAIN = 8 人 Team，2 列 × 4 格）
# ZAT_ROOT：本 repo 根目錄（環境變數 ZAT_ROOT 可覆寫；否則以本腳本位置推導，不再寫死部署路徑）
ZAT_ROOT="${ZAT_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
NAMES=(alpha beta gamma delta epsilon zeta eta theta iota kappa lambda)
MAX_TEAMMATES=7

# 用 list-panes JSON 找出指定 pane 名稱的 pane_id（Gemini 顧問建議：精準定位 > 方向鍵連打）
_pane_id_by_name() {
    local target="$1"
    zellij action list-panes --json --all 2>/dev/null | python -c "
import json, sys
target = sys.argv[1]
try: data = json.load(sys.stdin)
except: sys.exit(0)
panes = []
if isinstance(data, dict):
    for v in data.values():
        if isinstance(v, list): panes.extend(v)
elif isinstance(data, list):
    panes = data
for p in panes:
    if p.get('name') == target or p.get('title') == target:
        pid = p.get('pane_id') if p.get('pane_id') is not None else p.get('id')
        if pid is not None: print(pid); break
" "$target" 2>/dev/null
}

# [claude code 2026-05-31] name→pane_id 狀態檔（免 channel 模式核心）。
# 在建立時就記下 pane_id，tell/read/close 直接查表，不再受 OSC title 亂碼影響。
_panes_file() { echo "$HOME/.claude/.team_panes_${ZELLIJ_SESSION_NAME}"; }
_panes_set() {  # <name> <pane_id>
    local f; f=$(_panes_file)
    touch "$f" 2>/dev/null
    grep -v "^$1=" "$f" 2>/dev/null > "${f}.tmp"; mv "${f}.tmp" "$f" 2>/dev/null
    echo "$1=$2" >> "$f"
}
_panes_get() {  # <name> → pane_id（查不到回空）
    local f; f=$(_panes_file)
    [ -f "$f" ] && grep "^$1=" "$f" 2>/dev/null | tail -1 | cut -d= -f2
}
_panes_del() {  # <name>
    local f; f=$(_panes_file)
    [ -f "$f" ] || return 0
    grep -v "^$1=" "$f" 2>/dev/null > "${f}.tmp"; mv "${f}.tmp" "$f" 2>/dev/null
}
_panes_names() {  # 列出所有已記錄的隊員名
    local f; f=$(_panes_file)
    [ -f "$f" ] && cut -d= -f1 "$f" 2>/dev/null
}
# 解析隊員 pane_id：優先查狀態檔，查不到再 fallback 到 name 匹配
_resolve_pid() {  # <name>
    local p; p=$(_panes_get "$1")
    [ -z "$p" ] && p=$(_pane_id_by_name "$1")
    echo "$p"
}

# [claude code 2026-05-30 modified] 使用者要求：新增/刪除隊員時自動「平均每個人的畫面」。
# original: 此函式原本「保留版面給隊長」把 MAIN 放大、把最後一個隊員擠成細縫（實測 50/45/5%）。
# modified: 改為呼叫 equalize_panes 把 MAIN + 所有隊員等寬均分（100/N% 每格）。
# 函式名保留不變 → 所有原呼叫點（add / add-many / remove）自動套用均分行為。
_resize_main_to_priority() {
    # [claude code 2026-05-31] 改為 no-op：版面交給 zellij 原生自動平鋪（new-pane 不帶 --direction）。
    # zellij 會自動把 MAIN+隊員排成均勻網格（≤4→單列各25%；5-8→2列×4格），close 後同列自動重分。
    # 舊的 equalize_panes（單列邏輯）會破壞 2 列網格，故停用；保留檔案供 ≤4 單列場景手動 `balance` 用。
    return 0
}

# 焦點移到當列最右端的隊員 pane（若無隊員則 MAIN）
# 策略：依 NAMES 順序逐個找最後一個存在的 pane，focus 過去
_focus_last_teammate_or_main() {
    local last=""
    for n in "${NAMES[@]}"; do
        local pid
        pid=$(_pane_id_by_name "$n")
        [ -n "$pid" ] && last="$pid"
    done
    if [ -z "$last" ]; then
        last=$(_pane_id_by_name MAIN)
    fi
    if [ -n "$last" ]; then
        zellij action focus-pane --pane-id "$last" 2>/dev/null || true
    fi
}

cmd_add() {
    local name="${1:?name required}"
    local dir="${2:-right}"
    local reposition="${3:-yes}"  # add-many 呼叫時傳 no 跳過自動定位
    local worktree_flag=""
    local no_wait_flag=""
    # 解析旗標（任意位置）
    for arg in "$@"; do
        [ "$arg" = "--worktree" ] && worktree_flag="yes"
        [ "$arg" = "--no-wait" ] && no_wait_flag="yes"
    done
    # 安全閘：拒絕非 ASCII 字元（中文會讓 zellij IPC 炸掉整個 session）
    if [[ ! "$name" =~ ^[A-Za-z0-9_-]+$ ]]; then
        echo "ERROR: pane 名稱只接受 ASCII 字母/數字/底線/連字號，收到: '$name'" >&2
        echo "        中文/全形字元會讓 zellij server 崩潰，請改用英文或代號（如 A、jack、team1）" >&2
        exit 2
    fi
    # 重名檢查 1：pane 層級 — 同名 pane 已存在就拒絕（避免 timeout 重試建重複 pane）
    local _existing_pid
    _existing_pid=$(_pane_id_by_name "$name")
    if [ -n "$_existing_pid" ]; then
        echo "ERROR: pane '${name}' 已存在（pane_id=${_existing_pid}）。等待就緒或先 close 再重建。" >&2
        exit 4
    fi
    # 重名檢查 2：broker 層級 — 本 session nonce 下不可有同名隊員
    local _nf="$HOME/.claude/.team_session_nonce_${ZELLIJ_SESSION_NAME}"
    local _nonce=""
    [ -f "$_nf" ] && _nonce=$(cat "$_nf" 2>/dev/null | tr -d '\r\n')
    if [ -n "$_nonce" ]; then
        local dup
        dup=$(curl -s --max-time 2 -X POST http://localhost:7899/list-peers \
            -H 'content-type: application/json' -d '{"scope":"machine"}' 2>/dev/null | python -c "
import json, sys
name_tag = ' %s #%s' % (sys.argv[1], sys.argv[2])
try: data = json.load(sys.stdin)
except: sys.exit(0)
for p in data:
    s = p.get('summary') or ''
    if name_tag in s:
        print(p.get('id', 'DUP')); break
" "$name" "$_nonce" 2>/dev/null)
        if [ -n "$dup" ]; then
            echo "ERROR: 隊員 '${name}' 已存在於本 session（peer_id=${dup}）。請先 close 或改用其他名字。" >&2
            exit 4
        fi
    fi
    # 自動定位 + 布局規則：2 列 × 4 格（上列 MAIN + 3 隊員，下列 4 隊員），最多 7 隊員（含 MAIN 共 8 人）
    if [ "$reposition" = "yes" ]; then
        local existing=0
        for n in "${NAMES[@]}"; do
            [ -n "$(_pane_id_by_name "$n")" ] && existing=$((existing + 1))
        done
        # 容量閘門
        if [ "$existing" -ge "$MAX_TEAMMATES" ]; then
            echo "ERROR: 已達 Team 上限（${MAX_TEAMMATES} 隊員 + MAIN = 8 人）" >&2
            exit 3
        fi
        # 換列判斷：existing=3（上列已滿 MAIN+α+β+γ）→ 第 4 個隊員從 MAIN 下方切 down
        # 僅此一次換列，其餘 existing=4,5,6 都繼續 right
        if [ "$existing" -eq 3 ]; then
            local anchor_pid
            anchor_pid=$(_pane_id_by_name "MAIN")
            [ -n "$anchor_pid" ] && zellij action focus-pane --pane-id "$anchor_pid" 2>/dev/null || true
            dir="down"
            echo "[claude_team] 上列已滿 4 格（MAIN + 3 隊員），換至下列從 MAIN 下方切"
        elif [ "$dir" = "right" ]; then
            _focus_last_teammate_or_main
        fi
    fi
    # 讀本 session 的 nonce（main_wrapper 啟動時寫入「.team_session_nonce_<SESSION>」）
    # 隊員 set_summary 帶上 nonce，所有就緒判定靠 nonce 比對，避開跨 session 殘留 peer 誤判
    local NONCE_FILE="$HOME/.claude/.team_session_nonce_${ZELLIJ_SESSION_NAME}"
    local NONCE=""
    if [ -f "$NONCE_FILE" ]; then
        NONCE=$(cat "$NONCE_FILE" 2>/dev/null | tr -d '\r\n')
    fi
    [ -z "$NONCE" ] && NONCE="UNKNOWN"

    # === Initial context: cwd / git branch / 主 Claude 任務摘要 / worktree ===
    local MAIN_CWD MAIN_BRANCH MAIN_SUMMARY WORK_DIR
    MAIN_CWD="$PWD"
    MAIN_BRANCH=$(git -C "$MAIN_CWD" branch --show-current 2>/dev/null || echo "(no git)")
    MAIN_SUMMARY=$(curl -s --max-time 2 -X POST http://localhost:7899/list-peers \
        -H 'content-type: application/json' -d '{"scope":"machine"}' 2>/dev/null | python -c "
import json, sys
nonce = sys.argv[1]
needle = 'Team Lead (MAIN) #' + nonce
try: data = json.load(sys.stdin)
except: sys.exit(0)
for p in data:
    s = p.get('summary') or ''
    if needle in s: print(s); break
" "$NONCE" 2>/dev/null || echo "")
    [ -z "$MAIN_SUMMARY" ] && MAIN_SUMMARY="(主 Claude summary 暫無)"
    WORK_DIR="$MAIN_CWD"
    # --worktree: 自動 git worktree add 到隔離目錄
    if [ -n "$worktree_flag" ]; then
        if git -C "$MAIN_CWD" rev-parse --git-dir >/dev/null 2>&1; then
            local WT_PARENT
            WT_PARENT=$(git -C "$MAIN_CWD" rev-parse --show-toplevel 2>/dev/null)/../.team_worktrees
            mkdir -p "$WT_PARENT"
            WORK_DIR="${WT_PARENT}/${ZELLIJ_SESSION_NAME}_${name}"
            if [ ! -d "$WORK_DIR" ]; then
                git -C "$MAIN_CWD" worktree add "$WORK_DIR" 2>&1 | sed 's/^/[worktree] /' || true
            fi
            echo "[claude_team] 隊員 ${name} 工作目錄: ${WORK_DIR}"
        else
            echo "[claude_team] WARNING: --worktree 但 cwd 不是 git repo，忽略" >&2
        fi
    fi

    # 隊員 system prompt（免 channel 模式）：身份 + 終端收任務協議 + nonce + initial context
    # [claude code 2026-05-31] 公司託管帳號 org policy 擋 dev-channels → 改「終端注入」派工，
    # 不再依賴 claude-peers send_message/check_messages 互通（那需要 channelsEnabled，IT 才能開）。
    local role="你是 Claude Team 隊員 ${name}（session #${NONCE}）。\
\
## 工作環境上下文\
- 主 Claude cwd: ${MAIN_CWD}\
- git branch: ${MAIN_BRANCH}\
- 你的工作目錄: ${WORK_DIR}\
\
## 運作方式（免 channel 模式）\
- 你的任務會**直接出現在這個終端**（由隊長透過終端送入）。收到就正常處理、正常回覆即可。\
- 本環境 channel push 已停用，你**不需要也不應該**主動呼叫 claude-peers 的 send_message / check_messages / list_peers 來互通。\
- **重要**：你看不到也無法直接聯絡其他隊員。當訊息中提到其他隊員（如「gamma 傳來…」），那只是上下文，**絕對不要**試圖用 claude-peers 去找那個隊員的 ID——你只需處理訊息裡的**文字內容本身**並回覆。隊長負責在隊員間轉述。\
- 要回報隊長時，直接在這個終端正常陳述結果即可，隊長會讀取你的畫面。\
\
## 回報格式\
完成任務時，回覆開頭一句話講結果（例如「完成：pass 率 98%」「收到，開始跑模擬」），方便隊長從畫面讀取。"
    # 啟動隊員：cd 到 WORK_DIR + 設 CLAUDE_ZELLIJ_ROLE=teammate（讓 hook 能區分主/隊員）
    # 先記錄目前所有 pane ID（before snapshot），建立後用 diff 找新 pane
    local _before_pids
    _before_pids=$(zellij action list-panes --json --all 2>/dev/null | python -c "
import json, sys
data = json.load(sys.stdin)
panes = []
if isinstance(data, dict):
    for v in data.values():
        if isinstance(v, list): panes.extend(v)
elif isinstance(data, list):
    panes = data
for p in panes:
    pid = p.get('pane_id') if p.get('pane_id') is not None else p.get('id')
    if pid is not None: print(pid)
" 2>/dev/null)
    # [claude code 2026-05-31] 免 channel 模式：移除 --dangerously-load-development-channels
    # （org policy 會擋它並印 banner；派工改走終端注入，不需要它）。set_summary 走 broker HTTP 仍可用。
    # [claude code 2026-05-31] 移除強制 --direction "$dir"：實測 zellij 不指定方向會「自動 2D 平鋪」成均勻網格
    # （MAIN+3→單列各25%；5-8→2列×4格各25%×50%；close 後同列自動重分）。強制方向才會擠成單列細縫。
    # [claude code 2026-06-09] MCP allow-list：與 PS7 claude 包裝一致 —— 停用的 MCP server
    # 不在 teammate pane spawn（每個 pane 省用量）。disabled 旗標對 CC 引擎無效，只有
    # --strict-mcp-config + allow-list 可靠。.claude.json 不動。檔案不存在則退回原行為。
    PYTHONIOENCODING=utf-8 python "$HOME/.claude/scripts/generate-active-mcp.py" >> "$HOME/.claude/.mcp_active.log" 2>&1 || true
    _MCP_FLAGS=""
    [ -s "$HOME/.claude/active-mcp.json" ] && _MCP_FLAGS="--strict-mcp-config --mcp-config=$(cygpath -m "$HOME/.claude/active-mcp.json" 2>/dev/null || echo "$HOME/.claude/active-mcp.json")"
    zellij action new-pane --name "$name" --close-on-exit --cwd "$WORK_DIR" -- bash -lc \
        "export CLAUDE_ZELLIJ_ROLE=teammate; claude --model sonnet $_MCP_FLAGS --dangerously-skip-permissions --append-system-prompt \"$role\""
    # 解析剛建好的 pane id：用 before/after diff 找新 pane（不依賴 name/title 匹配，避免 OSC 覆蓋競態）
    sleep 1
    local new_pid=""
    for _try in 1 2 3 4 5; do
        new_pid=$(zellij action list-panes --json --all 2>/dev/null | python -c "
import json, sys
before = set(sys.argv[1].split())
try: data = json.load(sys.stdin)
except: sys.exit(0)
panes = []
if isinstance(data, dict):
    for v in data.values():
        if isinstance(v, list): panes.extend(v)
elif isinstance(data, list):
    panes = data
# [claude code 2026-05-30] cardinality 校驗：收集所有新增的非 plugin pane。
# 恰好 1 個才採用；>1 個代表競態(並行建 pane)，回空讓上層 retry/fallback，不盲取第一個。
new_ids = []
for p in panes:
    pid = p.get('pane_id') if p.get('pane_id') is not None else p.get('id')
    if pid is not None and str(pid) not in before and not p.get('is_plugin'):
        new_ids.append(pid)
if len(new_ids) == 1:
    print(new_ids[0])
elif len(new_ids) > 1:
    sys.stderr.write('[claude_team] WARNING: diff 抓到 %d 個新 pane %s，疑似競態，本輪不採用\n' % (len(new_ids), new_ids))
" "$_before_pids" 2>/dev/null)
        [ -n "$new_pid" ] && break
        sleep 0.5
    done
    if [ -z "$new_pid" ]; then
        # Fallback: 嘗試 name 匹配
        new_pid=$(_pane_id_by_name "$name")
    fi
    if [ -z "$new_pid" ]; then
        echo "[claude_team] WARNING: 找不到剛建立的 pane '${name}' 的 pane_id，後續操作將回退到 focused pane" >&2
    fi
    # rename pane (OSC title 會被 claude CLI 蓋掉)；用 --pane-id 精準 rename
    if [ -n "$new_pid" ]; then
        zellij action rename-pane --pane-id "$new_pid" "$name" 2>/dev/null || \
            zellij action rename-pane "$name" 2>/dev/null || true
    else
        zellij action rename-pane "$name" 2>/dev/null || true
    fi
    # [claude code 2026-05-31] 持久化 name→pane_id（修 OSC 亂碼致 pane-id 解析失敗 + 供 tell/read 用）
    # 注意：必須用 if（非 `[ ] && cmd`）——後者在 test 為假時回傳非零，會被 set -e 殺掉整個 script
    if [ -n "$new_pid" ]; then _panes_set "$name" "$new_pid"; fi
    # 初始 dialog Enter → pane_enter_watchdog.sh 處理
    # 初始訊息 → cmd_wait_ready / 下方 inline 輪詢處理
    # （不再使用 bg subshell + disown — 不可靠，有時不觸發）
    # --no-wait: 跳過就緒輪詢（搭配 wait-ready 批次等待）
    if [ "$no_wait_flag" = "yes" ]; then
        echo "[claude_team] pane '${name}' 已建立（--no-wait，跳過就緒輪詢）"
        [ "$reposition" = "yes" ] && _resize_main_to_priority
        return 0
    fi
    # [claude code 2026-05-31] 完全脫鉤 claude-peers：就緒偵測改「螢幕偵測 ❯ prompt」，不輪詢 broker、不送 set_summary。
    source "${ZAT_ROOT}/lib/zj_action.sh" 2>/dev/null
    # 先用 max terminal-id 取本隊員 pane_id（順序建立最可靠，MAIN 永遠是最小的 0）→ rename + 持久化
    local _pid
    _pid=$(zellij action list-panes 2>/dev/null | grep -oE '^terminal_[0-9]+' | grep -oE '[0-9]+' | sort -n | tail -1)
    if [ -n "$_pid" ] && [ "$_pid" != "0" ]; then
        zellij action rename-pane --pane-id "$_pid" "$name" 2>/dev/null || true
        _panes_set "$name" "$_pid"
    fi
    [ -z "$_pid" ] && _pid="$new_pid"
    # 輪詢螢幕：claude 載入完成（底部出現 ❯ prompt）即就緒，最多約 40s
    local ready=0 i
    for i in $(seq 1 20); do
        sleep 2
        local scr
        scr=$("$ZJ" action dump-screen --pane-id "$_pid" 2>/dev/null | sed "s/\x1b\[[0-9;]*m//g")
        if echo "$scr" | grep -qiE "hit your limit|used [0-9]+% of|usage limit"; then
            echo "[claude_team] WARNING: pane '${name}' 撞用量上限，停止等待" >&2
            break
        fi
        if echo "$scr" | tail -6 | grep -q "❯"; then
            ready=1
            echo "[claude_team] pane '${name}' 就緒（pane_id=${_pid}）"
            break
        fi
    done
    [ "$ready" -eq 0 ] && echo "[claude_team] WARNING: pane '${name}' 約 40s 內未見就緒 ❯ prompt（可能仍在載入）" >&2
    # 版面交給 zellij 自動平鋪（_resize_main_to_priority 為 no-op）
    if [ "$reposition" = "yes" ]; then
        _resize_main_to_priority
    fi
}

cmd_wait_ready() {
    # 信號驅動的握手等待：用 state machine 追蹤每個隊員的啟動階段
    # 不盲等、不盲打 Enter，每個狀態轉換靠可觀測信號驅動
    local names=("$@")
    [ ${#names[@]} -eq 0 ] && { echo "ERROR: wait-ready 需要至少一個隊員名稱" >&2; return 1; }

    source "${ZAT_ROOT}/lib/zj_action.sh"
    local NONCE_FILE="$HOME/.claude/.team_session_nonce_${ZELLIJ_SESSION_NAME}"
    local NONCE=""
    [ -f "$NONCE_FILE" ] && NONCE=$(cat "$NONCE_FILE" 2>/dev/null | tr -d '\r\n')
    [ -z "$NONCE" ] && NONCE="UNKNOWN"

    # 追蹤每個隊員的上一個狀態（只在狀態改變時印 log，避免刷屏）
    declare -A last_state
    declare -A pane_ids
    declare -A msg_sent
    declare -A working_since
    local ready_count=0

    echo "[claude_team] 握手開始：等待 ${#names[@]} 個隊員 → ${names[*]}"

    for i in $(seq 1 60); do
        sleep 1
        local all_done=1

        # 每 5 秒才查一次 broker（省 curl）
        local broker_json=""
        if [ $((i % 5)) -eq 0 ]; then
            broker_json=$(curl -s --max-time 2 -X POST http://localhost:7899/list-peers \
                -H 'content-type: application/json' -d '{"scope":"machine"}' 2>/dev/null)
        fi

        for n in "${names[@]}"; do
            # 已完成的跳過
            [ "${last_state[$n]:-}" = "REGISTERED" ] && continue
            all_done=0

            # 找 pane_id（快取避免每次查）
            if [ -z "${pane_ids[$n]:-}" ]; then
                pane_ids[$n]=$(_pane_id_by_name "$n")
                # [claude code 2026-05-31] 解析成功就持久化（用 if，避免 set -e 在 test 為假時殺 script）
                if [ -n "${pane_ids[$n]}" ]; then _panes_set "$n" "${pane_ids[$n]}"; fi
            fi
            local pid="${pane_ids[$n]:-}"
            [ -z "$pid" ] && continue

            # 螢幕偵測（DIALOG 時自動按 Enter）
            local state
            state=$(zj_screen_state "$pid")

            # 如果螢幕看到 WORKING 且有 broker 資料，檢查是否已註冊
            if [ "$state" = "WORKING" ] && [ -n "$broker_json" ]; then
                if zj_is_registered "$n" "$NONCE" "$broker_json"; then
                    state="REGISTERED"
                fi
            fi

            # [claude code 2026-05-31] 已脫鉤 claude-peers：不再注入 set_summary 初始訊息（cmd_wait_ready 為 legacy，主路徑用 cmd_add 螢幕偵測）

            # 狀態改變才印 log
            if [ "$state" != "${last_state[$n]:-}" ]; then
                case "$state" in
                    CREATED)      echo "[握手] ${n}: 等待 CLI 啟動..." ;;
                    BOOTING)      echo "[握手] ${n}: CLI 已啟動，等待 dialog..." ;;
                    DIALOG)       echo "[握手] ${n}: 偵測到 dialog → 按 Enter" ;;
                    CONNECTING)   echo "[握手] ${n}: MCP 連線中..." ;;
                    RATE_LIMITED) echo "[握手] ${n}: ⚠ 撞 rate limit（已自動確認等待）" ;;
                    WORKING)      echo "[握手] ${n}: 已在工作，等待 broker 註冊..." ;;
                    REGISTERED)
                        echo "[握手] ${n}: ✅ 已註冊"
                        ready_count=$((ready_count + 1))
                        ;;
                esac
                last_state[$n]="$state"
            fi
        done

        [ "$all_done" -eq 1 ] && break
    done

    # 報告結果
    local all_ok=1
    for n in "${names[@]}"; do
        if [ "${last_state[$n]:-}" != "REGISTERED" ]; then
            echo "[握手] ⚠ '${n}' 60s 內未完成（停在 ${last_state[$n]:-UNKNOWN}）" >&2
            all_ok=0
        fi
    done
    echo "[claude_team] 握手結束：${ready_count}/${#names[@]} 完成"
    return $(( 1 - all_ok ))
}

cmd_add_many() {
    # 支援兩種呼法：
    #   add-many 3              → 用預設名 alpha/beta/gamma
    #   add-many name1 name2    → 用自訂名（2+ 個非數字參數）
    local custom_names=()
    local n=0
    if [ $# -eq 1 ] && [[ "$1" =~ ^[0-9]+$ ]]; then
        # 純數字 → 用預設名
        n="$1"
        if [ "$n" -gt "$MAX_TEAMMATES" ]; then
            echo "ERROR: 最多 $MAX_TEAMMATES 個隊員（+ MAIN = 8 人 Team）" >&2
            exit 1
        fi
        for i in $(seq 0 $((n-1))); do
            custom_names+=("${NAMES[$i]}")
        done
    elif [ $# -ge 2 ]; then
        # 多個名稱參數
        custom_names=("$@")
        n=${#custom_names[@]}
        if [ "$n" -gt "$MAX_TEAMMATES" ]; then
            echo "ERROR: 最多 $MAX_TEAMMATES 個隊員（+ MAIN = 8 人 Team）" >&2
            exit 1
        fi
    else
        echo "Usage: add-many <count> | add-many <name1> <name2> [name3...]" >&2
        exit 1
    fi

    # [claude code 2026-05-31] 改為「順序逐一 blocking add」。
    # 原 rapid --no-wait 批次會：①隊員 claude 的 OSC title 與 rename 競態 → pane 名亂碼、_pane_id_by_name 失效；
    # ②快速連續建立時某些 claude 啟動卡住、後續 pane 沒建出。實測順序單獨 add 穩定（名稱乾淨、可 tell/read）。
    # 版面交給 zellij 自動平鋪（new-pane 不帶 --direction）：≤4→單列；5-8→2列×4格。
    local created_names=()
    for name in "${custom_names[@]}"; do
        cmd_add "$name" "right"   # blocking：等該隊員就緒（含 rename + 持久化）再建下一個
        created_names+=("$name")
        sleep 0.5
    done
    echo "已開 $n 個隊員：${created_names[*]}（順序建立，zellij 自動網格平鋪）"
}

# 任意時刻手動均分 pane（使用者覺得版面亂掉時可呼叫）
cmd_balance() {
    # [claude code 2026-05-31] 版面平常由 zellij 自動平鋪維持。balance 僅在「單列 ≤4 格」被手動拖歪時做等寬修正；
    # 2 列網格（>4 格）不套單列 equalize（會破壞網格），交給 zellij 自動平鋪。
    local cnt
    cnt=$(zellij action dump-layout 2>/dev/null | grep -oE 'size="[0-9]+%"' | grep -c .)
    if [ "${cnt:-0}" -ge 2 ] && [ "${cnt:-0}" -le 4 ]; then
        source "${ZAT_ROOT}/lib/equalize_panes.sh" 2>/dev/null || { echo "ERROR: 找不到 equalize_panes.sh" >&2; return 1; }
        equalize_panes "zellij" "$ZELLIJ_SESSION_NAME"
        echo "已均分版面（單列 ${cnt} 格等寬）"
    else
        echo "版面由 zellij 自動平鋪管理（${cnt:-?} 格網格），新增/刪除隊員時自動調整，無需手動均分"
    fi
}

# [claude code 2026-05-30] 移除此處重複的 _pane_id_by_name 定義（原 line 515）。
# 唯一 Source of Truth = 檔案上方 line 24 版本（含 json.load try/except，parse 失敗回空不 crash）。
# 依 TYPE3 顧問收斂（Codex 提出、agy 紅隊確認為真風險且修改成本極低）。

# 從 broker 找出指定隊員名的 claude CLI 進程 PID（Windows 可能為空）
_broker_pid_by_name() {
    local target="$1"
    curl -s -X POST http://localhost:7899/list-peers -H 'content-type: application/json' -d '{"scope":"machine"}' 2>/dev/null | \
        python -c "
import json, sys
try: data = json.load(sys.stdin)
except: sys.exit(0)
name_tag = ' ' + sys.argv[1] + ' '
for p in data:
    s = p.get('summary') or ''
    if name_tag in s or (sys.argv[1] + ' #') in s:
        print(p.get('pid') or ''); break
" "$target" 2>/dev/null
}

# 強殺隊員 claude CLI 進程（避免變孤兒）
_kill_teammate_process() {
    local name="$1"
    local pid
    pid=$(_broker_pid_by_name "$name")
    if [ -n "$pid" ]; then
        # Windows 用 taskkill /F /T（連子程序一起殺）；Linux fallback kill -9
        if command -v taskkill >/dev/null 2>&1; then
            taskkill //F //T //PID "$pid" >/dev/null 2>&1 || true
        else
            kill -9 "$pid" 2>/dev/null || true
        fi
        echo "[claude_team] 已殺 $name (PID=$pid)"
    fi
}

# 移除指定隊員的 git worktree（若有）
_remove_worktree() {
    local name="$1"
    if ! git -C "$PWD" rev-parse --git-dir >/dev/null 2>&1; then return; fi
    local repo_top wt
    repo_top=$(git -C "$PWD" rev-parse --show-toplevel 2>/dev/null) || return
    wt="${repo_top}/../.team_worktrees/${ZELLIJ_SESSION_NAME}_${name}"
    if [ -d "$wt" ]; then
        git -C "$repo_top" worktree remove --force "$wt" 2>&1 | sed 's/^/[worktree-rm] /' || true
        rm -rf "$wt" 2>/dev/null || true
    fi
}

cmd_close() {
    local name="${1:?name required}"
    if [ "$name" = "MAIN" ]; then
        echo "拒絕關閉 MAIN pane" >&2
        exit 1
    fi
    # 先強殺 claude CLI 進程，避免變孤兒（Windows SIGHUP 傳遞不可靠）
    _kill_teammate_process "$name"
    # 再關 zellij pane（_resolve_pid：狀態檔優先，避免 name 查不到）
    local pid
    pid=$(_resolve_pid "$name")
    if [ -n "$pid" ]; then
        zellij action close-pane --pane-id "$pid" 2>/dev/null || true
        echo "已關閉 pane: $name (id=$pid)"
    else
        echo "[claude_team] pane '$name' 不在當前 zellij session，僅殺進程"
    fi
    # [claude code 2026-05-31] 從狀態檔移除（避免 stale entry 讓 tell/read 指到已關的 pane）
    _panes_del "$name"
    # 清 worktree（若 add 時有 --worktree）
    _remove_worktree "$name"
    # 關閉後重排：剩餘 MAIN+隊員等寬均分
    _resize_main_to_priority
}

cmd_close_all() {
    local closed=0
    local killed=0
    # 先用 broker 清所有殘留 claude CLI（不限當前 session 的隊員）
    local orphan_pids
    orphan_pids=$(curl -s -X POST http://localhost:7899/list-peers -H 'content-type: application/json' -d '{"scope":"machine"}' 2>/dev/null | \
        python -c "
import json, sys, os
try: data = json.load(sys.stdin)
except: sys.exit(0)
my_pid = os.getppid()  # 父進程不殺；MAIN 的 claude 也要保
for p in data:
    s = p.get('summary') or ''
    pid = p.get('pid')
    if not pid: continue
    if '隊員' in s:  # 只殺隊員，不碰 MAIN/Lead
        print(pid)
" 2>/dev/null)
    for pid in $orphan_pids; do
        if command -v taskkill >/dev/null 2>&1; then
            taskkill //F //T //PID "$pid" >/dev/null 2>&1 && killed=$((killed+1))
        else
            kill -9 "$pid" 2>/dev/null && killed=$((killed+1))
        fi
    done
    # [claude code 2026-05-31] 關當前 session 所有非 MAIN 的 terminal pane（不靠 name 匹配，避開 OSC 亂碼）
    # 取得 MAIN 的 pane_id（保留），其餘 terminal pane 全關
    local main_id
    main_id=$(_pane_id_by_name MAIN)
    [ -z "$main_id" ] && main_id="0"
    local tid
    for tid in $(zellij action list-panes 2>/dev/null | grep -oE '^terminal_[0-9]+' | grep -oE '[0-9]+'); do
        [ "$tid" = "$main_id" ] && continue
        zellij action close-pane --pane-id "$tid" 2>/dev/null && closed=$((closed+1))
    done
    # 清隊員 worktree（依 NAMES）
    for name in "${NAMES[@]}"; do _remove_worktree "$name"; done
    # [claude code 2026-05-31] command-line 特徵補殺孤兒（免 channel 模式下 broker summary 可能空）
    if command -v powershell.exe >/dev/null 2>&1; then
        powershell.exe -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='node.exe'\" | Where-Object { \$_.CommandLine -like '*Claude Team 隊員*' } | ForEach-Object { Stop-Process -Id \$_.ProcessId -Force -ErrorAction SilentlyContinue }" 2>/dev/null || true
    fi
    # [claude code 2026-05-31] 清空 name→pane_id 狀態檔
    rm -f "$(_panes_file)" 2>/dev/null || true
    echo "關閉 $closed 個 pane，強殺 $killed 個 broker-peer 進程 + command-line 殘留，清狀態檔，清理 worktree"
}

cmd_list() {
    zellij action query-tab-names 2>/dev/null || true
    echo "當前 session: $ZELLIJ_SESSION_NAME"
}

cmd_status() {
    # 即時狀態面板：融合 broker 資料 + pane 握手狀態
    source "${ZAT_ROOT}/lib/zj_action.sh"
    local _nf="$HOME/.claude/.team_session_nonce_${ZELLIJ_SESSION_NAME}"
    local _nonce=""
    [ -f "$_nf" ] && _nonce=$(cat "$_nf" 2>/dev/null | tr -d '\r\n')
    if [ -z "$_nonce" ]; then
        echo "ERROR: 找不到本 session nonce file" >&2
        return 1
    fi

    echo "═══ Team Status ═══  session=${ZELLIJ_SESSION_NAME}  nonce=${_nonce}"
    echo ""
    printf "%-15s | %-15s | %-10s | %s\n" "NAME" "HANDSHAKE" "PEER_ID" "SUMMARY"
    echo "────────────────┼─────────────────┼────────────┼──────────────────────────────"

    # MAIN
    local main_pid
    main_pid=$(_pane_id_by_name MAIN)
    if [ -n "$main_pid" ]; then
        local main_state
        main_state=$(zj_screen_state "$main_pid")
        # broker 找 MAIN 的 summary
        local main_summary
        main_summary=$(curl -s --max-time 2 -X POST http://localhost:7899/list-peers \
            -H 'content-type: application/json' -d '{"scope":"machine"}' 2>/dev/null | \
            python -c "
import json, sys
nonce = sys.argv[1]
try: data = json.load(sys.stdin)
except: sys.exit(0)
for p in data:
    s = p.get('summary') or ''
    if '#' + nonce in s and 'Team Lead' in s:
        print((p.get('id') or '')[:8] + '|' + s[:50]); break
" "$_nonce" 2>/dev/null)
        local main_peer_id main_sum_text
        main_peer_id=$(echo "$main_summary" | cut -d'|' -f1)
        main_sum_text=$(echo "$main_summary" | cut -d'|' -f2-)
        [ -z "$main_peer_id" ] && main_peer_id="-"
        [ -z "$main_sum_text" ] && main_sum_text="(未註冊)"
        printf "%-15s | %-15s | %-10s | %s\n" "MAIN" "$main_state" "$main_peer_id" "$main_sum_text"
    fi

    # 所有隊員 pane
    local pane_info
    pane_info=$(zellij action list-panes --json --all 2>/dev/null | python -c "
import json, sys
try: data = json.load(sys.stdin)
except: sys.exit(0)
panes = data if isinstance(data, list) else []
if isinstance(data, dict):
    for v in data.values():
        if isinstance(v, list): panes.extend(v)
for p in panes:
    title = p.get('name') or p.get('title') or ''
    pid = p.get('pane_id') if p.get('pane_id') is not None else p.get('id')
    if title and title != 'MAIN' and pid is not None and not p.get('is_plugin'):
        print('%s|%s' % (pid, title))
" 2>/dev/null)

    # broker 全量 peer 資料（一次查）
    local broker_data
    broker_data=$(curl -s --max-time 2 -X POST http://localhost:7899/list-peers \
        -H 'content-type: application/json' -d '{"scope":"machine"}' 2>/dev/null)

    while IFS='|' read -r pane_id title; do
        [ -z "$pane_id" ] && continue
        local state
        state=$(zj_screen_state "$pane_id")
        # 補充 broker 註冊狀態
        if [ "$state" = "WORKING" ] && [ -n "$broker_data" ]; then
            zj_is_registered "$title" "$_nonce" "$broker_data" && state="REGISTERED"
        fi

        # broker 找這個隊員
        local peer_info
        peer_info=$(echo "$broker_data" | python -c "
import json, sys
name, nonce = sys.argv[1], sys.argv[2]
name_tag = ' ' + name + ' #' + nonce
try: data = json.load(sys.stdin)
except: sys.exit(0)
for p in data:
    s = p.get('summary') or ''
    if name_tag in s and nonce in s:
        print((p.get('id') or '')[:8] + '|' + s[:50]); break
" "$title" "$_nonce" 2>/dev/null)
        local peer_id sum_text
        peer_id=$(echo "$peer_info" | cut -d'|' -f1)
        sum_text=$(echo "$peer_info" | cut -d'|' -f2-)
        [ -z "$peer_id" ] && peer_id="-"
        [ -z "$sum_text" ] && sum_text="(未註冊)"
        printf "%-15s | %-15s | %-10s | %s\n" "$title" "$state" "$peer_id" "$sum_text"
    done <<< "$pane_info"

    echo ""
}

cmd_inbox() {
    # 印 broker 訊息落地的 jsonl（本 session、今日）
    local LD="$HOME/.claude/team_logs/${ZELLIJ_SESSION_NAME}/$(date +%Y%m%d).jsonl"
    if [ ! -f "$LD" ]; then
        echo "(尚無訊息: $LD)"; return
    fi
    local n="${1:-20}"
    tail -n "$n" "$LD" | python -c "
import json, sys
for line in sys.stdin:
    try: d = json.loads(line)
    except: continue
    print('[%s] %s → %s: %s' % (d.get('sent_at','')[:19].replace('T',' '), (d.get('from_id') or '?')[:6], (d.get('to_id') or '?')[:6], (d.get('text') or '').replace(chr(10),' ')[:200]))
"
}

# [claude code 2026-05-31] 免 channel 模式：終端注入派工/讀回/廣播（取代 claude-peers send_message）
cmd_tell() {  # <name> <msg...>
    local name="$1"; shift
    local msg="$*"
    { [ -z "$name" ] || [ -z "$msg" ]; } && { echo "用法: tell <name> <訊息>" >&2; return 1; }
    local pid; pid=$(_resolve_pid "$name")
    [ -z "$pid" ] && { echo "ERROR: 找不到隊員 '$name' 的 pane（先 add 或確認名字）" >&2; return 1; }
    zellij action write-chars --pane-id "$pid" "$msg" 2>/dev/null
    sleep 0.3
    zellij action write --pane-id "$pid" 13 2>/dev/null
    echo "[claude_team] → ${name}(pane ${pid}): ${msg}"
}
cmd_read() {  # <name> [lines]
    local name="$1"; local n="${2:-20}"
    local pid; pid=$(_resolve_pid "$name")
    [ -z "$pid" ] && { echo "ERROR: 找不到隊員 '$name' 的 pane" >&2; return 1; }
    zellij action dump-screen --pane-id "$pid" 2>/dev/null | sed "s/\x1b\[[0-9;]*m//g" | grep -v '^[[:space:]]*$' | tail -n "$n"
}
cmd_broadcast() {  # <msg...>
    local msg="$*"
    [ -z "$msg" ] && { echo "用法: broadcast <訊息>" >&2; return 1; }
    local nm
    for nm in $(_panes_names); do
        cmd_tell "$nm" "$msg"
        sleep 0.5
    done
}

case "${1:-}" in
    add)        shift; cmd_add "$@" ;;
    add-many)   shift; cmd_add_many "$@" ;;
    wait-ready) shift; cmd_wait_ready "$@" ;;
    balance)    cmd_balance ;;
    tell)       shift; cmd_tell "$@" ;;
    read)       shift; cmd_read "$@" ;;
    broadcast)  shift; cmd_broadcast "$@" ;;
    close)      shift; cmd_close "$@" ;;
    close-all)  cmd_close_all ;;
    list)       cmd_list ;;
    status)     cmd_status ;;
    inbox)      shift; cmd_inbox "$@" ;;
    *)
        echo "Usage: $0 {add <name> [right|down] [--no-wait] [--worktree] | add-many <n> | wait-ready <name1...> | tell <name> <msg> | read <name> [lines] | broadcast <msg> | balance | close <name> | close-all | list | status | inbox [N]}" >&2
        exit 1
        ;;
esac
