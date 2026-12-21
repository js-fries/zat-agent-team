#!/bin/bash
# team_log_tail.sh — broker DB → ~/.claude/team_logs/<SESSION>/<date>.jsonl
# 由 main_wrapper 啟動時 nohup 起來，trap pkill 收尾
# 修正：sqlite3 CLI 在 Windows git-bash 不一定有 → 改純 python sqlite3
set -u
SESSION_TAG="${ZELLIJ_SESSION_NAME:-no_session}"
LOG_DIR="/c/Users/your-user/.claude/team_logs/${SESSION_TAG}"
DB="/c/Users/your-user/.claude-peers.db"
STATE_FILE="${LOG_DIR}/.last_msg_id"
mkdir -p "$LOG_DIR"
[ -s "$STATE_FILE" ] || echo 0 > "$STATE_FILE"
echo $$ > "${LOG_DIR}/.tail.pid"

while :; do
    if [ ! -f "$DB" ]; then sleep 5; continue; fi
    last=$(cat "$STATE_FILE" 2>/dev/null || echo 0)
    [ -z "$last" ] && last=0
    today=$(date +%Y%m%d)
    out="${LOG_DIR}/${today}.jsonl"
    new_last=$(python -c "
import sqlite3, sys, json, time
db, last_id, out_path = sys.argv[1], int(sys.argv[2]), sys.argv[3]
rows = None
for attempt in range(3):
    try:
        conn = sqlite3.connect('file:%s?mode=ro' % db, uri=True, timeout=5)
        cur = conn.cursor()
        rows = list(cur.execute(
            'SELECT id, from_id, to_id, text, sent_at FROM messages WHERE id>? ORDER BY id',
            (last_id,)
        ))
        conn.close()
        break
    except sqlite3.OperationalError:
        if attempt < 2: time.sleep(1)
        else: print(last_id); sys.exit(0)
    except Exception:
        print(last_id); sys.exit(0)
if not rows:
    print(last_id); sys.exit(0)
with open(out_path, 'a', encoding='utf-8') as f:
    for r in rows:
        f.write(json.dumps({'id':r[0],'from_id':r[1],'to_id':r[2],'text':r[3],'sent_at':r[4]}, ensure_ascii=False) + chr(10))
print(rows[-1][0])
" "$DB" "$last" "$out" 2>/dev/null)
    if [ -n "$new_last" ] && [ "$new_last" -gt "$last" ]; then
        echo "$new_last" > "$STATE_FILE"
    fi
    sleep 5
done
