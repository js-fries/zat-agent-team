#!/bin/bash
# update_zellij_bg.sh — 非互動背景更新（給 Dashboard「更新 Zellij」按鈕用）。
# 無 TTY 不能 read，故：偵測到執行中 session → 直接中止並回報（覆寫會失敗）；
# 否則自動確認執行 zellij_update.sh --yes（備份/smoke/回滾都在那）。
# 機器可讀狀態行 ZJSTATUS 由 Dashboard 解析。
# ZAT_ROOT：本 repo 根目錄（環境變數 ZAT_ROOT 可覆寫；否則以本腳本位置推導，不再寫死部署路徑）
ZAT_ROOT="${ZAT_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
ZJ=$HOME/bin/zellij.exe
UPDATER=${ZAT_ROOT}/scripts/zellij_update.sh

echo "[$(date '+%Y-%m-%d %H:%M:%S')] Zellij 背景更新開始"

[ -x "$ZJ" ] || { echo "找不到 zellij.exe：$ZJ"; echo "ZJSTATUS failed no_binary"; exit 1; }
[ -f "$UPDATER" ] || { echo "找不到更新腳本：$UPDATER"; echo "ZJSTATUS failed no_updater"; exit 1; }

active=$("$ZJ" list-sessions 2>/dev/null | grep -vi EXITED | grep -c .)
if [ "${active:-0}" -gt 0 ]; then
    echo "偵測到 ${active} 個執行中的 zellij session："
    "$ZJ" list-sessions 2>/dev/null
    echo "Windows 下執行中的 zellij 會鎖住 zellij.exe，無法覆寫更新。"
    echo "請先關閉所有 session（含 Claude Team）後再按一次更新。"
    echo "ZJSTATUS aborted session_running"
    exit 2
fi

bash "$UPDATER" --yes
