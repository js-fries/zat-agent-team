#!/bin/bash
# zat_wake_stop.sh — Stop hook：在隊員「回合結束（將轉閒置）」的時機投遞收件箱訊息（Phase B3 喚醒）。
#
# 動機：window 後路 backend 無即時 push 通道，閒置隊員不會自輪詢（PreToolUse/UserPromptSubmit
# 事件驅動）。本 hook 在 Stop（隊員剛結束一個回合、即將閒置）時排空收件箱，若有未讀就用
# decision=block 把訊息當「續行理由」餵回 claude → claude 立即讀並回覆 = 在回合邊界投遞，
# 等同 zellij 的 write_chars push 時機。對 zellij 亦無害（backend-agnostic）。
#
# 🔒 安全鐵則（Stop hook 會對全 session 觸發，誤 block 會讓 session 永遠停不下來）：
#   1. 硬 gate：非 zat 隊員（無 CLAUDE_ZAT_AGENT / 無 session）→ 立即 exit 0，絕不 block。
#   2. stop_hook_active=true → exit 0（防無限續行迴圈）。
#   3. fail-open：任何錯誤/逾時/無訊息 → exit 0（允許正常停止）。只有「確實有未讀」才 block。
set -u
export LC_ALL=C.UTF-8 LANG=C.UTF-8 PYTHONIOENCODING=utf-8

INPUT=$(cat 2>/dev/null)

# 硬 gate（任一不符 → 放行）：必須是 zat 隊員身分
[ -n "${CLAUDE_ZAT_AGENT:-}" ] || { exit 0; }
SESS="${ZELLIJ_SESSION_NAME:-${ZAT_SESSION:-}}"
[ -n "$SESS" ] || { exit 0; }
ZAT=/c/Users/your-user/agent-team/zat/zat.py
[ -f "$ZAT" ] || { exit 0; }

# exit 讓路（2026-07-16）：使用者已下達離開指令（exit-mark 寫 flag、exit-execute 1s 後
# kill 本程序）時不得 block——block 續行的回覆會在半途被砍、訊息假送出。未讀留在收件箱
# （durable），resume/下次上線自然領取。使用者離開意圖 > 回合邊界投遞。
# 雙標記：.exit_pending（exit-execute 尚未跑）或 .exit_executing（它已跑、kill 倒數中；
# 帶 60s 新鮮度檢查防殘留標記造成喚醒永久靜默）。
# [claude code 2026-07-30] 標記改帶 session 後綴（跟 exit-mark/exit-execute 同步）：
# 只讓自己 session 的 exit 讓路；別團隊的 exit 不該讓本 session 靜默。
# 舊全域檔名一併認（相容過渡：舊 flag 若殘留仍讓路，不會誤 block）。
_ST="${ZELLIJ_SESSION_NAME:-${ZAT_SESSION:-no_session}}"
[ -f "/c/Users/your-user/.claude/.exit_pending_${_ST}" ] && exit 0
[ -f "/c/Users/your-user/.claude/.exit_pending" ] && exit 0
for _MK in "/c/Users/your-user/.claude/.exit_executing_${_ST}" "/c/Users/your-user/.claude/.exit_executing"; do
    if [ -f "$_MK" ] && [ -n "$(find "$_MK" -mmin -1 2>/dev/null)" ]; then exit 0; fi
done

# 同一程序處理防迴圈、未讀投遞及本機統計。用量提醒只在下次正常輪詢送出。
printf '%s' "$INPUT" | python -S "$ZAT" --session "$SESS" hook-poll --agent "$CLAUDE_ZAT_AGENT" --event Stop 2>/dev/null
exit 0
