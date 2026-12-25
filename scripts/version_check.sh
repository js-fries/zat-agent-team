#!/bin/bash
# version_check.sh — 背景非阻塞檢查 zellij 新版
# 每日至多一次（靠 cache timestamp），不阻塞啟動

# ZAT_ROOT：本 repo 根目錄（環境變數 ZAT_ROOT 可覆寫；否則以本腳本位置推導，不再寫死部署路徑）
ZAT_ROOT="${ZAT_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
CACHE=$HOME/.claude/.zellij_version_check
ZJ=$HOME/bin/zellij.exe
TODAY=$(date +%Y-%m-%d)

[ -f "$CACHE" ] && LAST=$(head -1 "$CACHE" 2>/dev/null) || LAST=""
[ "$LAST" = "$TODAY" ] && exit 0

CURRENT=$("$ZJ" --version 2>/dev/null | awk '{print $2}')
LATEST=$(curl -sS --max-time 5 https://api.github.com/repos/zellij-org/zellij/releases/latest 2>/dev/null | \
    python -c "import json,sys;
try: d=json.load(sys.stdin); print(d.get('tag_name','').lstrip('v'))
except: pass" 2>/dev/null)

echo "$TODAY" > "$CACHE"
[ -z "$LATEST" ] && exit 0
[ -z "$CURRENT" ] && exit 0

if [ "$CURRENT" != "$LATEST" ]; then
    echo -e "\033[33m[zellij update]\033[0m 目前 $CURRENT → 新版 $LATEST"
    echo "  更新指令：bash \"${ZAT_ROOT}/scripts/zellij_update.sh\""
fi
