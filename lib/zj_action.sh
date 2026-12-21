#!/bin/bash
# zj_action.sh — zellij action API 薄封裝層
# 集中處理 Windows 路徑、write 轉義、版本差異；之後 zellij 升級若破壞 API 只改這裡
ZJ="${ZJ:-/c/Users/your-user/bin/zellij.exe}"

zj()              { "$ZJ" "$@"; }
zj_action()       { "$ZJ" action "$@"; }
zj_list_panes()   { "$ZJ" action list-panes --json --all 2>/dev/null; }
zj_write_chars()  { "$ZJ" action write-chars "$1" 2>/dev/null; }
zj_enter()        { "$ZJ" action write 13 2>/dev/null; }
zj_close_pane()   { "$ZJ" action close-pane --pane-id "$1" 2>/dev/null; }
zj_kill_session() { "$ZJ" kill-session "$1" 2>/dev/null; }

# ═══════════════════════════════════════════════════════════════════
# Pane 螢幕狀態偵測（純本地、不打網路）
# ═══════════════════════════════════════════════════════════════════
#
# 回傳值：CREATED | BOOTING | DIALOG | CONNECTING | WORKING
#
# DIALOG 時自動按 Enter（唯一按鍵的時機）。
# 不查 broker — caller 自己查（避免 watchdog 每 2 秒打 curl）。

zj_screen_state() {
    local pid="$1"
    local screen
    screen=$("$ZJ" action dump-screen --pane-id "$pid" 2>/dev/null) || { echo "CREATED"; return; }
    [ -z "$screen" ] && { echo "CREATED"; return; }

    # Dialog → 按 Enter（最高優先級，用 tail -15 + 合併成單行避免窄 pane 斷行漏判）
    local bottom
    bottom=$(echo "$screen" | tail -15)
    local bottom_oneline
    bottom_oneline=$(echo "$bottom" | tr '\n' ' ' | tr -s ' ')
    # Rate limit dialog — 按 Enter 確認「Stop and wait」（預設選項 1）
    if echo "$bottom_oneline" | grep -qi "hit your limit\|Stop and wait for limit\|resets.*pm\|resets.*am"; then
        "$ZJ" action write --pane-id "$pid" 13 2>/dev/null || true
        echo "RATE_LIMITED"; return
    fi
    # B5（2026-09-07 顧問紅隊）：畫面底部若是 zat 正在注入/剛注入的隊友訊息（帶 [隊友訊息] 或回覆指令
    # 尾巴 zat.py send），其內容可能含 "Enter to confirm" 等字樣——這不是對話框，禁止搶按 Enter，
    # 否則會在 backend.inject 的等待窗口內提前送出半截文字。
    if echo "$bottom_oneline" | grep -q "\[隊友訊息\]\|zat.py send\|zat send --from"; then
        echo "INJECTING"; return
    fi
    # Dev-channels / permissions dialog（窄 pane 會把文字斷行，用 oneline 合併判斷）
    if echo "$bottom_oneline" | grep -qi "Enter to confirm\|Esc to cancel\|\[Y/n\]\|Do you want to"; then
        "$ZJ" action write --pane-id "$pid" 13 2>/dev/null || true
        echo "DIALOG"; return
    fi
    if echo "$bottom_oneline" | grep -qi "I am using this for local development"; then
        "$ZJ" action write --pane-id "$pid" 13 2>/dev/null || true
        echo "DIALOG"; return
    fi
    # 二次判斷：有 "Listening for channel" 但還沒有 ❯ prompt → 仍在 dialog 畫面
    if echo "$bottom_oneline" | grep -qi "Listening for channel" && ! echo "$screen" | grep -q "❯"; then
        "$ZJ" action write --pane-id "$pid" 13 2>/dev/null || true
        echo "DIALOG"; return
    fi
    # 已在工作（看到 tool call / thinking indicator / 待命）
    if echo "$screen" | grep -qi "Called claude-peers\|mcp__claude-peers\|Summary.*設定\|待命中\|Cooked for\|Sautéed\|Osmosing\|Churned for"; then
        echo "WORKING"; return
    fi
    # MCP 仍在連線
    if echo "$screen" | grep -qi "MCP servers still connecting\|MCP.*仍在連線\|仍在連線中"; then
        echo "CONNECTING"; return
    fi
    # CLI prompt 已就緒（❯ 符號 = 可接受輸入，已過 dialog）
    if echo "$screen" | grep -q "❯"; then
        echo "WORKING"; return
    fi
    # CLI 已啟動但還沒到 dialog
    if echo "$screen" | grep -qi "Claude Code v"; then
        echo "BOOTING"; return
    fi

    echo "CREATED"
}

# Broker 註冊檢查（需要 name + nonce）
# 用法：if zj_is_registered "A" "abc123"; then ...
# 為效率，也可傳入預抓的 broker JSON 當第三參數
zj_is_registered() {
    local name="$1" nonce="$2" broker_json="${3:-}"
    if [ -z "$broker_json" ]; then
        broker_json=$(curl -s --max-time 2 -X POST http://localhost:7899/list-peers \
            -H 'content-type: application/json' -d '{"scope":"machine"}' 2>/dev/null)
    fi
    [ -z "$broker_json" ] && return 1
    echo "$broker_json" | python -c "
import json, sys
name, nonce = sys.argv[1], sys.argv[2]
# 用 name + nonce 的純 ASCII 部分匹配，避免中文 '隊員' 被 encoding 損壞
# summary 格式：'隊員 <name> #<nonce>...'
# 只要 summary 同時包含 ' <name> #' 和 nonce 就算匹配
target_name = ' %s #' % name
try: data = json.load(sys.stdin)
except: sys.exit(1)
for p in data:
    s = p.get('summary') or ''
    if target_name in s and nonce in s:
        sys.exit(0)
sys.exit(1)
" "$name" "$nonce" 2>/dev/null
}

# 向後相容 wrapper
zj_smart_enter() {
    local state
    state=$(zj_screen_state "$1")
    [ "$state" = "DIALOG" ] && return 0
    return 1
}
