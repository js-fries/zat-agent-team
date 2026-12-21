# ZAT Excel 自動模式

手動 Resume 成功後，主責呈現狀態並問一次。可選「關閉 CPLD 自動模式」「進入 CPLD 自動模式」「進入 CPLD 自動模式＋隊長強制裁決」。在專案內可省略 CPLD。未選不改。一般自動模式遇未決問題可問。已開啟時，單說「隊長強制裁決」由 MAIN 自行裁決並記錄，只有環境故障排除後仍無法測試的 INVALID 才停問。FAIL 和測試程式問題要自行修正重測。解除隊長強制裁決回一般自動。退出自動會清除委任。自動壓縮不問，未設定專案不會自動接單。

預設關閉。需要 Python 3.11+、requests、openpyxl、filelock、Windows 工作排程器及運作中的 ZAT 團隊。依專案在 ~/.claude/zat-auto/<profile>/ 建立 profile.json 與 RUNBOOK.md。不要將設定、憑證、附件、收據放進 Git。

| profile.json 欄位 | 用途 |
| --- | --- |
| cwd、docs、project | ZAT 工作目錄、需求表資料夾及含 docs.requirement_xlsx 的 JSON 絕對路徑 |
| origin、issue、ee | Jira HTTPS 來源、單一工單及 EE author.name |
| credentials | 既有憑證檔路徑，含 Token 欄位 |
| prefix | 需求表檔名前綴，後接 MMDD、可選底線加數字或單一字母、.xlsx |
| phrase | 唯一口令，需含「自動模式」，不含空白 |
| dual_jed | 啟用雙版 JED 時需使用對應的 deliverables、ai_agent/_handoff 與 verdicts 結構 |

1. 在 ZAT 根目錄執行 python zat/zat.py auto PROFILE seed。登記的 Excel 需能與 EE 已上傳的同名檔核對。seed 只做一次，後續依附件建立時間及 ID 接續。
2. pwsh -NoLogo -NoProfile -WindowStyle Hidden -File scripts/register_zat_auto.ps1 PROFILE。每十分鐘獨立 tick，僅登入中運行。關閉時 tick 直接退出。查 Get-ScheduledTaskInfo ZAT-Auto-PROFILE 與 auto PROFILE status 中的 checked、error。無單和網路錯誤不通知模型。排程失敗下輪重試。團隊重啟或切換 epoch 時需重新指定正確 session 執行 on。
3. 由本人在 MAIN 單獨輸入進入或退出加口令。也可用 python zat/zat.py --session SESSION auto PROFILE on 或 off。開啟時會立即掃描。off 停止接單與發布，不會殺掉執行中的外部工具。
4. 在 RUNBOOK.md 寫清楚停工確認、版本落地、裁示、驗證與交付規則。MAIN 先核實舊版已停止，執行 auto PROFILE accept N，N 為 generation。更新 docs 與 project 後執行 guard N。每次發布前都要 guard，若版本變更，立刻停舊版並確認遠端工具停妥。輪詢不強行中斷 MAIN 或已發出的請求。
5. 用 publish N comment.txt file.zip ... 交付，留言須含代筆標頭、來源檔名、完整 SHA256 與每份 ZIP 的 [^檔名.zip]。附件同名不同內容會被拒絕。同日追加最新代筆留言。done N 重新核對收據才結案。不得自動切狀態。重啟後用 status 及本地收據續工。
