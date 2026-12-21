#!/bin/bash
# broker_health.sh — 背景常駐，每分鐘檢查 broker，掛了自動拉起
# 由 main_wrapper 啟動時 nohup 起來
set -u
SESSION_TAG="${ZELLIJ_SESSION_NAME:-no_session}"
LOG="/c/Users/your-user/.claude/.broker_health_${SESSION_TAG}.log"

_log() { echo "[$(date +%H:%M:%S)] $*" >> "$LOG"; }

# 日誌輪轉：>5MB 截留末 1MB
_rotate_log() {
    local sz
    sz=$(stat -c%s "$LOG" 2>/dev/null || echo 0)
    if [ "$sz" -gt 5242880 ]; then
        tail -c 1048576 "$LOG" > "${LOG}.tmp" 2>/dev/null && mv -f "${LOG}.tmp" "$LOG"
    fi
}

while :; do
    _rotate_log
    code=$(curl -s --max-time 2 -o /dev/null -w '%{http_code}' http://localhost:7899/health 2>/dev/null)
    if [ "$code" != "200" ]; then
        _log "broker down (http=${code:-none})，嘗試自動拉起"
        # 用 bun 直接拉 broker（MCP 端會 lazy 拉，這裡是補刀）
        if command -v bun >/dev/null 2>&1 && [ -f /c/Users/your-user/claude-peers-mcp/broker.ts ]; then
            nohup bun /c/Users/your-user/claude-peers-mcp/broker.ts >/dev/null 2>&1 &
            disown
            _log "spawn bun broker.ts pid=$!"
        fi
    fi
    sleep 60
done
