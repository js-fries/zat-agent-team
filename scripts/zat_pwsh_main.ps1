# zat_pwsh_main.ps1 — Zellij 壞掉時的後路：在純 PowerShell 終端跑 Claude Agent Team（window backend）。
#
# 用法：pwsh -File zat_pwsh_main.ps1   （或建捷徑）
# 啟動一個 window-mode 團隊：MAIN claude 跑在本視窗，隊員各自獨立 OS 視窗（不需 zellij）。
# 隊員溝通走 zat 訊息匯流排（bus）；中斷後在本入口輸入 /resume_agent_team 可復原（含跨 backend）。
#
# 設計：與 claude_main_wrapper.sh（zellij 版）平行。差異＝backend=window、無電視牆/balance、
# 無 zellij delete-session；收尾改 zat close-all（sid-based 殺隊員，不留孤兒）。

$ErrorActionPreference = "Continue"
# ZAT_ROOT：本 repo 根目錄。可用環境變數 ZAT_ROOT 覆寫，否則以本腳本位置推導（本檔在 <root>\scripts\）。
$ZatRoot = if ($env:ZAT_ROOT) { $env:ZAT_ROOT } else { Split-Path -Parent $PSScriptRoot }
$ZatRootFwd = $ZatRoot -replace '\\', '/'
$ZAT = Join-Path $ZatRoot "zat\zat.py"
$ts = Get-Date -Format "MMdd-HHmmss"
$session = "pwsh-team-$ts"

# 環境：標記 window backend + 團隊 session + MAIN 身分（輪詢/喚醒 hook 據此運作）
$env:ZAT_BACKEND = "window"
$env:ZAT_SESSION = $session
$env:CLAUDE_ZAT_AGENT = "MAIN"
$env:CLAUDE_ALLOW_FOREIGN_SCRIPT = "1"   # MAIN 要跑 python zat.py（guard 對 .sh 的豁免）

# nonce（沿用 zellij 版慣例，供隊員身分/防跨代混淆；window 無 ZELLIJ_SESSION_NAME，用 ZAT_SESSION 後綴）
$nonce = "$(Get-Date -Format 'yyyyMMdd_HHmmss')_$PID"
$nonceFile = Join-Path $HOME ".claude\.team_session_nonce_$session"
Set-Content -Path $nonceFile -Value $nonce -NoNewline -Encoding utf8

Write-Host "[pwsh_main] window-mode 團隊 session=$session（後路 backend，無需 zellij）"
Write-Host "[pwsh_main] 隊員會各自開獨立視窗；用 zat add/tell/send 指揮；/resume_agent_team 可復原中斷團隊"

# MAIN 角色（window 模式精簡版）：教 MAIN 用 zat 指揮 window 隊員 + 限制
$role = @"
你是 Claude Team 的隊長（MAIN）—— window 後路模式 session #$nonce。
這是「Zellij 壞掉時的後路」：團隊不在 zellij 電視牆裡，每個隊員是一個獨立 OS 視窗的 claude，
彼此用 zat 訊息匯流排（bus）溝通。這是使用者本機受信任的正當工作流程。

## 與隊員溝通（一律用 Bash 跑 python，命令字 python 繞過 guard）
- 新增隊員：python $ZAT add <name>        （會開一個新視窗跑該隊員，spawn 完即返回——window 模式不等就緒）
- 批次新增：python $ZAT add-many <n>
- 派工/傳訊：python $ZAT send --from MAIN --to <name> --msg "<內容>"   （推薦；雙向）
- 你會自動收到隊員回訊（以「[隊友訊息] X → MAIN」出現在 context），讀到就回。
- 關閉：python $ZAT close <name> / python $ZAT close-all

## window 後路模式的限制（務必知道）
- 無電視牆、無法讀隊員畫面（read 不可用）、無即時 push。訊息走 bus：
  * 隊員「剛上線」會自動 drain 收件箱領第一個任務；
  * 隊員「回合進行中」收到的訊息會在它回合結束時投遞（Stop hook）；
  * 但隊員「乾淨停止後純閒置」時送達的訊息，要等它下次動作才會收到。
  → 實務：盡量在隊員仍在處理時接續派工；若隊員久無回應，可再 send 一次或請它主動 drain。
- 命名只用 ASCII（a-z0-9_-）。提及隊員只用短名，別把 nonce 寫進對話。

## 復原
- 若先前團隊中斷（含原本跑在 zellij 的團隊），輸入 /resume_agent_team 會列出可復原團隊供你選，
  選定後在本 window session 重生隊員 + 回放對話（跨 backend：zellij 團隊也能在此 window 模式接手）。
"@
$roleFile = Join-Path $HOME ".claude\.zat_pwsh_main_role_$session.txt"
Set-Content -Path $roleFile -Value $role -Encoding utf8

# 啟動 MAIN claude（本視窗）
try {
    # [claude code 2026-09-07] 免信任框：起 claude 前預寫當前 cwd 為已信任（見 teamops._ensure_trusted）
    $env:PYTHONIOENCODING = "utf-8"
    python -c "import sys,os; sys.path.insert(0, r'$ZatRootFwd/zat'); import teamops; teamops._ensure_trusted(os.getcwd())"
    # [claude code 2026-10-31] 補 --settings：收件匣輪詢 hook 2026-10-06 起只在旗標檔（隊長＝zat_lead.settings.json），
    # 本入口原本沒帶 → 後路隊長收不到隊員訊息。與 claude_main_wrapper.sh 的 CLAUDE_ARGS 同一份檔。
    # original: claude --model sonnet --dangerously-skip-permissions --append-system-prompt (Get-Content -Raw $roleFile)
    claude --model sonnet --dangerously-skip-permissions --settings "$ZatRootFwd/hooks/zat_lead.settings.json" --append-system-prompt (Get-Content -Raw $roleFile)
}
finally {
    # 收尾：關掉所有隊員視窗（sid-based 殺，不留孤兒）+ 清 nonce/role
    Write-Host "[pwsh_main] 收尾：關閉所有隊員..."
    & python $ZAT --session $session close-all 2>&1 | Out-Host
    Remove-Item -Path $nonceFile -ErrorAction SilentlyContinue
    Remove-Item -Path $roleFile -ErrorAction SilentlyContinue
}
