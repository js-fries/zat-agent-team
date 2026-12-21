#!/bin/bash
# reset-claude-team.sh — auto cleanup, session-scoped
#
# 模式：
#   (無參數)      互動式核武級全清：殺所有 zellij/claude CLI/broker
#   --auto-pre    啟動前清掃：殺真孤兒（不屬於任何活著 session）的隊員/隊長 CLI + 殭屍 watchdog
#   --auto-post   收尾清掃：只殺本 session 殘留隊員 CLI + 本 session watchdog
#   --hard        非互動全清（含 broker、所有 zellij）
#
# 安全：絕不殺其他活著 zellij session 的隊員/watchdog（用 active nonce 集合過濾）

MODE="${1:-interactive}"
BROKER=http://localhost:7899
SELF_PID=$$
SESSION_TAG="${ZELLIJ_SESSION_NAME:-no_session}"
NONCE_DIR=/c/Users/your-user/.claude

# 收集所有「目前活著的 session 對應的 nonce」集合
# - scan .team_session_nonce_<session> 檔
# - 過濾條件：對應的 zellij session 仍在 list-sessions 中（用 EXITED 標記排除）
_active_nonces() {
    local zj=/c/Users/your-user/bin/zellij.exe
    # 用 --no-formatting，過濾掉 (EXITED ...) 的死 session
    local sessions
    sessions=$("$zj" list-sessions -n 2>/dev/null | grep -v '(EXITED' | awk '{print $1}' | grep -v '^$' || true)
    for f in "$NONCE_DIR"/.team_session_nonce_*; do
        [ -f "$f" ] || continue
        local stag="${f##*.team_session_nonce_}"
        if [ "$stag" = "no_session" ] || echo "$sessions" | grep -qFx "$stag"; then
            cat "$f" 2>/dev/null | tr -d '\r\n'
            echo
        fi
    done
}

# 殺「nonce 不在 active 集合」的隊員/隊長 CLI
_orphan_pids() {
    local active
    active=$(_active_nonces | grep -v '^$' | sort -u)
    curl -s --max-time 2 -X POST "$BROKER/list-peers" -H 'content-type: application/json' -d '{"scope":"machine"}' 2>/dev/null | python -c "
import json, sys, re
active = set(l for l in sys.argv[1].split('\n') if l)
try: data = json.load(sys.stdin)
except: sys.exit(0)
nonce_re = re.compile(r'#(\d{8}_\d{6}_\d+)')
for p in data:
    s = p.get('summary') or ''
    pid = p.get('pid')
    if not pid: continue
    is_team = ('隊員' in s or 'teammate' in s.lower() or 'Team Lead' in s)
    if not is_team: continue
    m = nonce_re.search(s)
    if not m or m.group(1) not in active:
        print(pid)
" "$active" 2>/dev/null
}

# 殺本 session 的隊員 CLI（用 nonce 精準匹配）
_my_session_teammate_pids() {
    local nonce
    nonce=$(cat "$NONCE_DIR/.team_session_nonce_${SESSION_TAG}" 2>/dev/null | tr -d '\r\n')
    [ -z "$nonce" ] && return
    curl -s --max-time 2 -X POST "$BROKER/list-peers" -H 'content-type: application/json' -d '{"scope":"machine"}' 2>/dev/null | python -c "
import json, sys
nonce = sys.argv[1]
needle = '#' + nonce
try: data = json.load(sys.stdin)
except: sys.exit(0)
for p in data:
    s = p.get('summary') or ''
    pid = p.get('pid')
    if pid and needle in s and ('隊員' in s or 'teammate' in s.lower()):
        print(pid)
" "$nonce" 2>/dev/null
}

_kill() {
    [ -z "$1" ] && return
    [ "$1" = "$SELF_PID" ] && return
    pwsh -NoLogo -NoProfile -Command "Stop-Process -Id $1 -Force -ErrorAction SilentlyContinue" 2>/dev/null || kill -9 "$1" 2>/dev/null || true
}

