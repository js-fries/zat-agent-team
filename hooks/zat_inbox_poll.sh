#!/bin/bash
# zat_inbox_poll.sh — C+ 訊息匯流排輪詢 hook（PreToolUse + UserPromptSubmit）
# 每個 zat 隊員/隊長自動排空自己的收件箱，把新訊息注入 LLM context。
#
# 啟用條件（三者皆需）：在 zellij session 內 + 環境有 CLAUDE_ZAT_AGENT（zat 啟動時 export）。
# 其他 session（含日行任務、本對話）CLAUDE_ZAT_AGENT 未設 → 立即放行不干擾。
#
# 節流：每 agent 5 秒內只跑一次（避免每個 tool call 都打、燒 token — agy 紅隊警告）。
set -u
export LC_ALL=C.UTF-8 LANG=C.UTF-8 PYTHONIOENCODING=utf-8

# 團隊身分閘：必須有 CLAUDE_ZAT_AGENT；session 來源 = zellij 模式 ZELLIJ_SESSION_NAME，
# 或 window 後路模式 ZAT_SESSION（teamops spawn 腳本 export）。兩者皆無 → 非團隊 session，放行。
[ -n "${CLAUDE_ZAT_AGENT:-}" ] || { echo '{}'; exit 0; }
SESS="${ZELLIJ_SESSION_NAME:-${ZAT_SESSION:-}}"
[ -n "$SESS" ] || { echo '{}'; exit 0; }

ZAT="${ZAT_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}/zat/zat.py"
[ -f "$ZAT" ] || { echo '{}'; exit 0; }

AGENT="$CLAUDE_ZAT_AGENT"
LAST="$HOME/.claude/.zat_poll_last_${SESS}_${AGENT}"

# 讀 hook 事件名（回傳的 hookEventName 必須對應）
# [claude code 2026-09-30] 事件名改用 bash regex 取，不再為這一步起 python（高負載時冷啟動要數秒）
INPUT=$(cat)
if [[ "$AGENT" == MAIN && "$INPUT" == *UserPromptSubmit* && ( "$INPUT" == *自動模式* || "$INPUT" == *強制裁決* ) ]]; then
    AUTO=$(printf '%s' "$INPUT" | python -S "${ZAT%/*}/auto_prompt.py")
    if [[ -n "$AUTO" ]]; then printf '%s\n' "$AUTO"; exit 0; fi
fi
EVENT="PreToolUse"
if [[ $INPUT =~ \"hook_event_name\"[[:space:]]*:[[:space:]]*\"([A-Za-z]+)\" ]]; then
    EVENT="${BASH_REMATCH[1]}"
fi

# 節流 5 秒
NOW=$(date +%s)
if [ -f "$LAST" ]; then
    PREV=$(cat "$LAST" 2>/dev/null || echo 0)
    if [ -n "$PREV" ] && [ $((NOW - PREV)) -lt 5 ]; then echo '{}'; exit 0; fi
fi
echo "$NOW" > "$LAST"

# [claude code 2026-09-30] 排空收件箱＋(MAIN)ctx-watch＋包 JSON 合併成一支 python（zat hook-poll）。
# 舊版起 2~3 支 python，高負載時各要數秒，撞 PreToolUse 8s／UserPromptSubmit 10s 印紅字。
# -S：zat 只用標準庫，跳過 site-packages 掃描（editable finder 等約 0.25s，高負載時更多）。
# ctx-watch 語意不變：隊長專用、到期(預設 30 分)才有輸出、任何錯誤 fail-open。
OUT=$(python -S "$ZAT" --session "$SESS" hook-poll --agent "$AGENT" --event "$EVENT" 2>/dev/null)
[ -n "$OUT" ] && printf '%s\n' "$OUT" || echo '{}'
