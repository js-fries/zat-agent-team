# ZAT — Zellij Agent Team

ZAT（Zellij Agent Team）是一套讓 Claude Code agent team 在 Zellij 終端多工器上運作的「掛載式」實作，與 zellij binary 解耦，升級 zellij 不會洗掉設定。它提供固定前綴的訊息收發、隊長巡邏、斷點自壓縮與以重建為基礎的團隊恢復，讓多個 agent 在同一個終端工作區裡長期協作。

## 先決條件：先下載 Zellij

ZAT 掛載在 Zellij 上運作，**使用前請先下載並安裝 Zellij**：

- 官方下載：[zellij.dev](https://zellij.dev)（或 GitHub `zellij-org/zellij` 的 releases）
- 本套件已驗證相容的 Zellij 版本：**0.45.1**（見 `VERSION`）
- 若 Zellij 不在預設路徑，請設定環境變數 `ZAT_ZELLIJ` 指向 zellij 執行檔

更新 ZAT 前請先讀 [版本核對流程](AGENTS.md)，執行 `python scripts/zat_version.py`。歷次變更見 [版本紀錄](CHANGELOG.md)。

## 目錄結構

| 路徑 | 說明 |
|------|------|
| **scripts/** | 主 wrapper、隊員管理、版本檢查、更新腳本 |
| **hooks/** | Claude Code hooks 實作（被 `.claude/` 的 shim 轉發） |
| **layouts/** | zellij layout（**claude-solo.kdl**） |
| **lib/** | 共用 helper（**zj_action.sh** 封裝 action API） |
| **smoke-test.sh** | 驗證 zellij + 套件相容性 |
| **VERSION** | 已驗證相容的 zellij 版本 |
| **.backup/** | zellij binary 備份（更新失敗自動回滾用） |

## 引用關係

- **layout claude-solo.kdl** 直接 call `agent-team/scripts/claude_main_wrapper.sh`
- **`.claude/settings.json`** 的 hook 路徑仍指向 `.claude/`，那邊是 shim，exec 到 `agent-team/hooks/`
- **`.claude/zellij/layouts/`** 這個位置已淘汰，實機 layout 在 agent-team/layouts/（從 `~/.config/zellij/layouts/claude-solo.kdl` 改引到這）

## 更新 zellij

```bash
bash /c/Users/your-user/agent-team/scripts/zellij_update.sh
```

會：備份 binary → 下載新版 → 替換 → smoke test → **失敗自動回滾**。

## 啟動時版本提示

**claude_main_wrapper.sh** 啟動時背景呼叫 **version_check.sh**（每日最多一次），有新版只印黃色通知不阻塞。

## 恢復設定

若 `.claude/` 的 shim 被洗掉，重建 shim：

```bash
bash /c/Users/your-user/agent-team/scripts/install_shims.sh
```