# 殺殭屍 watchdog：啟動超過 35 分鐘的（watchdog MAX_RUNTIME=30min，仍活著代表殭屍）
# 不靠 SESSION_TAG 過濾（cmdline 拿不到），純看年齡 — 任何活過 MAX_RUNTIME 的都該殺
_kill_orphan_watchdogs() {
    pwsh -NoLogo -NoProfile -Command "
Get-CimInstance Win32_Process -Filter \"Name='bash.exe'\" |
  Where-Object { \$_.CommandLine -match 'pane_enter_watchdog' } |
  ForEach-Object {
    \$p = Get-Process -Id \$_.ProcessId -ErrorAction SilentlyContinue
    if (\$p) {
      \$age = ((Get-Date) - \$p.StartTime).TotalSeconds
      if (\$age -gt 2100) {
        Stop-Process -Id \$_.ProcessId -Force -ErrorAction SilentlyContinue
      }
    }
  }
" 2>/dev/null || true
}

# 殺本 session 的 watchdog（精準）
_kill_my_watchdog() {
    pwsh -NoLogo -NoProfile -Command "
Get-CimInstance Win32_Process -Filter \"Name='bash.exe'\" |
  Where-Object { \$_.CommandLine -match 'pane_enter_watchdog' } |
  ForEach-Object {
    # 取進程環境變數中的 ZELLIJ_SESSION_NAME
    \$envs = (Get-Process -Id \$_.ProcessId -ErrorAction SilentlyContinue).StartInfo.EnvironmentVariables
    # WMI 讀環境變數困難，改用 Win32_Process Environment（需特殊權限）— 跳過直接全殺
    Stop-Process -Id \$_.ProcessId -Force -ErrorAction SilentlyContinue
  }" 2>/dev/null || true
}

_clean_stale_files() {
    # 清過期 nonce/flag/log（超過 60 分鐘沒動 = 沒人用）
    find "$NONCE_DIR" -maxdepth 1 -name '.team_session_nonce_*' -mmin +60 -delete 2>/dev/null || true
    # [claude code 2026-07-30] exit flag 已改 session-scoped（.exit_pending_<session>）→
    # 這裡的 glob 必須跟上，否則新命名的殘留旗標永遠不會被清（下次同名 session 開起來會被
    # 誤判成「使用者要離開」）。舊全域檔名一併保留清理。
    find "$NONCE_DIR" -maxdepth 1 -name '.exit_pending*' -mmin +60 -delete 2>/dev/null || true
    find "$NONCE_DIR" -maxdepth 1 -name '.exit_executing*' -mmin +60 -delete 2>/dev/null || true
    find "$NONCE_DIR" -maxdepth 1 -name '.team_active' -mmin +60 -delete 2>/dev/null || true
    # log 檔對應 session 已不存在 → 刪
    local zj=/c/Users/your-user/bin/zellij.exe
    local sessions
    sessions=$("$zj" list-sessions -n 2>/dev/null | grep -v '(EXITED' | awk '{print $1}' | grep -v '^$' || true)
    for f in "$NONCE_DIR"/.pane_enter_watchdog_*.log; do
        [ -f "$f" ] || continue
        local stag="${f##*.pane_enter_watchdog_}"
        stag="${stag%.log}"
        if ! echo "$sessions" | grep -qFx "$stag"; then
            # 對應 session 不在了，且檔案超過 1 小時沒動才刪
            find "$f" -mmin +60 -delete 2>/dev/null || true
        fi
    done
    # 截斷過大的 log
    for f in "$NONCE_DIR"/.pane_enter_watchdog_*.log; do
        [ -f "$f" ] || continue
        local sz=$(stat -c%s "$f" 2>/dev/null || echo 0)
        if [ "$sz" -gt 5242880 ]; then
            tail -c 1048576 "$f" > "${f}.tmp" && mv "${f}.tmp" "$f"
        fi
    done
}

case "$MODE" in
--auto-pre)
    # 啟動前清掃：只殺真孤兒（不屬於任何活著 session）
    k=0
    for p in $(_orphan_pids); do _kill "$p"; k=$((k+1)); done
    # 殺殭屍 watchdog（超過 35 分鐘的，已超過 MAX_RUNTIME）
    _kill_orphan_watchdogs
    _clean_stale_files
    echo "auto-pre: killed $k orphan CLIs (session=$SESSION_TAG)"
    exit 0
    ;;
