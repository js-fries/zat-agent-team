#!/bin/bash
# team_state_save.sh / restore — exit 時把當前 team 列表寫快照，啟動時讀
# state file: ~/.claude/team_state_<SESSION_TAG>.json
# 內容: [{name, peer_id, summary, last_seen}]
set -u
ACTION="${1:?save|restore}"
SESSION_TAG="${ZELLIJ_SESSION_NAME:-no_session}"
STATE="/c/Users/your-user/.claude/team_state_${SESSION_TAG}.json"
NONCE_FILE="/c/Users/your-user/.claude/.team_session_nonce_${SESSION_TAG}"

case "$ACTION" in
save)
    NONCE=$(cat "$NONCE_FILE" 2>/dev/null | tr -d '\r\n')
    [ -z "$NONCE" ] && exit 0
    # 寫入 tmp 檔，只在內容非空/非 [] 才覆寫原 STATE（避免 broker 短暫無回應時清掉有效快照）
    TMP="${STATE}.tmp.$$"
    curl -s --max-time 2 -X POST http://localhost:7899/list-peers \
        -H 'content-type: application/json' -d '{"scope":"machine"}' 2>/dev/null | python -c "
import json, sys
nonce = sys.argv[1]
needle = '#' + nonce
try: data = json.load(sys.stdin)
except: sys.exit(0)
out = []
for p in data:
    s = p.get('summary') or ''
    if needle not in s: continue
    name = 'MAIN' if 'Team Lead' in s else (s.split('隊員 ',1)[1].split(' ',1)[0] if '隊員 ' in s else '?')
    out.append({'name': name, 'peer_id': p.get('id'), 'summary': s, 'last_seen': p.get('last_seen')})
print(json.dumps(out, ensure_ascii=False))
" "$NONCE" > "$TMP" 2>/dev/null || true
    if [ -s "$TMP" ] && [ "$(cat "$TMP")" != "[]" ]; then
        mv -f "$TMP" "$STATE"
    else
        rm -f "$TMP"
    fi
    ;;
restore)
    [ -f "$STATE" ] || exit 0
    cat "$STATE"
    ;;
*)
    echo "usage: $0 save|restore" >&2; exit 1
    ;;
esac
