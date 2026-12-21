# ZAT 維護流程

在 agent-team 根目錄執行 `python scripts/zat_version.py`。將輸出的 ZAT 版號、基準標籤、HEAD 與工作區狀態寫入交接紀錄。根目錄 VERSION 僅供 Zellij 使用。

- 更新前核對使用者指定的版本和本機結果。若輸出未對齊，先查看 `git status --short`、`git diff HEAD` 和 `git log --oneline <基準標籤>..HEAD`。標籤缺失時先查版本紀錄和本機歷史。保留現有修改，勿把未發版的工作誤認為原版。
- 發版時依相容性選擇主版、次版、修訂版。同步更新 zat/zat.py 的 --version 與 CHANGELOG.md，記載前版、行為差異、驗證範圍、限制和回退點。未發版的中間提交沿用基準版號，以提交雜湊區分。
- 執行 `python zat/run_zat_unit_tests.py` 及相關功能測試。提交後用 `git tag -a zat-vX.Y.Z -m "ZAT X.Y.Z"` 建立本機標籤，不移動已發布標籤。再次執行版本核對工具，交接時列出版本、提交、結果及未測項目。
- 回滾時先核對目標與待撤銷提交。優先使用 git revert 保留歷史，回滾後重新驗證並以新版本記錄。不要覆蓋使用者工作區。
