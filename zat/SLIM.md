# ZAT 精簡協議

從 ZAT 0.1.0 起，新團隊及正常恢復的隊員預設使用精簡協議。既有 pane 不會自動取得新的角色指令和 PATH，請避免在同一團隊混用版本。

| 選項 | 行為 |
| --- | --- |
| `ZAT_REPLY_HINT=full` | 0.2.0 起新增和恢復的角色預設使用完整 Python 指令。明確設定 short 僅影響角色文字。每則訊息的回覆提示固定使用完整指令，避免依賴收件者 PATH。 |
| `ZAT_REPORT=l1` | 隊員存完整報告後回傳一行摘要。隊長對 P0/P1 追讀全文，其他等級抽查。這是提示規則，沒有自動稽核。 |
| `ZAT_ACK=on` | CLI 的 tell 預設要求回執。send 和 broadcast 保持原有行為。 |

如需舊版，在啟動團隊前設定以下環境變數並確保派工程式也繼承設定。三項可獨立切換。

```bash
export ZAT_REPLY_HINT=full ZAT_REPORT=full ZAT_ACK=off
```

## 派工預設靜默接單

在具有團隊 session 的 Git Bash 中執行以下命令。

```bash
python /c/Users/your-user/agent-team/zat/zat.py tell coder '檢查測試結果'
python /c/Users/your-user/agent-team/zat/zat.py acks
```

派工會印出 task_id。隊員依派工提示執行 `ack <task_id>`，從 CLAUDE_ZAT_AGENT 取得身分。紀錄在該 session 的 bus 目錄 receipts 下，時間採 Unix 秒。pending 表示尚無接單確認，不能據此推斷是否已投遞。failed 表示派工回傳失敗。accepted 僅表示接單，完成仍須回報。跨 session 恢復後先查原 session 紀錄。純通知可用 `tell --no-ack`。若環境已關閉回執，可用 `tell --ack` 單次開啟。
