#!/bin/bash
# exit-execute.sh — Stop hook
# flag 存在 → 主 Claude 已印完 sessionId 等收尾訊息 → kill 主 claude CLI
# → wrapper (claude_main_wrapper.sh) 的 zellij kill-session 接手 → 整個 zellij session 關閉
# [claude code 2026-07-30] flag/mark 改帶 session 後綴（原為全域單檔）：全域檔會讓
# A 團隊的 exit 觸發 B 團隊 MAIN 自殺（見 exit-mark.sh 同日註解）。只認自己這個 session 的旗標。
SESSION_TAG="${ZELLIJ_SESSION_NAME:-no_session}"
FLAG="/c/Users/your-user/.claude/.exit_pending_${SESSION_TAG}"
MARK="/c/Users/your-user/.claude/.exit_executing_${SESSION_TAG}"
[ -f "$FLAG" ] || exit 0
# 先落短命標記再刪 flag（2026-07-16）：Stop hooks 執行順序不保證，zat_wake_stop 靠
# 「flag 或 標記」判斷 exit 進行中而讓路（不 block）——先 touch 再 rm 封死時序窗。
touch "$MARK"
rm -f "$FLAG"

# $PPID = Stop hook 的父進程 = 主 claude CLI
# 延遲 0.5s 讓 Stop hook 正常返回，避免 kill 在 hook 未結束時發生
(sleep 1.0 && kill "$PPID" 2>/dev/null; sleep 5; rm -f "$MARK" 2>/dev/null) &
disown
exit 0
