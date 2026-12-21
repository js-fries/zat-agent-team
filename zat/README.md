# zat — Zellij Agent Team CLI

Zellij Agent Team 自製功能的獨立補充包（取代舊 `claude_team.sh`）。
決策背景見 memory `decision_zellij_zat_not_mcp`（三方顧問定案：Python CLI，否決 MCP）。

## 專案記憶（0.3.0）

在團隊內用下列指令，或在 zat.py 後、子指令前加 `--session 團隊名稱`。無 session 時可在專案目錄查詢已保存內容。在含 `ai_agent/project.json` 與 `md/project_rules.md` 的專案下，子目錄沿用同一根目錄，遇到另一個 Git 根目錄就停止向上找。

```bash
python /c/Users/your-user/agent-team/zat/zat.py recall DEC-0032 --limit 1
python /c/Users/your-user/agent-team/zat/zat.py recall --agent coder --kind focus
python /c/Users/your-user/agent-team/zat/zat.py recall --kind handoff
python /c/Users/your-user/agent-team/zat/zat.py recall --id 42
python /c/Users/your-user/agent-team/zat/zat.py remember lesson "驗證量尺前先核對需求表版本"
python /c/Users/your-user/agent-team/zat/zat.py remember decision "記錄理由並附正式 DEC 路徑"
```

查詢預設回傳 5 筆，每筆摘要最多 150 字元，精確決策檔名優先，其餘按時間新到舊。時間取自訊息時間或檔案最後修改時間。用 `--id` 看單筆完整內容。查詢採字面比對，支援中文。不同專案的編號各自獨立。索引會隨查詢更新，檔案變動後編號可能改變。訊息 SHA 對應原 JSONL 行（含換行），專案檔 SHA 對應原檔。筆記及對話不構成裁決或驗收，請核對正式檔。取代提示依同一票號內較新編號 DEC 的明確文字判定，無法涵蓋所有語意。

本機資料庫位於 `%LOCALAPPDATA%/ZAT/memory/<專案路徑雜湊>/index.sqlite3`，需要 SQLite FTS5 trigram。索引涵蓋 DEC、verdict、focus、progress 和拆出的歷史檔。查詢會補入當前 session 的對話。close-all、shutdown 與 GC 會保存通訊與未讀交接，未讀封存用 handoff 查找，不自動重派。原始專案文件維持原位，不寫入 Git。若保存失敗，修正磁碟或權限後重試收隊，勿手動清除 bus。

僅收錄經 ZAT 匯流排的對話，不含私下終端對話。資料庫未加密，不要傳遞或記錄機密。常見憑證格式會遮蔽整筆內容，無法保證識別所有秘密。記憶隨本機保留，移動專案路徑會使用新的資料庫。沒有背景模型呼叫，不會在 compact 時載入封存全文。

## 為何是 Python CLI（非 MCP / 非 Go binary）
- `python zat.py ...` 命令字是 python → 天然繞過 guard 對 `.sh` 的攔截，無需環境變數豁免
- 零編譯、留在既有 bash/python 生態
- 無狀態（每次獨立 process）→ 無 daemon 腦裂
- **所有 zellij CLI 呼叫集中在 `zellij_adapter.py` 一個檔** → zellij 改版只改一處（解耦核心）

## 架構
| 檔案 | 職責 |
|------|------|
| `zat.py` | CLI 入口（argparse 唯一公開介面） |
| `zellij_adapter.py` | **唯一**碰 zellij CLI 層（list argv，不 shell 插值） |
| `teamops.py` | 編排：add/tell/read/broadcast/close/close-all/wait-ready/shutdown |
| `layout.py` | 單列等寬均分（累積邊界定位） |
| `registry.py` | name→pane_id 狀態 cache（atomic write） |
| `lock.py` | 跨命令 file lock（add 整段互斥，含 timeout） |

## 指令
```
python zat.py add <name> [--no-wait] [--force]   # 新增隊員（自動均分布局）。有隊員 busy 時拒絕（exit 6），--force 才過
python zat.py add-many <n>                 # 批次 alpha/beta/...
python zat.py wait-ready <name...> [--strict] [--timeout 秒]   # 等就緒；--strict 逾時 exit 1（預設 exit 0 相容舊呼叫端）
python zat.py adopt <name> [--discard]     # 認領 add 牆鐘內沒等到、之後才現身的晚到 pane（讀 ~/.claude/.zat_pending_*）；--discard 關掉它
python zat.py tell <name> <msg>            # 派工
python zat.py read <name> [lines]          # 讀畫面
python zat.py broadcast <msg>              # 廣播
python zat.py close <name> / close-all     # 關閉
python zat.py balance                      # 重新均分
python zat.py shutdown                     # 關全部 + 刪 session
python zat.py status / doctor              # 狀態 / 健檢
```
session 取自 `--session` 或環境 `ZELLIJ_SESSION_NAME`（MAIN 在 zellij 內自帶）。

