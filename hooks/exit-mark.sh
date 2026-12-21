#!/bin/bash
# exit-mark.sh — UserPromptSubmit hook
# 在 zellij MAIN pane 偵測使用者輸入離開指令 → 寫 flag。Stop hook 會讀此 flag 收尾。
# 接受多種離開語法：exit / quit / /exit / /quit / bye（大小寫不限、容忍前後空白）
[ -n "$ZELLIJ_SESSION_NAME" ] || exit 0
[ "$CLAUDE_ZELLIJ_ROLE" = "main" ] || exit 0

INPUT=$(cat)
PROMPT=$(echo "$INPUT" | python -c "import json,sys; d=json.load(sys.stdin); print(d.get('prompt','').strip().lower())" 2>/dev/null)

# [claude code 2026-07-30] flag 改帶 session 後綴（原為全域單檔 .exit_pending）。
# 根因：同時開兩個團隊時，A 團隊打 exit 寫下全域 flag，B 團隊的 MAIN 只要結束任一回合、
# Stop hook 讀到同一個 flag 就會 kill 掉自己 → 誤殺別團隊；且 wrapper 開機 `rm -f` 全域 flag
# 也會清掉別人正在收尾的 flag。與 nonce/log 檔一致改為 session-scoped。
SESSION_TAG="${ZELLIJ_SESSION_NAME:-no_session}"

case "$PROMPT" in
    exit|quit|/exit|/quit|bye|/bye)
        touch "/c/Users/your-user/.claude/.exit_pending_${SESSION_TAG}"
        ;;
esac
exit 0