--auto-post)
    # 收尾：只殺本 session 的東西
    k=0
    for p in $(_my_session_teammate_pids); do _kill "$p"; k=$((k+1)); done
    # 本 session watchdog 已由 main_wrapper trap 用 SESSION_TAG match 殺過，這裡跳過避免誤殺其他 session
    rm -f "$NONCE_DIR/.team_session_nonce_${SESSION_TAG}" 2>/dev/null
    # [claude code 2026-07-30] **不再於收尾刪 watchdog log**：它是這支常駐機制唯一的健康訊號，
    # 收隊即刪＝事後永遠無法判斷 watchdog 到底有沒有跑（2026-07-30 查事故時就卡在這點）。
    # 保留不會長期堆積：_clean_stale_files 會在「對應 session 已不存在且檔案 >60 分鐘沒動」時刪，
    # 超過 5 MB 也會被截斷。留一小時的事後查驗窗口。
    # original: rm -f "$NONCE_DIR/.pane_enter_watchdog_${SESSION_TAG}.log" 2>/dev/null
    rm -f "$NONCE_DIR/.inbox_seen_${SESSION_TAG}" "$NONCE_DIR/.inbox_lastrun_${SESSION_TAG}" 2>/dev/null
    rm -f "$NONCE_DIR/.hb_lastrun_${SESSION_TAG}_"* 2>/dev/null
    rm -f "$NONCE_DIR/.broker_health_${SESSION_TAG}.log" 2>/dev/null
    echo "auto-post: killed $k teammates of session=$SESSION_TAG"
    exit 0
    ;;
--hard)
    /c/Users/your-user/bin/zellij.exe kill-all-sessions -y 2>/dev/null || true
    pkill -f "claude-peers-mcp" 2>/dev/null || true
    pwsh -NoLogo -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='node.exe'\" | Where-Object { \$_.CommandLine -match 'anthropic-ai.claude-code.*cli\.js' } | ForEach-Object { Stop-Process -Id \$_.ProcessId -Force -ErrorAction SilentlyContinue }" 2>/dev/null || true
    pwsh -NoLogo -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='bash.exe'\" | Where-Object { \$_.CommandLine -match 'pane_enter_watchdog' } | ForEach-Object { Stop-Process -Id \$_.ProcessId -Force -ErrorAction SilentlyContinue }" 2>/dev/null || true
    rm -f "$NONCE_DIR"/.exit_pending* "$NONCE_DIR"/.exit_executing* "$NONCE_DIR"/.team_active "$NONCE_DIR"/.team_session_nonce_* "$NONCE_DIR"/.pane_enter_watchdog_*.log "$NONCE_DIR"/.inbox_seen_* "$NONCE_DIR"/.inbox_lastrun_* "$NONCE_DIR"/.hb_lastrun_* "$NONCE_DIR"/.broker_health_*.log
    find "$NONCE_DIR" -maxdepth 1 -name 'team_state_*.json' -mmin +1440 -delete 2>/dev/null || true
    echo "hard reset done"
    ;;
*)
    echo "[1/5] kill all zellij..."
    /c/Users/your-user/bin/zellij.exe kill-all-sessions -y 2>/dev/null || true
    echo "[2/5] kill broker..."
    pkill -f "claude-peers-mcp" 2>/dev/null || true
    echo "[3/5] kill all claude CLIs..."
    pwsh -NoLogo -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='node.exe'\" | Where-Object { \$_.CommandLine -match 'anthropic-ai.claude-code.*cli\.js' } | ForEach-Object { Stop-Process -Id \$_.ProcessId -Force -ErrorAction SilentlyContinue }" 2>/dev/null || true
    echo "[4/5] kill all watchdogs..."
    pwsh -NoLogo -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='bash.exe'\" | Where-Object { \$_.CommandLine -match 'pane_enter_watchdog' } | ForEach-Object { Stop-Process -Id \$_.ProcessId -Force -ErrorAction SilentlyContinue }" 2>/dev/null || true
    echo "[5/5] clean flags..."
    rm -f "$NONCE_DIR"/.exit_pending* "$NONCE_DIR"/.exit_executing* "$NONCE_DIR"/.team_active "$NONCE_DIR"/.team_session_nonce_* "$NONCE_DIR"/.pane_enter_watchdog_*.log "$NONCE_DIR"/.inbox_seen_* "$NONCE_DIR"/.inbox_lastrun_* "$NONCE_DIR"/.hb_lastrun_* "$NONCE_DIR"/.broker_health_*.log
    find "$NONCE_DIR" -maxdepth 1 -name 'team_state_*.json' -mmin +1440 -delete 2>/dev/null || true
    echo "Done."
    ;;
esac
