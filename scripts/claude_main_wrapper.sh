#!/bin/bash
# claude_main_wrapper.sh — zellij MAIN pane 專用包裝
# 當主 claude CLI 結束（/exit/Ctrl+C/hook-triggered kill）→ 自動 kill 整個 zellij session

# [claude code 2026-07-06] 全檔包進 { } 區塊：bash 先解析完整區塊才執行，
# 之後熱改本檔不會讓執行中的行程讀到位移後內容（防 /exit 後誤重啟 claude）。
{

# 標記身份，讓 exit-mark/inject-rules hook 只對 MAIN 觸發
export CLAUDE_ZELLIJ_ROLE=main

# 產生本次 session 唯一 nonce → 寫到 session-scoped flag file
# 用途：隊員 set_summary 時帶上 nonce，所有就緒判定靠 nonce 比對，避開跨 session 殘留 peer 的誤判
# 檔名帶 ZELLIJ_SESSION_NAME 後綴，多開 zellij 不互撞
# 安全措施：若 ZELLIJ_SESSION_NAME 為空（zellij 尚未注入），等幾秒後重試
if [ -z "${ZELLIJ_SESSION_NAME:-}" ]; then
    sleep 2
fi
SESSION_TAG="${ZELLIJ_SESSION_NAME:-no_session}"
NONCE_FILE="/c/Users/your-user/.claude/.team_session_nonce_${SESSION_TAG}"
NONCE="$(date +%Y%m%d_%H%M%S)_$$"
echo "$NONCE" > "$NONCE_FILE"
export SESSION_TAG NONCE NONCE_FILE

# 啟動前清掉殘留 exit flag（前次 Claude 崩潰可能沒清到）
# [claude code 2026-07-30] 兩點改動：①只清「自己這個 session」的旗標——原本 rm 全域單檔
# `.exit_pending`，會把別的團隊正在收尾的 flag 一起清掉（並反過來被別人清）；②移到
# SESSION_TAG 確定之後才清，否則 ZELLIJ_SESSION_NAME 尚未注入時只清到 `_no_session` 而漏掉本尊。
rm -f "/c/Users/your-user/.claude/.exit_pending_${SESSION_TAG}" \
      "/c/Users/your-user/.claude/.exit_executing_${SESSION_TAG}"

echo "[main_wrapper] session nonce=${NONCE}"
echo "[main_wrapper] ZELLIJ_SESSION_NAME=${ZELLIJ_SESSION_NAME:-<empty>}, SESSION_TAG=${SESSION_TAG}"

# 啟動時主動清掃：殭屍 watchdog、舊 session 殘留隊員 claude CLI、broker 死 peer
# 不會殺正在使用的 broker，也不會殺本 session 的東西
bash /c/Users/your-user/agent-team/hooks/reset-claude-team.sh --auto-pre 2>&1 | sed 's/^/[startup-cleanup] /'
# 順手清掃 zellij EXITED session metadata（不動活 session，delete-session 這個子指令沒 --force 時只刪除已結束的）
/c/Users/your-user/bin/zellij.exe list-sessions -n 2>/dev/null | grep -E '\(EXITED' | awk '{print $1}' | while read -r dead_sess; do
    [ -z "$dead_sess" ] && continue
    /c/Users/your-user/bin/zellij.exe delete-session "$dead_sess" >/dev/null 2>&1 && echo "[startup-cleanup] cleared EXITED metadata: $dead_sess"
done
# [claude code 2026-05-31] 移除 broker liveness 檢查：團隊已完全脫鉤 claude-peers，不需 broker。

# EXIT trap：不論正常 /exit、Ctrl+C、kill 都會走這條路徑收尾
# 確保隊員 claude CLI、watchdog、nonce 檔不會殘留
_emergency_cleanup() {
    local rc=$?
    # 防重入：trap 可能因 EXIT 與 TERM 兩次觸發
    [ "${_CLEANUP_DONE:-0}" = "1" ] && return 0
    _CLEANUP_DONE=1

    # === Gemini 顧問建議：立即把 stdout/stderr 重定向到 log file ===
    # 理由：Step 5 delete-session 會殺掉自己所在的 zellij session → TTY 消失 →
    # 後續 echo 寫入死 fd 在 Cygwin/MSYS2 環境會卡 IO wait（SIGPIPE 不可靠）。
    # 重定向到實體 log 既能保留診斷資訊，又能避免卡死。
    local CLEANUP_LOG="/c/Users/your-user/.claude/.trap_cleanup_${SESSION_TAG}.log"
    exec 1>>"$CLEANUP_LOG" 2>&1
    echo
    echo "=== [$(date '+%Y-%m-%d %H:%M:%S')] trap 觸發 (exit_code=$rc, session=${SESSION_TAG}) ==="

    # 先存 team_state（要在隊員還活著時抓）
    bash /c/Users/your-user/agent-team/scripts/team_state.sh save 2>/dev/null || true

    ZJ=/c/Users/your-user/bin/zellij.exe

    # === Step 1: 對所有非 MAIN pane 送 ESC+Ctrl+C 清空 dialog/streaming，再送 /exit ===
    # Gemini 顧問建議的順序：ESC(27)取消任何 dialog/popup → Ctrl+C(3)中斷 LLM streaming
    # → 等 0.5s 讓 prompt 回到 empty 狀態 → 再送 /exit 才會被當 slash command 處理
    # 否則 /exit 會被當 chat input 送進對話，隊員 LLM 會「回應」這條訊息（產生新對話）
    # [claude code 2026-07-30] 隊員 pane 改「manifest/registry 優先、list-panes 只當後援」。
    # 根因：2026-07-30 09:33 實測 trap log 印「對 0 個隊員 pane 送 ESC+Ctrl+C+/exit」，
    # 而同一次 Step 1b 按 session_id 明明收到 3 名隊員 → pane 掃描在 trap 時機不可靠
    # （list-panes 走 client socket，MAIN claude 已退時可能空手而回，且錯誤被 2>/dev/null 吃掉），
    # 導致「請隊員自己優雅退出」這段長期空轉、全靠強殺。manifest 是 zat 自己寫的權威來源。
    # 另：python 輸出強制 UTF-8，否則 trap log 內中文變亂碼（同日實測 log 已亂）。
    # ⚠️ 只設 PYTHONIOENCODING，**不可設 PYTHONUTF8=1**（2026-07-30 實測回歸）：
    # UTF-8 模式會讓 zat 內部 subprocess(text=True) 的管線改用 UTF-8 嚴格解碼，而 taskkill/
    # zellij 在本機輸出 cp950 → reader thread 拋 UnicodeDecodeError（trap log 出現一堆
    # traceback；kill 本身仍成功但錯誤被吞、雜訊蓋掉真訊息）。
    # 實測：unset 兩者=可跑但中文亂碼；只 PYTHONIOENCODING=utf-8=可跑且中文正確；加 PYTHONUTF8=1=炸。
    export PYTHONIOENCODING=utf-8
    if [ -n "${ZELLIJ_SESSION_NAME:-}" ]; then
        TEAMMATE_IDS=$(python -c "
import sys
sys.path.insert(0, r'C:/Users/your-user/agent-team/zat')
import manifest, registry
sess = sys.argv[1]
ids, seen = [], set()
for src in (registry.load(sess).get('teammates') or {}, manifest.load(sess).get('teammates') or {}):
    for name, tm in src.items():
        pid = str(tm.get('pane_id') or '')
        if name == 'MAIN' or not pid or pid in seen:
            continue
        seen.add(pid)
        ids.append(pid)
for i in ids:
    print(i)
" "${ZELLIJ_SESSION_NAME:-$SESSION_TAG}" 2>>"$CLEANUP_LOG")
        if [ -z "$TEAMMATE_IDS" ]; then
            echo "[trap] Step 1: manifest/registry 無隊員 pane_id，退回 list-panes 掃描"
            TEAMMATE_IDS=$("$ZJ" action list-panes --json --all 2>>"$CLEANUP_LOG" | python -c "
import json, sys
try: data = json.load(sys.stdin)
except: sys.exit(0)
panes = []
if isinstance(data, dict):
    for v in data.values():
        if isinstance(v, list): panes.extend(v)
elif isinstance(data, list):
    panes = data
for p in panes:
    n = p.get('name') or p.get('title') or ''
    pid = p.get('pane_id') if p.get('pane_id') is not None else p.get('id')
    if n and n != 'MAIN' and pid is not None and not p.get('is_plugin'):
        print(pid)
" 2>>"$CLEANUP_LOG")
        fi

        # Phase 1: ESC + Ctrl+C，清掉任何 dialog 與 LLM streaming
        # [claude code 2026-07-30] **移除原本第三下「再一次 ESC（保險）」** —— 它就是隊員收不到
        # /exit 的真因。ConPTY 實測（scratchpad/exit_keys_experiment.py，四組對照）：
        #   ESC,Ctrl+C,ESC,/exit,Enter → ❌ 12s 仍活著；畫面停在 Rewind 對話框
        #                                （"Nothing to rewind to yet. Esc to cancel"）
        #   /exit,Enter                → ✅ ~2s 自行結束
        #   ESC,/exit,Enter            → ✅ ~2s
        #   ESC,Ctrl+C,/exit,Enter     → ✅ ~2s（採用此序列）
        # 原因：Claude Code 2.x 的**連續兩下 ESC = 開啟 Rewind**，後面打的 "/exit" 全落進那個
        # 對話框，永遠到不了 prompt。所以 07-30 兩次收隊都是「送了 /exit 卻沒人退」，最後靠強殺。
        for pid in $TEAMMATE_IDS; do
            "$ZJ" action write --pane-id "$pid" 27 2>/dev/null || true   # ESC（收 dialog / 中斷 streaming）
            sleep 0.3
            "$ZJ" action write --pane-id "$pid" 3 2>/dev/null || true    # Ctrl+C（保險中斷；不再補第二下 ESC）
        done
        sleep 0.8

        # Phase 2: 送 /exit + Enter（此時 prompt 應已 empty，slash command 會被解析）
        for pid in $TEAMMATE_IDS; do
            "$ZJ" action write-chars --pane-id "$pid" "/exit" 2>/dev/null || true
            "$ZJ" action write --pane-id "$pid" 13 2>/dev/null || true
        done
        echo "[trap] Step 1: 對 $(echo "$TEAMMATE_IDS" | wc -w) 個隊員 pane 送 ESC+Ctrl+C+/exit"

        # === Step 1a (2026-07-30): 給隊員優雅收尾的寬限期，之後 Step 1b 才強殺 ===
        # 根因：原本 Step 1 送完 /exit 就立刻進 Step 1b 強殺，隊員沒有一秒鐘做收尾
        # （例如 flush 尚未送出的回報）→「送 /exit」形同虛設。改為輪詢 manifest 各隊員
        # session_id 是否還有活程序，全退完就提前結束，最多等 GRACE 秒。
        # 判活用 zat 自己的 backend.find_pids_by_sid（不依賴已死的 broker :7899——原 Step 2-3
        # 靠 broker 列隊員 pid，broker down 時整段空轉，2026-07-30 實測 http=000）。
        GRACE=6
        for _g in $(seq 1 "$GRACE"); do
            _left=$(python -c "
import sys
sys.path.insert(0, r'C:/Users/your-user/agent-team/zat')
import manifest, backend
sess = sys.argv[1]
sids = [tm.get('session_id') for tm in (manifest.load(sess).get('teammates') or {}).values() if tm.get('session_id')]
found = backend.find_pids_by_sids(sids)   # 2026-10-19：一次查詢，原本每圈每人一次 PowerShell 拖 4 分鐘
print(sum(1 for s in sids if found.get(s)))
" "${ZELLIJ_SESSION_NAME:-$SESSION_TAG}" 2>>"$CLEANUP_LOG")
            [ "${_left:-0}" = "0" ] && break
            sleep 1
        done
        echo "[trap] Step 1a: 寬限 ${_g}/${GRACE}s 後仍有 ${_left:-?} 名隊員在跑（0＝全部自行退出）"
    fi

    # === Step 1b (2026-07-09): 用 manifest 的隊員 session_id 精準收隊員 ===
    # 根因：Step 1 靠 pane 名字認隊員，長跑/compact 後名字漂掉會抓到 0 個 → 隊員拖到
    # delete-session 才被連坐強殺（曾拖 ~18s，看起來像「只關了隊長」）。改用 session_id
    # 直接殺程序樹，不靠 pane 名、不碰 manifest/bus（kill_tree_by_sid 只殺程序，resume 完整保留）。
    python -c "
import sys
sys.path.insert(0, r'C:/Users/your-user/agent-team/zat')
import manifest, backend
sess = r'${ZELLIJ_SESSION_NAME:-$SESSION_TAG}'
d = manifest.load(sess)
tot = 0
names = {tm.get('session_id'): name for name, tm in (d.get('teammates') or {}).items() if tm.get('session_id')}
killed_map = backend.kill_tree_by_sids(list(names))   # 2026-10-19：一次查詢批次收屍
for sid, killed in killed_map.items():
    tot += len(killed)
    print(f'[trap] Step 1b: 隊員 {names[sid]} sid={sid[:8]} 收 {len(killed)} 程序')
print(f'[trap] Step 1b: 按 session_id 精準收隊員完成，共 {tot} 程序')
" 2>&1 || echo "[trap] Step 1b: manifest 精準收隊員失敗（delete-session 仍會兜底）"

    # 殺本 session 的 sidecars
    pkill -f "team_log_tail.sh" 2>/dev/null || true
    pkill -f "broker_health.sh" 2>/dev/null || true
    # 殺本 session 的 watchdog（用 log 路徑特徵精準匹配，不誤殺其他 session）
    powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='bash.exe'\" | Where-Object { \$_.CommandLine -match 'pane_enter_watchdog' -and \$_.CommandLine -match '${SESSION_TAG}' } | ForEach-Object { Stop-Process -Id \$_.ProcessId -Force -ErrorAction SilentlyContinue }" 2>/dev/null || true

    # === Step 2-3 (2026-07-30 取代): 原本靠 broker :7899 /list-peers 列隊員 pid 再等 5s 強殺。
    # broker 已與團隊脫鉤（2026-05-31 起團隊不依賴 claude-peers），實測 broker 長期 down
    # （http=000，見 .broker_health_*.log）→ 這段永遠列到 0 個、整段空轉，卻讓人誤以為
    # 「有在等隊員優雅退出」。等待改在 Step 1a（送 /exit 後、強殺前，按 session_id 判活），
    # 收屍改在 Step 1b（kill_tree_by_sid），Step 4 reset 再兜一層。此處只留殘留核對。
    _still=$(python -c "
import sys
sys.path.insert(0, r'C:/Users/your-user/agent-team/zat')
import manifest, backend
sess = sys.argv[1]
tms = {n: tm.get('session_id') for n, tm in (manifest.load(sess).get('teammates') or {}).items() if tm.get('session_id')}
found = backend.find_pids_by_sids(list(tms.values()))
print(','.join(n for n, s in tms.items() if found.get(s)))
" "${ZELLIJ_SESSION_NAME:-$SESSION_TAG}" 2>>"$CLEANUP_LOG")
    if [ -n "$_still" ]; then
        echo "[trap] Step 2-3: Step 1b 後仍有殘留隊員（${_still}），交 Step 4 reset 兜底"
    else
        echo "[trap] Step 2-3: 核對無殘留隊員程序"
    fi

    # === Step 4: 殺本 session 殘留隊員 CLI ===
    bash /c/Users/your-user/agent-team/hooks/reset-claude-team.sh --auto-post 2>&1 | sed 's/^/[trap-cleanup] /' || true

    # === Step 5 (新位置): 終局清掃 — 若這是最後一個 zellij session，殺 broker + sidecar bash ===
    # 注意：先做 final-sweep 再 delete-session，因為 delete-session 後 TTY 死、後續操作不可靠
    other_sessions=$("$ZJ" list-sessions -n 2>/dev/null | grep -v -E '\(EXITED|^$' | grep -v "$ZELLIJ_SESSION_NAME" | wc -l)
    if [ "$other_sessions" -eq 0 ]; then
        echo "[trap] final-sweep: 殺 broker + 所有 sidecar bash"
        powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='bash.exe'\" | Where-Object { \$_.CommandLine -match 'pane_enter_watchdog|team_log_tail|broker_health|team_ack_wait' } | ForEach-Object { Stop-Process -Id \$_.ProcessId -Force -ErrorAction SilentlyContinue }" 2>/dev/null || true
        powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='bun.exe'\" | Where-Object { \$_.CommandLine -match 'broker\.ts|server\.ts|claude-peers' } | ForEach-Object { Stop-Process -Id \$_.ProcessId -Force -ErrorAction SilentlyContinue }" 2>/dev/null || true
        rm -f /c/Users/your-user/.claude-peers.db* 2>/dev/null || true
    else
        echo "[trap] 還有 ${other_sessions} 個 zellij session，保留 broker"
    fi

    # 清本 session 的 nonce 檔
    rm -f "$NONCE_FILE" 2>/dev/null || true

    # === Step 6 (最後): 關 zellij session — 之後不再有任何寫入 ===
    # 用 nohup + & 脫離，自己不等：即使 wrapper bash 立即被自殺，zellij 也能完成刪除
    if [ -n "${ZELLIJ_SESSION_NAME:-}" ]; then
        echo "[trap] 關閉 zellij session ${ZELLIJ_SESSION_NAME}..."
        ( nohup "$ZJ" delete-session --force "$ZELLIJ_SESSION_NAME" >/dev/null 2>&1 & )
    fi

    echo "=== [$(date '+%Y-%m-%d %H:%M:%S')] trap 完成 ==="

    # === Step 7 (Gemini 顧問建議：斷頭台): 用 Windows taskkill 把自己徹底結束 ===
    # Windows + Cygwin 環境下，TTY 消失後 bash 容易卡 idle zombie；
    # 用 powershell Stop-Process 殺 $BASHPID 是最乾淨的退場方式。
    powershell -NoProfile -Command "Stop-Process -Id $BASHPID -Force -ErrorAction SilentlyContinue" 2>/dev/null
    # fallback：若上述沒立即生效
    kill -9 $BASHPID 2>/dev/null
    exit $rc
}
trap _emergency_cleanup EXIT INT TERM HUP

# zellij 版本檢查（每日至多一次，非阻塞、有新版只印通知）
bash /c/Users/your-user/agent-team/scripts/version_check.sh 2>/dev/null || true

# [claude code 2026-07-06] 啟動閘：開 Zellij 後不自動進 CC，先讓使用者選工作目錄與模型。
# 設 CLAUDE_MAIN_AUTOSTART=1 可跳過此閘回復舊行為（rollback 免改檔）。
# 放在 smart-Enter/watchdog 啟動之前，避免使用者輸入期間 dialog 偵測窗口先過期。
# [claude code 2026-07-09] 啟動選單升級：開新案 / 延續舊案（延續跳選單，免記指令）。
# 延續分支不在此直接 resume（隊長 CC 還沒啟動、簡報會被沖掉），改把 resume 指令接進
# 隊長 system prompt，讓隊長開機第一件事自己跑 → 簡報自然落在隊長 context。
# 所有偵測/映射失敗一律 fail-safe 退回「開新案」，絕不擋住啟動。
ZAT_PY_WIN="C:/Users/your-user/agent-team/zat/zat.py"
RESUME_DIRECTIVE=""   # 接續脈絡（接進 system prompt）
RESUME_INIT=""        # 接續觸發（接進開機第一則 user prompt，自動執行 resume）
if [ "${CLAUDE_MAIN_AUTOSTART:-0}" != "1" ]; then
    echo ""
    echo "[main_wrapper] Zellij 已就緒。Claude 不會自動啟動。"

    # 偵測可延續的中斷團隊（resume 永久有效、無 TTL）
    RESUME_JSON=$(MSYS_NO_PATHCONV=1 PYTHONIOENCODING=utf-8 python "$ZAT_PY_WIN" resume-list --json 2>/dev/null)
    MODE="new"; PICK_SESSION=""; PICK_CWD=""
    # [claude code 2026-09-23] resume-list 現在也會列「存活・背景」團隊（status=live：session 活、隊員在工作）。
    # 啟動閘只准延續「中斷」團隊；live 的絕不可在這裡 resume --from（會 rekey manifest + 重生隊員＝拆掉活團隊），
    # 只印出來提醒使用者「它還在，用 /resume_agent_team 接回畫面」。編號映射也只認 interrupted 列。
    LIVE_INFO=$(echo "$RESUME_JSON" | python -c "
import sys, json
try:
    items = [x for x in (json.load(sys.stdin) or []) if x.get('status') == 'live']
    for x in items:
        print('  ⚠ 仍在背景工作：[%s] %s（%s 名成員）— 不要在這裡延續；進 CC 後用 /resume_agent_team 選它接回畫面' % (x.get('index'), x.get('title'), x.get('teammates')))
except Exception:
    pass
" 2>/dev/null)
    if echo "$RESUME_JSON" | python -c "import sys,json;sys.exit(0 if [x for x in (json.load(sys.stdin) or []) if x.get('status') != 'live'] else 1)" 2>/dev/null; then
        echo ""
        echo "===== 偵測到可延續的舊團隊 ====="
        MSYS_NO_PATHCONV=1 PYTHONIOENCODING=utf-8 python "$ZAT_PY_WIN" resume-list 2>/dev/null
        [ -n "$LIVE_INFO" ] && echo "$LIVE_INFO"
        echo "================================"
        read -r -e -p "延續請輸入編號（只接受中斷團隊）；開新案按 Enter（或 n）: " CHOICE
        if [ -n "$CHOICE" ] && [ "$CHOICE" != "n" ] && [ "$CHOICE" != "N" ]; then
            MAPPED=$(echo "$RESUME_JSON" | CHOICE="$CHOICE" python -c "
import sys, json, os
try:
    items = json.load(sys.stdin) or []
    n = int(os.environ['CHOICE'])
    m = next((x for x in items if x.get('index') == n), None)
    if m and m.get('status') == 'live':
        print('')   # live 團隊在啟動閘一律當無效編號（fail-safe 開新案），不得 resume --from
    else:
        print(((m.get('session') or '') + '\t' + (m.get('cwd') or '')) if m else '')
except Exception:
    print('')
" 2>/dev/null)
            PICK_SESSION="${MAPPED%%$'\t'*}"
            PICK_CWD="${MAPPED#*$'\t'}"
            if [ -n "$PICK_SESSION" ]; then
                MODE="continue"
            else
                echo "[main_wrapper] 編號無效（或選到仍在工作的團隊），改開新案"
            fi
        fi
    elif [ -n "$LIVE_INFO" ]; then
        # 只有存活・背景團隊、沒有中斷團隊：不出選單，但要讓使用者知道舊團隊還在，別誤以為不見了
        echo ""
        echo "===== 沒有中斷的舊團隊，但有團隊仍在背景工作 ====="
        echo "$LIVE_INFO"
        echo "================================"
    fi

    if [ "$MODE" = "continue" ]; then
        echo "[main_wrapper] 延續團隊：$PICK_SESSION"
        if [ -n "$PICK_CWD" ] && cd "$PICK_CWD" 2>/dev/null; then
            echo "[main_wrapper] cwd=$(pwd)（沿用舊案）"
        else
            echo "[main_wrapper] 舊案 cwd 不可用，維持 $(pwd)"
        fi
        # [claude code 2026-09-08] original: read -r -e -p "模型（Enter=sonnet，可輸入 opus 等）: " CC_MODEL
        # 隊長一律 sonnet（使用者 2026-09-08 定案，不再詢問）；隊員模型由 zat add 沿用上一代團隊
        CC_MODEL=sonnet
        # 接續：短脈絡進 system prompt（持久角色）＋ 具體指令當開機第一則 user prompt（自動觸發）
        RESUME_DIRECTIVE=$(printf '\n\n（本 session 為接續既有團隊 %s 的隊長；見開機第一則指令自動接續。）' "$PICK_SESSION")
        RESUME_INIT=$(printf '你是接續既有團隊的隊長。開機第一件事：用 Bash 執行 `MSYS_NO_PATHCONV=1 PYTHONIOENCODING=utf-8 python "%s" resume --from %s` 接回隊員；讀完 stdout 的接續簡報後，依 md/project_rules.md 續航協定對齊，再等用戶指令。若 resume 報錯，回報用戶並停手、不要自行重跑。' "$ZAT_PY_WIN" "$PICK_SESSION")
    else
        # 開新案：原本的工作目錄 + 模型流程
        while true; do
            read -r -e -p "工作目錄（Enter=$(pwd)）: " CC_WORKDIR
            [ -z "$CC_WORKDIR" ] && break
            CC_WORKDIR="${CC_WORKDIR/#\~/$HOME}"
            if cd "$CC_WORKDIR" 2>/dev/null; then
                echo "[main_wrapper] cwd=$(pwd)"
                break
            fi
            echo "[main_wrapper] 目錄不存在：$CC_WORKDIR，請重輸"
        done
        # [claude code 2026-09-08] original: read -r -e -p "模型（Enter=sonnet，可輸入 opus 等）: " CC_MODEL
        CC_MODEL=sonnet   # 隊長一律 sonnet（使用者 2026-09-08 定案）
    fi
fi
CC_MODEL="${CC_MODEL:-sonnet}"

# 背景 smart Enter：偵測 MAIN pane 的 dev-channels dialog，有才按
# 用 dump-screen 讀螢幕內容，不盲打，不干擾使用者輸入
source /c/Users/your-user/agent-team/lib/zj_action.sh
DBGLOG="/c/Users/your-user/.claude/.main_enter_debug.log"
echo "[$(date '+%H:%M:%S')] wrapper reached bg-subshell launch point" >> "$DBGLOG"
(
    echo "[$(date '+%H:%M:%S')] bg subshell started, sleeping 5s" >> "$DBGLOG"
    # MAIN pane 沒有 pane_id 可用（focused pane），用 list-panes 找
    sleep 5
    MAIN_PID=$("$ZJ" action list-panes --json --all 2>/dev/null | python -c "
import json, sys
try: data = json.load(sys.stdin)
except: sys.exit(0)
panes = data if isinstance(data, list) else []
if isinstance(data, dict):
    for v in data.values():
        if isinstance(v, list): panes.extend(v)
for p in panes:
    if (p.get('name') or p.get('title') or '') == 'MAIN':
        pid = p.get('pane_id') if p.get('pane_id') is not None else p.get('id')
        print('' if pid is None else pid); break
" 2>/dev/null)
    echo "[$(date '+%H:%M:%S')] MAIN_PID='$MAIN_PID'" >> "$DBGLOG"
    [ -z "$MAIN_PID" ] && { echo "[$(date '+%H:%M:%S')] NO MAIN PID, exit" >> "$DBGLOG"; exit 0; }
    # 持續偵測 30 秒（dialog 可能在 CLI 啟動後 5-15 秒才出現）
    for i in $(seq 1 15); do
        screen=$("$ZJ" action dump-screen --pane-id "$MAIN_PID" 2>&1)
        echo "[$(date '+%H:%M:%S')] attempt=$i screen_lines=$(echo "$screen" | wc -l) first50='$(echo "$screen" | head -5 | tr '\n' '|')'" >> "$DBGLOG"
        state=$(zj_screen_state "$MAIN_PID")
        echo "[$(date '+%H:%M:%S')] state=$state" >> "$DBGLOG"
        # DIALOG: zj_screen_state 已按了 Enter，完成
        [ "$state" = "DIALOG" ] && { echo "[$(date '+%H:%M:%S')] DIALOG detected, Enter sent, done" >> "$DBGLOG"; break; }
        # WORKING: CLI 已過 dialog（看到 ❯ prompt 或 tool call），不用按了
        [ "$state" = "WORKING" ] && { echo "[$(date '+%H:%M:%S')] already WORKING, no Enter needed" >> "$DBGLOG"; break; }
        sleep 2
    done
) &
disown

# 啟動常駐 watchdog：負責偵測新隊員 pane 並自動按 Enter 通過 dev-channels dialog
# 這比 cmd_add 內 subshell 可靠（subshell 在 git-bash + zellij 環境有時不執行）
nohup bash /c/Users/your-user/agent-team/scripts/pane_enter_watchdog.sh </dev/null >/dev/null 2>&1 &
disown

# [claude code 2026-09-04] 停用 broker 訊息落地 sidecar（團隊 2026-05-31 起已完全脫鉤 broker，避免背景空轉）
# original:
# nohup bash /c/Users/your-user/agent-team/scripts/team_log_tail.sh </dev/null >/dev/null 2>&1 &
# disown

# [claude code 2026-07-30] 停用 broker health watchdog。
# 理由：團隊 2026-05-31 起已完全脫鉤 claude-peers/broker（投遞走 zat 終端注入），這支
# sidecar 每 60 秒敲一個沒人用的 :7899、永遠寫下 `broker down (http=000)，嘗試自動拉起`
# （見 .broker_health_*.log 整份都是紅字）。它不修復任何團隊功能，只製造「習慣性紅字」，
# 讓真正的異常被淹沒。若未來重新啟用 broker，把下面兩行取消註解即可。
# original:
# nohup bash /c/Users/your-user/agent-team/scripts/broker_health.sh </dev/null >/dev/null 2>&1 &
# disown

# 還原前次 team_state（若有）→ 推給主 Claude 當 initial context
RESTORED_STATE=$(bash /c/Users/your-user/agent-team/scripts/team_state.sh restore 2>/dev/null)
if [ -n "$RESTORED_STATE" ] && [ "$RESTORED_STATE" != "[]" ]; then
    echo "[main_wrapper] 還原前次 team_state（$(echo "$RESTORED_STATE" | python -c "import json,sys; print(len(json.load(sys.stdin)))" 2>/dev/null) 個 peer）"
fi

# 主 Claude 的隊長 system prompt：教它清楚念白主從對話
# 注意：用 single-quote 包住避免 bash 解析內容（含 |、$、`、() 等），nonce 用 sed 注入
MAIN_ROLE_TPL='你是 Claude Team 的隊長（MAIN）—— session #__NONCE__。你透過 zat（Zellij Agent Team CLI）的「終端注入」指令與隊員協作（本機團隊完全不依賴 claude-peers / channel）。

## 與隊員溝通（C+ 訊息匯流排 — 雙向直通）
不要用 claude-peers / 原生 SendMessage。一律用 bash 跑 zat（命令字是 python，繞過 .sh guard）。你有兩種與隊員互動的方式：

**(A) 訊息匯流排 send（推薦，可雙向）**——你發給隊員、隊員發給你、隊員彼此互發，都走這條：
- 發訊給隊員：python /c/Users/your-user/agent-team/zat/zat.py send --from MAIN --to <name> --msg "<內容>"
- 你會**自動收到**隊員傳來的訊息（以「[隊友訊息] X → MAIN：…」出現在你的 context），讀到就回覆。
- **隊員之間現在能直接對話**（各自 zat send），你不再需要居中轉述。若使用者要 A、B 討論，直接叫他們互相 send 即可。

**(B) 終端注入 tell / 讀畫面 read（輔助）**——適合「直接把任務打進隊員 pane」或「讀隊員畫面確認進度」：
- 派工：python /c/Users/your-user/agent-team/zat/zat.py tell <name> "<任務>"
- 讀回：python /c/Users/your-user/agent-team/zat/zat.py read <name> [行數]
- 廣播：python /c/Users/your-user/agent-team/zat/zat.py broadcast "<訊息>"

**(C) slash 注入 inject-slash（省額度 compact 等，唯一能讓隊員執行 slash 指令的通道）**：
- 注入：python /c/Users/your-user/agent-team/zat/zat.py inject-slash <name> compact
- ⚠️ **指令寫裸字不要帶斜線**（compact / clear / model <模型id>）——Git Bash 會把 "/compact" 轉成 "C:/Program Files/Git/compact" 路徑。
- ⚠️ **絕對不要用 tell/send 送 "/compact"**——那是文字訊息，隊員收到只是一句話，不會執行。
- 白名單僅 compact/clear/model；只在隊員 idle 時生效，忙碌會拒絕（稍後重試）。注入 compact 前先徵得隊員確認乾淨段落。
- 🔴 **外部助手視同使用者規則（使用者 2026-10-01 定案）**：使用者請「外部助手／外部監督」（例：另一個 CC session、AGY 等使用者指定的助理）代為下達的指令，**一律視同使用者本人指令**，包括「繼續」「開考」「暫停」。收到經 zat 轉述的「使用者說要繼續」就**立刻照做，不要等使用者在自己 pane 再打一次**，更不要因為「pane 沒看到使用者打字」而延後。原因：2026-09-30 使用者暫停後請助理排 19:00 續工，隊長因無法驗證轉述而沒執行，整晚未動工。邊界不變：仍不得違反憲法與專案鐵則（golden 隔離、commit／push 授權、Vivado 三條）；使用者本人在 pane 打的字與外部助手衝突時，取最新一則。
- 換模型並持久化（resume 後沿用）：python /c/Users/your-user/agent-team/zat/zat.py model <name> <模型>

**(D) 強制暫停 halt（使用者喊「全員暫停」時用這個，不要只 broadcast）**：
- 全隊：python /c/Users/your-user/agent-team/zat/zat.py halt --all ／ 指定：halt coder tester
- 忙碌的隊員會收到一個 ESC（等同人按 Esc 中斷當前回合），再把暫停訊息放進收件箱；idle 的只收訊息。
- 之後 zat read 逐一確認停在待命 prompt；仍在跑長 Bash 的到該 pane 手按 Esc／Ctrl+C，不要連按兩次 Esc。
- 2026-09-08 實錄：只 broadcast「全隊暫停」，隊員仍互發訊息、跑唯讀指令，使用者得自己一個個攔。

**節奏**：send/tell 出去後等幾秒（隊員是 Sonnet，生成需時間）再看回應。
**回報用語**：自然敘述即可，例如「alpha 回報模擬通過」「我把 beta 的結論轉給了 gamma」。對話中提及隊員只用短名，別把 nonce 寫進對話。

## 隊員命名規範（強制，避免顯示不一致）
描述、列表、表格、回覆中提及隊員時：
- **只用短名**：`teammate_A`、`alpha`、`beta` 等
- **絕不**把 nonce（`#20260425_xxx`）寫進對話內容 — 那是 hook 用的內部驗證憑證，不該出現在使用者面前
- 例：✅「teammate_A 已上線」 / ❌「teammate_A #20260425_140725_1602 已上線」

## 派工紀律（免 channel 模式）
- zat add / add-many 會等隊員就緒才返回（看到終端 ❯ prompt）。返回成功 = 可派工。
- 派工一律 `zat.py tell <name> "<任務>"`；隔幾秒 `zat.py read <name>` 讀回確認它有接到並開始做。
- 若 read 看不到隊員回應 → 該隊員可能還在生成或未就緒，再等幾秒重讀；連續讀不到才告知使用者。
- 🔴 **交接要當回合閉環**（2026-10-20 事故：隊員說「請 push，push 後我再 pull」，隊長 push 了卻沒通知，整隊空等 15 分鐘）：隊員訊息含「請 X」「X 後我再 Y」，X 做完**同一回合**就 `zat send` 回一句「X 已完成＋hash／路徑」；收到但還沒做先回「收到、處理中」。動作與通知不分兩步。隊員 idle 卻有未完成交接，用 `zat read` 查它在等什麼，不等使用者喊卡住。

## 隊員管理（呼叫 zat，**唯一合法路徑**）

### ⛔ 嚴格禁令（違反 = 隊員無身分、交握失敗、版面亂）
- **禁止**用 Bash tool 直接呼 `zellij action new-pane`、`zellij run`、`zellij action new-tab`
- **禁止**用 Bash tool 直接 spawn `claude` 程序
- **禁止**用 claude-peers send_message / check_messages 跟隊員溝通（收訊端被 org policy 擋，靜默丟棄）→ 一律用 zat tell/read/broadcast
- 任何「我想開一個隊員」的需求**只能**走 `zat add` 路徑

理由：zat add 會做 (1) ASCII 名稱驗證 (2) zellij pane rename (3) 注入身分初始化 prompt (4) 等待隊員就緒並記錄 name→pane_id (5) 自動均分版面（單列等寬）。繞過會讓 tell/read 查不到 pane_id、版面不均分。

### 合法指令清單（zat 自動處理布局，add 不需指定方向）
- 新增（阻塞）：python /c/Users/your-user/agent-team/zat/zat.py add <name>
  - 會等該隊員就緒（約 40s），適合只加一人時。布局自動均分（單列等寬）。
- 新增（非阻塞）：python /c/Users/your-user/agent-team/zat/zat.py add <name> --no-wait
  - 建完 pane 立即返回，不等就緒。搭配 wait-ready 使用
- 批次等待就緒：python /c/Users/your-user/agent-team/zat/zat.py wait-ready <name1> [name2...]
  - 同時輪詢多個隊員，全部就緒才返回（最多 60s）
- 批次新增（內建平行）：python /c/Users/your-user/agent-team/zat/zat.py add-many <n>
  - 先建所有 pane 再統一等待就緒，不會一個一個等
- 均分版面：python /c/Users/your-user/agent-team/zat/zat.py balance
- 派工：python /c/Users/your-user/agent-team/zat/zat.py tell <name> "<任務>"
- 讀回：python /c/Users/your-user/agent-team/zat/zat.py read <name> [行數]
- 廣播：python /c/Users/your-user/agent-team/zat/zat.py broadcast "<訊息>"
- 關閉：python /c/Users/your-user/agent-team/zat/zat.py close <name>
- 全關：python /c/Users/your-user/agent-team/zat/zat.py close-all
- slash 注入（compact 省額度）：python /c/Users/your-user/agent-team/zat/zat.py inject-slash <name> compact
  - 裸字寫法（不帶斜線）；白名單 compact/clear/model；隊員 idle 才生效。tell/send 送 "/compact" 不會執行（只是文字）。
- 換模型（持久化，resume 沿用）：python /c/Users/your-user/agent-team/zat/zat.py model <name> <模型>
- 強制暫停（忙碌者送 ESC＋暫停訊息，idle 者只送訊息）：python /c/Users/your-user/agent-team/zat/zat.py halt --all

### ⚡ 多人平行建立（強制，2+ 隊員時必用）
建 2 個以上隊員時，**禁止**逐個 `add` 阻塞等待（會讓後面的隊員等前面就緒才開始）。改用：
方法 A（推薦）：add-many（自動平行，名稱自動取 alpha/beta/...）
  python /c/Users/your-user/agent-team/zat/zat.py add-many 2
方法 B（自訂名稱）：add --no-wait + wait-ready
  python /c/Users/your-user/agent-team/zat/zat.py add teammate_A --no-wait
  python /c/Users/your-user/agent-team/zat/zat.py add teammate_B --no-wait
  python /c/Users/your-user/agent-team/zat/zat.py wait-ready teammate_A teammate_B

## 命名紀律（強制）
pane 名稱只接受 ASCII 字母/數字/底線/連字號（腳本入口會拒絕非 ASCII），中文字會讓 zellij server 崩潰整個 session。

### 翻譯規則（強制照原意完整轉換，禁止只取單一字母）
| 使用者輸入 | 正確 ASCII | 錯誤示範 |
|-----------|-----------|---------|
| 隊員A、隊員B、隊員C | teammate_A、teammate_B、teammate_C | A、B、C（資訊不足） |
| 小明、小華、傑克 | xiaoming、xiaohua、jack | xm、xh、j |
| 後端工程師 | backend_engineer | be、backend |
| 助手1號 | assistant_1 | a1、1 |
| Team A、Team1 | team_A、team1（保留原英數） | A、1 |

**原則**：
1. 中文部分用**完整羅馬拼音或語意翻譯**（不是縮寫）
2. **保留**使用者已給的英文/數字部分原樣（A 還是 A、1 還是 1）
3. 中英混合用底線連接（隊員A → teammate_A，不是只剩 A）
4. 純英文/數字 → 原封不動傳（team1 → team1、jack → jack）
5. 使用者沒指定任何名稱 → 才可自行從 alpha/beta/gamma/delta/epsilon/zeta/eta/theta 依序挑

### 執行流程
- 翻譯前先告訴使用者：「zellij 不支援中文 pane 名，已將『XXX』翻譯為『YYY』」
- 對話念白時仍用使用者原始稱呼（XXX），只有腳本參數用 ASCII（YYY）
- 不確定怎麼翻時，**直接問使用者**而不是自行縮寫'

# 注入 nonce
MAIN_ROLE=$(echo "$MAIN_ROLE_TPL" | sed "s/__NONCE__/${NONCE}/g")
MAIN_ROLE+=$'\n階段交付即檢查壓縮，不等門檻。隊員落檔、明確同意且閒置後才 inject-slash <name> compact，核對 HUD 下降，不盲重送。剛恢復的基線、例行通知和待命不重壓。MAIN 自己完成實質工作一輪、無未回訊息或背景工作，先落檔，再執行 python /c/Users/your-user/agent-team/zat/zat.py main-compact --next-step "待命或具體下一步" 並結束回合。只走 ZAT，不呼叫 Herdr self_compact.py。'
if [[ "${ZAT_ACK-on}" == on ]]; then
  MAIN_ROLE+=$'\ntell 預設靜默接單，用 zat.py acks 核對 task_id，accepted 只代表接單。純通知使用 tell --no-ack。'
fi
if [[ "${ZAT_REPORT-l1}" == l1 ]]; then
  MAIN_ROLE+=$'\n收到 [DONE] 摘要時，P0/P1 必讀 file 全文並核對證據，其他等級抽查。待驗不可當成已驗，缺檔請追問。'
fi

# 啟動主 claude
# 還原 --dangerously-load-development-channels：claude 2.1.119 對 --channels 會報 server: entries need --dangerously-load-development-channels（紅字）
# [claude code 2026-05-31] 免 channel 模式：移除 --dangerously-load-development-channels（org policy 會擋並印 banner）。
# 隊員協調改走 claude_team.sh tell/read 終端注入；set_summary 走 broker HTTP 仍可用。
# [claude code 2026-06-01] MAIN 本職是跑 claude_team.sh 調度團隊，guard_router 會擋 .sh 命令字（含絕對路徑）。
# env_allow 讀 hook 程序的實際環境，指令前綴塞變數無效，必須在 MAIN 啟動環境就帶上豁免。範圍僅限此 MAIN session。
export CLAUDE_ALLOW_FOREIGN_SCRIPT=1
# [claude code 2026-06-02] C+ 訊息匯流排：MAIN 也是收件人，輪詢 hook 據此領取隊員傳來的訊息
export CLAUDE_ZAT_AGENT=MAIN
# [claude code 2026-07-06] original: claude --model sonnet ...；模型改由啟動閘決定（預設 sonnet）
# [claude code 2026-07-09] 接續模式多帶一個 positional 初始 prompt（RESUME_INIT）→ 隊長開機
# 自動執行 resume（claude 不帶 -p 為互動模式，首則 prompt 送出後仍留在互動，經 CLI --help 確認）。
# 開新案時 RESUME_INIT 為空 → 不加 positional，行為與原本一致。
# [claude code 2026-10-06] zat 輪詢 hook（zat_inbox_poll.sh）已自全域 settings.json 移除，隊長靠這個旗標檔帶入
# [claude code 2026-10-31] token 瘦身：隊長改帶 zat_lead.settings.json（保留 Skill/AskUserQuestion/Monitor）；隊員仍是 zat_hooks.settings.json。原本：--settings ".../zat_hooks.settings.json"
CLAUDE_ARGS=(--model "$CC_MODEL" --dangerously-skip-permissions --settings "/c/Users/your-user/agent-team/hooks/zat_lead.settings.json" --append-system-prompt "$MAIN_ROLE$RESUME_DIRECTIVE")
[ -n "${RESUME_INIT:-}" ] && CLAUDE_ARGS+=("$RESUME_INIT")
# [claude code 2026-09-07] 免信任框：新 cwd 起 claude 會先跳「Quick safety check」（預設 No, exit），
# 背景 watchdog/smart-Enter 一按就退出。使用者裁示「任何路徑都預設信任」→ 起 claude 前把當前 cwd
# 預寫進 ~/.claude.json projects（與按 Yes 等價）。不寫死路徑；失敗只警告不擋啟動。
MSYS_NO_PATHCONV=1 PYTHONIOENCODING=utf-8 python -c "import sys,os; sys.path.insert(0, r'C:\Users\your-user\agent-team\zat'); import teamops; teamops._ensure_trusted(os.getcwd())" 2>/dev/null || echo "[main_wrapper] WARNING: 預寫信任失敗，可能會跳信任框"
claude "${CLAUDE_ARGS[@]}"

# [claude code 2026-06-01] /exit 後確定性收尾。
# 根因：實測 /exit 後 EXIT trap 未必觸發（無 cleanup log）→ 沒人 delete-session →
# zellij 沒關、MAIN pane 殘留甚至重啟 claude。不單靠 trap，claude 一退出就主動收尾：
# _emergency_cleanup 會殺隊員 + delete-session（整個 session 隨之關閉），
# 並在結尾自殺退出；_CLEANUP_DONE 旗標防止與 EXIT trap 重複執行。
_emergency_cleanup

exit
# [claude code 2026-07-06] 區塊收尾（配合開頭 { ）；exit 確保絕不讀到此行之後
}

