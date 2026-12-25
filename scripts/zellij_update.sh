#!/bin/bash
# zellij_update.sh — 手動更新 zellij，含備份、smoke test、自動回滾
# 設計原則：使用者明確執行才動作（紅燈閘門）；smoke test 失敗自動回滾

set -e
ZJ=$HOME/bin/zellij.exe
# ZAT_ROOT：本 repo 根目錄（環境變數 ZAT_ROOT 可覆寫；否則以本腳本位置推導，不再寫死部署路徑）
ZAT_ROOT="${ZAT_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
BACKUP_DIR=${ZAT_ROOT}/.backup
SMOKE=${ZAT_ROOT}/smoke-test.sh

# --yes/-y：自動確認（給 Dashboard 背景更新用，無 TTY 不能互動 read）
ASSUME_YES=0
for a in "$@"; do
    case "$a" in --yes|-y) ASSUME_YES=1 ;; esac
done

mkdir -p "$BACKUP_DIR"

CURRENT=$("$ZJ" --version 2>/dev/null | awk '{print $2}')
echo "目前 zellij: $CURRENT"

# 1. 查最新版
echo "查 GitHub 最新版..."
LATEST_JSON=$(curl -sS --max-time 10 https://api.github.com/repos/zellij-org/zellij/releases/latest)
LATEST=$(echo "$LATEST_JSON" | python -c "import json,sys; print(json.load(sys.stdin)['tag_name'].lstrip('v'))")
echo "最新版: $LATEST"
echo "ZJVER current=$CURRENT latest=$LATEST"

if [ "$CURRENT" = "$LATEST" ]; then
    echo "已是最新版，無需更新。"
    echo "ZJSTATUS uptodate"
    exit 0
fi

# 2. 找 Windows x86_64 asset
ASSET_URL=$(echo "$LATEST_JSON" | python -c "
import json, sys
d = json.load(sys.stdin)
for a in d.get('assets', []):
    n = a.get('name', '').lower()
    if 'x86_64' in n and ('windows' in n or 'pc-windows' in n) and n.endswith(('.zip', '.tar.gz')):
        print(a['browser_download_url']); break
")
if [ -z "$ASSET_URL" ]; then
    echo "找不到 Windows x86_64 asset，請手動下載：https://github.com/zellij-org/zellij/releases/latest"
    exit 1
fi
echo "下載: $ASSET_URL"

# 3. 確認
if [ "$ASSUME_YES" = "1" ]; then
    echo "確認更新 $CURRENT → $LATEST（--yes 自動確認）"
else
    read -p "確認更新 $CURRENT → $LATEST？[y/N] " ans
    [ "$ans" != "y" ] && [ "$ans" != "Y" ] && { echo "取消"; echo "ZJSTATUS cancelled"; exit 0; }
fi

# 4. 備份
TS=$(date +%Y%m%d_%H%M%S)
BAK="$BACKUP_DIR/zellij_${CURRENT}_${TS}.exe"
cp "$ZJ" "$BAK"
echo "備份: $BAK"

# 5. 下載解壓到暫存
TMPDIR=$(mktemp -d)
trap "rm -rf $TMPDIR" EXIT
cd "$TMPDIR"

FNAME=$(basename "$ASSET_URL")
curl -sSL --max-time 120 -o "$FNAME" "$ASSET_URL"

case "$FNAME" in
    *.zip)    unzip -q "$FNAME" ;;
    *.tar.gz) tar xzf "$FNAME" ;;
esac

NEW_EXE=$(find . -name "zellij.exe" -type f | head -1)
[ -z "$NEW_EXE" ] && { echo "解壓後找不到 zellij.exe"; exit 1; }

# 6. 原子替換
cp "$NEW_EXE" "$ZJ"
NEW_VER=$("$ZJ" --version 2>/dev/null | awk '{print $2}')
echo "已安裝: $NEW_VER"

# 7. Smoke test
echo ""
echo "執行 smoke test..."
if bash "$SMOKE"; then
    echo ""
    echo -e "\033[32m更新成功\033[0m: $CURRENT → $NEW_VER"
    echo "ZJSTATUS success $CURRENT -> $NEW_VER"
    # 更新 VERSION
    sed -i "s/^zellij_verified=.*/zellij_verified=$NEW_VER/" "${ZAT_ROOT}/VERSION"
    sed -i "s/^last_verified_date=.*/last_verified_date=$(date +%Y-%m-%d)/" "${ZAT_ROOT}/VERSION"
else
    echo ""
    echo -e "\033[31mSmoke test 失敗，自動回滾\033[0m"
    cp "$BAK" "$ZJ"
    echo "已還原到 $CURRENT"
    echo "ZJSTATUS failed rollback $CURRENT"
    exit 1
fi
