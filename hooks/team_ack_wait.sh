#!/bin/bash
# team_ack_wait.sh — PostToolUse hook (session-scoped, summary-based ACK)
# 偵測 claude_team.sh add / add-many，等所有目標隊員的 summary 含本 session nonce
# （summary 是隊員主動呼叫 set_summary 設的 → 等同證明 inference 已通）
# 不再用 PING/PONG（broker 沒有 list-messages endpoint，舊版邏輯永遠失敗）
set -u

TIMEOUT=90
POLL_INTERVAL=2
NAMES_POOL=(alpha beta gamma delta epsilon zeta eta theta iota kappa lambda)
BROKER=http://localhost:7899
SESSION_TAG="${ZELLIJ_SESSION_NAME:-no_session}"
NONCE_FILE="/c/Users/your-user/.claude/.team_session_nonce_${SESSION_TAG}"

input=$(cat)
cmd=$(echo "$input" | python -c "import json,sys; print(json.loads(sys.stdin.read()).get('tool_input',{}).get('command','') or '')" 2>/dev/null)

names=()
if [[ "$cmd" =~ claude_team\.sh[[:space:]]+add[[:space:]]+([A-Za-z0-9_-]+) ]]; then
    names=("${BASH_REMATCH[1]}")
elif [[ "$cmd" =~ claude_team\.sh[[:space:]]+add-many[[:space:]]+([0-9]+) ]]; then
    n="${BASH_REMATCH[1]}"
    for i in $(seq 0 $((n-1))); do names+=("${NAMES_POOL[$i]}"); done
fi

# 非 add 指令：放行
if [ ${#names[@]} -eq 0 ]; then
    echo '{}'
    exit 0
fi

NONCE=""
[ -f "$NONCE_FILE" ] && NONCE=$(cat "$NONCE_FILE" 2>/dev/null | tr -d '\r\n')
if [ -z "$NONCE" ]; then
    ctx="[Team Handshake] WARNING: 找不到 session nonce file ($NONCE_FILE)，無法驗證隊員身份。隊長請手動 list_peers 確認，並告知使用者重啟 zellij。"
    python -c "import json,sys; print(json.dumps({'hookSpecificOutput':{'hookEventName':'PostToolUse','additionalContext':sys.argv[1]}}))" "$ctx"
    exit 0
fi

_peer_id_for() {
    local target="$1"
    curl -s --max-time 3 -X POST "$BROKER/list-peers" \
        -H 'content-type: application/json' -d '{"scope":"machine"}' 2>/dev/null | python -c "
import json, sys
target = sys.argv[1]
nonce = sys.argv[2]
needle = '隊員 %s #%s' % (target, nonce)
try: data = json.load(sys.stdin)
except: sys.exit(0)
matched = [p for p in data if needle in (p.get('summary') or '')]
if matched:
    matched.sort(key=lambda p: p.get('registered_at') or '', reverse=True)
    print(matched[0].get('id') or '')
" "$target" "$NONCE" 2>/dev/null
}

declare -A acked
declare -A failed
deadline=$(($(date +%s) + TIMEOUT))

while [ "$(date +%s)" -lt "$deadline" ]; do
    pending=0
    for name in "${names[@]}"; do
        [ -n "${acked[$name]:-}" ] && continue
        peer_id=$(_peer_id_for "$name")
        if [ -n "$peer_id" ]; then
            acked[$name]=$peer_id
        else
            pending=$((pending+1))
        fi
    done
    [ "$pending" -eq 0 ] && break
    sleep "$POLL_INTERVAL"
done

for name in "${names[@]}"; do
    if [ -z "${acked[$name]:-}" ]; then
        failed[$name]="timeout (broker 未看到 summary 含 #${NONCE})"
    fi
done

ok_lines=""
for name in "${!acked[@]}"; do
    ok_lines+="  - 隊員 ${name} → peer_id=${acked[$name]}\n"
done
fail_lines=""
for name in "${!failed[@]}"; do
    fail_lines+="  - 隊員 ${name}: ${failed[$name]}\n"
done

if [ ${#failed[@]} -eq 0 ]; then
    ctx=$(printf "[Team Handshake OK] session #%s\n所有隊員的 summary 已含 nonce（證明 inference 通）：\n%b可直接用上方 peer_id 派工。" "$NONCE" "$ok_lines")
elif [ ${#acked[@]} -gt 0 ]; then
    ctx=$(printf "[Team Handshake PARTIAL] session #%s\n通過：\n%b\n失敗（不可派工，請重新 add 或請使用者重啟 zellij）：\n%b" "$NONCE" "$ok_lines" "$fail_lines")
else
    ctx=$(printf "[Team Handshake FAILED] session #%s\n所有隊員交握失敗：\n%b\n常見原因：\n  1. dev-channels dialog 未過 → 看 watchdog log /c/Users/your-user/.claude/.pane_enter_watchdog_%s.log\n  2. weekly limit 用完 → 隊員無法 inference 呼叫 set_summary\n  3. claude-peers MCP server 未啟動\n禁止派工，請告知使用者並等待修復。" "$NONCE" "$fail_lines" "$SESSION_TAG")
fi

python -c "import json,sys; print(json.dumps({'hookSpecificOutput':{'hookEventName':'PostToolUse','additionalContext':sys.argv[1]}}))" "$ctx"