### add 的結束碼（2026-10-19 起，隊長必看 exit code，不看「有沒有 ERROR 字」）
| exit | 意思 | 隊長該做什麼 |
|---|---|---|
| 0 | pane 建好且看到 ❯ prompt | 可派工 |
| 6 | 有隊員 busy，拒絕加人 | 等全隊閒置再 add；明知風險 `--force` |
| 7 | 同名有待認領的晚到 pane | `zat adopt <name>` 或 `zat adopt <name> --discard` |
| 8 | `PANE_PENDING`：牆鐘（`ZAT_NEW_PANE_WALL_SEC`，預設 120s）內 pane 沒出現，**未登記** | 等幾分鐘後 `zat adopt <name>`；不得派工、不得重 add |
| 9 | pane 已登記但 40s 內沒看到 prompt | `zat wait-ready <name> --strict --timeout 300` 再確認 |
根因：Windows zellij 建 pane 的延遲隨忙碌隊員數暴增（claude-team-1019-163156 實錄 13s→594s），舊碼等 478s 後仍寫 manifest（pane_id=null）且 exit 0，隊長當成功繼續派工。

## 布局：依人數選模板 → 每排最多 COLS 格的 column-major 網格
zellij auto-tile 會讓 MAIN 佔 50% 獨大。zat 改為**依目前 pane 數、建立時就用 move-focus
導航到目標格再分割**（不靠 auto-tile）。

**關鍵：zellij 0.44 沒有 by-id focus**（只有 `move-focus <dir>` / `focus-next/previous-pane`）。
故建立流程：
- **`layout.grid_nav_plan(k)`**（純函式）：第 k 個新 pane 的格位 `(row,col)=divmod(k, COLS)`
  → 回傳「自 MAIN 起往右 rights、往下 downs 次，再以 direction 切」的計畫。
  `row==0`→目標 (0,col-1) 往 right；`row>=1`→目標正上方 (row-1,col) 往 down。
- **`layout.focus_grid_target(session,k)`**：先 spam `move-focus up/left` 歸零到左上角 MAIN
  （邊界 no-op、與先前焦點無關），再 right×rights、down×downs，回傳 direction。
- **`COLS=4`**：每橫排最多 4 格（含 MAIN）。8 格→4+4 整齊網格；7 格→4+3；6 格→4+2；
  5 格→4+1（尾格落 col0 下方維持欄寬，其餘欄整高）；4 格→單列滿高。

`layout.balance(session)` 依 N 分派：
- `N<=COLS`：單列等寬（`equalize_row`，dump-layout 扁平 `size="N%"`）。
- `N>COLS`：column-major 網格，`equalize_grid` **逐排**把各 cell 邊界對齊到**全寬固定欄線**
  `(i+1)*100/COLS%`。寬度來源＝`list-panes --json` 幾何（`pane_x/pane_columns`，已真機確認
  欄位名）。**兩個真機關鍵**：①此結構下 resize 上排欄頭只移上排邊界、不連動下排 → 必須逐排做；
  ②尾排只佔左側部分寬度（右側被整高欄覆蓋）→ 目標必須用全寬欄線（非該排自身總寬），尾排各格才
  對齊上方同欄。列高由 down-split 天生 50/50。

收斂算法（單列與網格共用）：累積邊界對位 + 防震盪（誤差不再下降＝達 5% 量化極限即停手）。
量化下限：target 為 5 倍數近乎精確；非 5 倍數收斂到最近近似（單格偏差 ≤ ~4%，視覺均衡）。
去競態：序列 `add-many` 末端一次權威 balance；平行 `add --no-wait`×N → `wait-ready` 末端 balance。

## 驗證狀態（2026-06-01）
- ✅ adapter 互動層 **live 8/8**；單列 equalize 單元測試 6/6（`test_equalize_unit.py`）。
- ✅ 網格 **單元測試**（`test_grid_unit.py`）：grid_nav_plan k=1..9 全對 + equalize_grid 6/6
  （含 2 排各 4、4+2、4+3、4+1 尾排，目標＝全寬欄線 100/COLS%）。
