#!/bin/bash
# smoke-test.sh — 驗證 zellij 與 Agent Team 套件相容性
# 回傳 0 = 通過，非 0 = 失敗（更新流程用此判斷是否回滾）

# ZAT_ROOT：本 repo 根目錄（環境變數 ZAT_ROOT 可覆寫；否則以本腳本位置推導，不再寫死部署路徑）
ZAT_ROOT="${ZAT_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
ZJ="${ZJ:-$HOME/bin/zellij.exe}"
# layout 本體隨 repo 出貨於 layouts/claude-solo.kdl，實際安裝於 zellij 的 LAYOUT DIR
# （~/.config/zellij/layouts），launcher 以 `--default-layout claude-solo` 由此解析。
LAYOUT=$HOME/.config/zellij/layouts/claude-solo.kdl
TEST_SESSION="agent-team-smoke-$$"
FAILED=0

log_ok()   { echo -e "  \033[32m✓\033[0m $1"; }
log_fail() { echo -e "  \033[31m✗\033[0m $1"; FAILED=$((FAILED+1)); }

echo "=== Agent Team smoke test ==="

# 1. Binary 執行
VER=$("$ZJ" --version 2>/dev/null | awk '{print $2}')
[ -n "$VER" ] && log_ok "zellij binary OK ($VER)" || log_fail "zellij --version 失敗"

# 2. setup --check（config 合法性）
"$ZJ" setup --check >/dev/null 2>&1 && log_ok "setup --check 通過" || log_fail "setup --check 失敗"

# 3. layout 檔存在
[ -f "$LAYOUT" ] && log_ok "layout 檔存在" || log_fail "layout 檔缺失: $LAYOUT"

# 4. action 子指令存在性（help 輸出含關鍵詞）
HELP=$("$ZJ" action --help 2>&1)
# 注意：focus-pane 在 0.44 已不存在（claude_team.sh 用 || true 吃錯，屬已知無害失效）
for cmd in new-pane list-panes write write-chars rename-pane close-pane; do
    echo "$HELP" | grep -qE "^\s+$cmd" && log_ok "action $cmd 可用" || log_fail "action $cmd 失效"
done

# 5. list-sessions（top-level 指令）。注意：無 active session 時 zellij 回 exit 1
#    並印「No active zellij sessions found」——屬正常，故以輸出內容判斷而非 exit code。
LS_OUT=$("$ZJ" list-sessions 2>&1)
echo "$LS_OUT" | grep -qiE "No active|Created|EXITED" \
    && log_ok "list-sessions 可用" \
    || log_fail "list-sessions 失敗: $LS_OUT"

# 6. 套件腳本語法
for f in "${ZAT_ROOT}"/scripts/*.sh "${ZAT_ROOT}"/hooks/*.sh "${ZAT_ROOT}"/lib/*.sh; do
    [ -f "$f" ] || continue
    bash -n "$f" 2>/dev/null && log_ok "bash -n $(basename "$f")" || log_fail "語法錯誤: $f"
done

echo "==="
[ "$FAILED" -eq 0 ] && echo -e "\033[32m全部通過\033[0m" || echo -e "\033[31m失敗 $FAILED 項\033[0m"
exit $FAILED
