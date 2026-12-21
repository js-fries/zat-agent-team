#!/bin/bash
# install_shims.sh — 在 .claude/ 建立 shim 檔，轉發到 agent-team/
# 每個 shim 一行 exec，確保 settings.json hook 路徑照舊可用

set -e
CLAUDE_SCRIPTS=/c/Users/your-user/.claude/scripts
CLAUDE_HOOKS=/c/Users/your-user/.claude/hooks
TEAM=/c/Users/your-user/agent-team

mkdir -p "$CLAUDE_SCRIPTS" "$CLAUDE_HOOKS"

# 映射：source(.claude 位置) → target(agent-team 位置)
declare -A MAP=(
    ["$CLAUDE_SCRIPTS/claude_main_wrapper.sh"]="$TEAM/scripts/claude_main_wrapper.sh"
    ["$CLAUDE_SCRIPTS/claude_team.sh"]="$TEAM/scripts/claude_team.sh"
    ["$CLAUDE_SCRIPTS/exit-mark.sh"]="$TEAM/hooks/exit-mark.sh"
    ["$CLAUDE_SCRIPTS/exit-execute.sh"]="$TEAM/hooks/exit-execute.sh"
    ["$CLAUDE_SCRIPTS/guard-team-mode.sh"]="$TEAM/hooks/guard-team-mode.sh"
    ["$CLAUDE_SCRIPTS/inject-zellij-team-rules.sh"]="$TEAM/hooks/inject-zellij-team-rules.sh"
    ["$CLAUDE_SCRIPTS/reset-claude-team.sh"]="$TEAM/hooks/reset-claude-team.sh"
    ["$CLAUDE_HOOKS/team_ack_wait.sh"]="$TEAM/hooks/team_ack_wait.sh"
)

for src in "${!MAP[@]}"; do
    tgt="${MAP[$src]}"
    [ -f "$tgt" ] || { echo "缺少目標: $tgt"; continue; }
    cat > "$src" <<EOF
#!/bin/bash
# SHIM → $tgt
exec bash "$tgt" "\$@"
EOF
    chmod +x "$src"
    echo "  shim: $(basename "$src") → ${tgt#/c/Users/your-user/}"
done

echo "shim 安裝完成。settings.json 無需改動。"
