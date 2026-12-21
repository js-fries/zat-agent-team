#!/bin/bash
# team_inbox_pull.sh — PreToolUse hook
# 條件：必須在 zellij + role=main + 本 session nonce 存在
#
# 設計修正：
#   1. 不打 /poll-messages（會 markDelivered 偷走 MCP 訊息）→ 直接讀 sqlite read-only
#   2. 節流 10 秒（避免 Read/Grep 等每 tool 觸發打爆 broker）
#   3. 水印 ~/.claude/.inbox_seen_<SESSION>：只 inject id > 水印的訊息
set -u

# locale: 強制 UTF-8
export LC_ALL=C.UTF-8
export LANG=C.UTF-8
export PYTHONIOENCODING=utf-8

[ -n "${ZELLIJ_SESSION_NAME:-}" ] || { echo '{}'; exit 0; }
[ "${CLAUDE_ZELLIJ_ROLE:-}" = "main" ] || { echo '{}'; exit 0; }

SESSION_TAG="${ZELLIJ_SESSION_NAME}"
NONCE_FILE="/c/Users/your-user/.claude/.team_session_nonce_${SESSION_TAG}"
SEEN_FILE="/c/Users/your-user/.claude/.inbox_seen_${SESSION_TAG}"
LAST_FILE="/c/Users/your-user/.claude/.inbox_lastrun_${SESSION_TAG}"
DB="/c/Users/your-user/.claude-peers.db"

NONCE=""
[ -f "$NONCE_FILE" ] && NONCE=$(cat "$NONCE_FILE" 2>/dev/null | tr -d '\r\n')
[ -z "$NONCE" ] && { echo '{}'; exit 0; }
[ -f "$DB" ] || { echo '{}'; exit 0; }

# 節流：10 秒內只跑一次
NOW=$(date +%s)
if [ -f "$LAST_FILE" ]; then
    LAST=$(cat "$LAST_FILE" 2>/dev/null || echo 0)
    if [ -n "$LAST" ] && [ $((NOW - LAST)) -lt 10 ]; then
        echo '{}'
        exit 0
    fi
fi
echo "$NOW" > "$LAST_FILE"

SEEN=$(cat "$SEEN_FILE" 2>/dev/null || echo 0)
[ -z "$SEEN" ] && SEEN=0

# 用 python sqlite3 read-only 讀新訊息（不 markDelivered，留給 MCP poll_messages）
CTX=$(python -c "
import sqlite3, sys, json
db_path = sys.argv[1]
nonce = sys.argv[2]
seen = int(sys.argv[3])
needle = '#' + nonce
try:
    conn = sqlite3.connect('file:%s?mode=ro' % db_path, uri=True, timeout=2)
    cur = conn.cursor()
    # 找主 Claude 的 peer_id
    main_id = None
    name_map = {}
    for pid, summary in cur.execute('SELECT id, summary FROM peers'):
        s = summary or ''
        if needle not in s: continue
        if 'Team Lead' in s:
            main_id = pid; name_map[pid] = 'MAIN'
        elif '隊員 ' in s:
            try: name_map[pid] = s.split('隊員 ',1)[1].split(' ',1)[0]
            except: name_map[pid] = pid[:6]
    if not main_id: sys.exit(0)
    rows = list(cur.execute(
        'SELECT id, from_id, text, sent_at FROM messages WHERE to_id=? AND id>? ORDER BY id',
        (main_id, seen)
    ))
    if not rows: sys.exit(0)
    max_id = max(r[0] for r in rows)
    lines = ['[Inbox] %d 則新訊息（不影響 MCP poll_messages 重新讀取完整內容）：' % len(rows)]
    for mid, fid, text, sent in rows:
        fname = name_map.get(fid, (fid or '?')[:6])
        snippet = (text or '').replace(chr(10), ' ')[:200]
        lines.append('  ← %s [%s]: %s' % (fname, (sent or '')[:19].replace('T',' '), snippet))
    print('__MAXID=%d' % max_id)
    print(chr(10).join(lines))
except Exception as e:
    sys.exit(0)
" "$DB" "$NONCE" "$SEEN" 2>/dev/null)

[ -z "$CTX" ] && { echo '{}'; exit 0; }

# 取出 __MAXID 寫水印
NEW_MAX=$(echo "$CTX" | head -1 | sed -n 's/^__MAXID=//p')
if [ -n "$NEW_MAX" ] && [ "$NEW_MAX" -gt "$SEEN" ]; then
    echo "$NEW_MAX" > "$SEEN_FILE"
fi
TEXT=$(echo "$CTX" | tail -n +2)
[ -z "$TEXT" ] && { echo '{}'; exit 0; }

python -c "import json,sys; print(json.dumps({'hookSpecificOutput':{'hookEventName':'PreToolUse','additionalContext':sys.argv[1]}}))" "$TEXT"
