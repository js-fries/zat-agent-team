中文 | [English](#english)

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

## 引用關係

- **layout claude-solo.kdl**（`layouts/`）的 pane 直接 call `scripts/claude_main_wrapper.sh`。zellij 以名稱解析 layout，實際讀取位置是 zellij 的 layout 目錄（`~/.config/zellij/layouts/`）——使用前先把 `layouts/claude-solo.kdl` 複製或 symlink 到該目錄；**`.claude/zellij/layouts/`** 這個位置已淘汰
- **`.claude/settings.json`** 的 hook 路徑指向 `.claude/` 下的 shim（由 `scripts/install_shims.sh` 建立），shim 再 exec 到本 repo 的 `hooks/`
- 路徑不寫死部署位置：shell 腳本以自身位置推導 repo 根目錄（環境變數 `ZAT_ROOT` 可覆寫），使用者層級的狀態檔一律走 `$HOME/.claude/`

## 更新 zellij

```bash
bash scripts/zellij_update.sh
```

會：備份 binary → 下載新版 → 替換 → smoke test → **失敗自動回滾**。

## 啟動時版本提示

**claude_main_wrapper.sh** 啟動時背景呼叫 **version_check.sh**（每日最多一次），有新版只印黃色通知不阻塞。

## 恢復設定

若 `.claude/` 的 shim 被洗掉，重建 shim：

```bash
bash scripts/install_shims.sh
```

---

<a name="english"></a>

# ZAT — Zellij Agent Team (English)

ZAT (Zellij Agent Team) is a "mount-on" implementation that lets a Claude Code agent team run on the Zellij terminal multiplexer. It is decoupled from the zellij binary, so upgrading zellij does not wipe its configuration. It provides fixed-prefix message sending and receiving, captain patrols, breakpoint self-compaction, and reconstruction-based team recovery, so multiple agents can collaborate over the long term inside one terminal workspace.

## Prerequisite: Download Zellij First

ZAT runs mounted on top of Zellij. **Please download and install Zellij before use:**

- Official download: [zellij.dev](https://zellij.dev) (or the releases of `zellij-org/zellij` on GitHub)
- Zellij version verified compatible with this package: **0.45.1** (see `VERSION`)
- If Zellij is not on the default path, set the environment variable `ZAT_ZELLIJ` to point to the zellij executable

Before updating ZAT, please read the [version check procedure](AGENTS.md) and run `python scripts/zat_version.py`. See the [changelog](CHANGELOG.md) for past changes.

## Directory Structure

| Path | Description |
|------|------|
| **scripts/** | Main wrapper, member management, version check, update scripts |
| **hooks/** | Claude Code hooks implementation (forwarded by the shims under `.claude/`) |
| **layouts/** | zellij layout (**claude-solo.kdl**) |
| **lib/** | Shared helpers (**zj_action.sh** wraps the action API) |
| **smoke-test.sh** | Verifies zellij + package compatibility |
| **VERSION** | The Zellij version verified compatible |

## Reference Relationships

- The panes of **layout claude-solo.kdl** (`layouts/`) call `scripts/claude_main_wrapper.sh` directly. zellij resolves layouts by name; the actual location it reads from is zellij's layout directory (`~/.config/zellij/layouts/`) — copy or symlink `layouts/claude-solo.kdl` into that directory before use; the **`.claude/zellij/layouts/`** location is deprecated
- The hook paths in **`.claude/settings.json`** point to the shims under `.claude/` (created by `scripts/install_shims.sh`), and the shims in turn exec into this repo's `hooks/`
- Paths never hardcode the deployment location: shell scripts derive the repo root from their own location (the `ZAT_ROOT` environment variable can override it), and user-level state files always live under `$HOME/.claude/`

## Updating zellij

```bash
bash scripts/zellij_update.sh
```

It will: back up the binary → download the new version → replace → smoke test → **automatically roll back on failure**.

## Version Notice at Startup

**claude_main_wrapper.sh** calls **version_check.sh** in the background at startup (at most once per day); when a new version is available it only prints a yellow notice and does not block.

## Restoring the Configuration

If the shims under `.claude/` get wiped, rebuild the shims:

```bash
bash scripts/install_shims.sh
```
