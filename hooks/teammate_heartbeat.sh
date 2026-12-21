#!/bin/bash
# teammate_heartbeat.sh — PostToolUse hook
# 隊員每次工具呼叫後更新 summary [hb HH:MM:SS]，順便做 weekly limit 預警
# 條件：在 zellij + role=teammate + 本 session nonce 存在
#
# 修正：不靠 PPID（git-bash 環境下 ppid 是 sh.exe 不是 claude CLI），改用
#       cwd + nonce + 「隊員 」三條件比對找出自己的 peer_id
set -u

# locale: 強制 UTF-8，避免 中文 summary 被 grep/python 誤判
export LC_ALL=C.UTF-8
export LANG=C.UTF-8
export PYTHONIOENCODING=utf-8

[ -n "${ZELLIJ_SESSION_NAME:-}" ] || { echo '{}'; exit 0; }
[ "${CLAUDE_ZELLIJ_ROLE:-}" = "teammate" ] || { echo '{}'; exit 0; }

SESSION_TAG="${ZELLIJ_SESSION_NAME}"
NONCE_FILE="/c/Users/your-user/.claude/.team_session_nonce_${SESSION_TAG}"
LAST_FILE="/c/Users/your-user/.claude/.hb_lastrun_${SESSION_TAG}_$(pwd | python -c "import sys,hashlib; print(hashlib.md5(sys.stdin.read().strip().encode()).hexdigest()[:8])" 2>/dev/null)"
NONCE=""
[ -f "$NONCE_FILE" ] && NONCE=$(cat "$NONCE_FILE" 2>/dev/null | tr -d '\r\n')
[ -z "$NONCE" ] && { echo '{}'; exit 0; }

# 節流：30 秒一次（heartbeat 不需要每 tool 觸發）
NOW=$(date +%s)
if [ -f "$LAST_FILE" ]; then
    LAST=$(cat "$LAST_FILE" 2>/dev/null || echo 0)
    if [ -n "$LAST" ] && [ $((NOW - LAST)) -lt 30 ]; then
        echo '{}'
        exit 0
    fi
fi
echo "$NOW" > "$LAST_FILE"

MY_CWD=$(pwd)
# 用 cwd + nonce + 「隊員 」三條件找自己 peer
PEER_INFO=$(curl -s --max-time 2 -X POST http://localhost:7899/list-peers \
    -H 'content-type: application/json' -d '{"scope":"machine"}' 2>/dev/null | python -c "
import json, sys, os
nonce = sys.argv[1]
my_cwd = os.path.normcase(os.path.abspath(sys.argv[2]))
needle = '#' + nonce
try: data = json.load(sys.stdin)
except: sys.exit(0)
for p in data:
    s = p.get('summary') or ''
    if needle not in s: continue
    if '隊員 ' not in s: continue
    pcwd = os.path.normcase(os.path.abspath(p.get('cwd') or ''))
    if pcwd == my_cwd:
        print((p.get('id') or '') + '||' + s)
        break
" "$NONCE" "$MY_CWD" 2>/dev/null)

[ -z "$PEER_INFO" ] && { echo '{}'; exit 0; }
MY_ID="${PEER_INFO%%||*}"
OLD_SUMMARY="${PEER_INFO#*||}"
[ -z "$MY_ID" ] && { echo '{}'; exit 0; }

BASE=$(echo "$OLD_SUMMARY" | sed -E 's/ ?\[hb [0-9:]+\]//g; s/ ?\[LIMIT_[A-Z]+\]//g')
HB="[hb $(date +%H:%M:%S)]"

LIMIT_TAG=""
if command -v ccusage >/dev/null 2>&1; then
    # 2 秒 timeout，避免 ccusage 慢拖延 hook（hook 應 <100ms）
    PCT=$(timeout 2 ccusage current --json 2>/dev/null | python -c "
import json, sys
try: d=json.load(sys.stdin)
except: sys.exit(0)
used=d.get('used_pct') or d.get('weekly_used_pct') or 0
print(int(used))
" 2>/dev/null)
    if [ -n "$PCT" ] && [ "$PCT" -gt 0 ]; then
        if [ "$PCT" -ge 90 ]; then LIMIT_TAG=" [LIMIT_CRIT]"
        elif [ "$PCT" -ge 75 ]; then LIMIT_TAG=" [LIMIT_WARN]"
        fi
    fi
fi

NEW_SUMMARY="${BASE} ${HB}${LIMIT_TAG}"
curl -s --max-time 2 -X POST http://localhost:7899/set-summary \
    -H 'content-type: application/json' \
    -d "$(python -c "import json,sys; print(json.dumps({'id':sys.argv[1],'summary':sys.argv[2]}))" "$MY_ID" "$NEW_SUMMARY")" \
    >/dev/null 2>&1
echo '{}'
