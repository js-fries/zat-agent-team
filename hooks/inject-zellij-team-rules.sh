#!/bin/bash
# inject-zellij-team-rules.sh — 在 zellij session 內啟動時注入 Team 模式規則
# 讓主 Claude 主動避開原生 Agent/TeamCreate/Task，不會觸發 guard hook 的紅字 deny
[ -n "$ZELLIJ_SESSION_NAME" ] || exit 0
# 只對 MAIN pane 注入（wrapper 會 export CLAUDE_ZELLIJ_ROLE=main）
# 避免在隊員 pane / 使用者另開的 dev tab 也注入規則
[ "$CLAUDE_ZELLIJ_ROLE" = "main" ] || exit 0
# [claude code] 2026-06-02: 原生模式旗標。存在 → 不注入「禁用原生 Agent」規則
[ -f "$HOME/.claude/.zat_native_mode" ] && exit 0
# 下面 JSON 文字內的 $ZAT_ROOT 是給 MAIN 的指令範例：wrapper 已 export ZAT_ROOT，MAIN 的 shell 執行時會展開

cat <<'EOF'
{
  "hookSpecificOutput": {
    "hookEventName": "SessionStart",
    "additionalContext": "【zellij Team 模式規則】\n目前在 zellij session，若使用者要求 Team/Agent Team/多隊員分工：\n- 禁止呼叫 Agent / TeamCreate / Task tool（in-process subagent，不會切 pane）\n- 必須用 zat CLI：`python \"$ZAT_ROOT/zat/zat.py\" add-many <N>`（或 add <name>）開獨立 pane\n- 派工/溝通一律走 zat：`zat.py tell <name> <msg>`、`zat.py send --from MAIN --to <name> --msg <msg>`、讀畫面 `zat.py read <name>`\n- 禁用 claude-peers / claude_team.sh（已退役的 broker 路徑，隊員不會收到）\n- 結束用 `zat.py close-all`"
  }
}
EOF
