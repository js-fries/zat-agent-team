#!/bin/bash
# guard-team-mode.sh — zellij Team 模式下封鎖 CC 原生 Agent/TeamCreate
# 只在 zellij session 內 + Team 模式啟用時才擋；一般 PS 裡用原生 Agent 不干預
set -e
[ -n "$ZELLIJ_SESSION_NAME" ] || exit 0  # 不在 zellij → 走原生，放行
# [claude code] 2026-06-02: 原生模式旗標。存在 → 放行原生 Agent/TeamCreate/Task
[ -f "/c/Users/your-user/.claude/.zat_native_mode" ] && exit 0
# 在 zellij 內 + 無原生旗標 → 擋原生 Agent/TeamCreate/Task，強迫走 zat CLI

cat <<'EOF'
{
  "hookSpecificOutput": {
    "hookEventName": "PreToolUse",
    "permissionDecision": "deny",
    "permissionDecisionReason": "[ZAT] 隊員不能派子代理，也不要自行 zat add 新隊員。請自己完成；工作量太大時用 zat send 請 MAIN 分派。"
  }
}
EOF