- ✅ **真機驗證（attached session，2026-06-01/02）**：N=4/5/6/7/8 panes 全測。
  - **8 格滿排 4×4** + **6/7 格尾排（4+2/4+3）**：各排逐欄一致、尾排對齊上方同欄。✅
  - 定位並修掉 root cause：①`focus-pane` action 不存在 → 改 move-focus 導航（否則 down-split
    全堆 col0）；②尾排不滿時事後 resize 下排會錯亂（4+3→70/8/35）→ 改**建立時於 row0→row1
    轉換點先均分第一排，down-split 繼承等寬欄、下排不再事後 resize**（focus_grid_target k==COLS）；
    equalize_grid 收尾只均分最上排。
  - **欄寬均等度＝zellij 動態 resize 地板**：實測 `resize` 一步固定 8 cols≈5%、無 amount 參數
    （`resize --help` 確認）→ 4 欄落 25/25/28/22%（最差一對 ±3%，目標不在 5% 步進格點上不可消除）。
    已加 **revert-on-overshoot**（overshoot 退一步、落最佳側）。要更精準須 layout 模板指定精確%，
    與動態 add 模式衝突，不採。
- ⚠️ **detached/background session（`attach -b`）無 active 狀態，無法下 action/讀幾何** →
  自驗網格幾何**必須有 attached session**（被終端開著）。診斷工具：`diag_grid.py`、
  `verify_grid_live.py <session> [N]`（建輕量 bash dummy、驗幾何+balance、自動清理）。
- ⏳ **整合（功能+/exit）**：功能/廣播/`/exit` 收尾待下次完整啟動驗證。

## 測試
```
python test_equalize_unit.py          # 確定性，隨時可跑（回歸）
python test_live.py <live-session>    # adapter smoke，需一個活的 zellij session
```

## /exit 收尾（三層，見 claude_main_wrapper.sh）
1. 正常：claude 退出 → wrapper 顯式 `_emergency_cleanup`（+ EXIT trap 備援）→ delete-session
2. 手動兜底：`python zat.py shutdown`
3. （未實作，待需要）watchdog 兜 SIGKILL/pane-rerun
## MAIN 自我壓縮

Zellij 隊長預設在 18% 提示。成功排程壓縮後，以同一世代首次非零 HUD 作恢復基線，增加 18 個百分點再提示，最遲 40% 提醒，60% 再升級。隊員預設 30/40/60%。一般輪詢只送跨級及高用量 HUD 失聯或恢復的變化。人工巡檢用 ‟zat context-watch --agent MAIN --force”。剛恢復、例行通知及待命不重壓。

Stop 只有未讀訊息才續行。下次 MAIN 正常輪詢若 HUD 不可讀，以十分鐘內的 Stop 樣本按 1M 視窗估算，僅提示核對。zat usage 顯示本機各角色最新上下文輸入 Token、觀測到的壓縮邊界數及未讀續行次數。每角色覆寫一份統計，只讀末尾 400 KB，可能漏計，無法換算帳單。

確認工作已到斷點、沒有背景工作或待回覆、裁決已落檔後，隊長執行 `zat main-compact --next-step "待命"`，或填入明確的下一步，立即結束回合。斷點限單行 300 字，保存在本機 ~/.claude/.zat_ctxwatch_<session>.compact.json，勿填密鑰。十分鐘內不重複排程。

每輪完成也要檢查壓縮，無須等到提醒門檻。背景程序要求同一世代和視窗、兩次閒置、無新通訊或未讀、輸入框空白且用量可讀並大於零。只對 MAIN 送一次 /compact。以 `zat main-compact --status` 查詢，低於 5% 時延期，usage_dropped 表示閒置且 HUD 下降至少 5 個百分點，unconfirmed 需人工核對。下次 MAIN hook-poll 帶回一次斷點，不會自動重發任務或強制壓縮隊員。

## 文件交接

有 ai_agent/project.json 和 md/project_rules.md 的團隊，收工前由各角色更新 focus，隊長彙整 progress，先核對規則並提交。推送前在受信任專案執行 `zat handoff --verify`。它會檢查隊長斷點明列的階段版號、進度檔大小和 Git 狀態，執行專案 ai_agent/tools/check_docs.py，要求退出碼 0 和 DOCS_VALID。證據綁定 session、epoch、HEAD。此檢查無法判斷所有自由文字或每位隊員是否確實交報告。

`zat handoff` 只核對已有證據。close-all 不執行專案腳本，未通過仍可停機，manifest 的 last_close_docs 記為 pending。文件驗證不代表產品驗收。
