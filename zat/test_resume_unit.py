"""resume 純邏輯單元測試：_compose_briefing（不對稱恢復簡報）+ _migrate_bus（bus 遷移強化）。

跑：python test_resume_unit.py
不啟動 zellij；_migrate_bus 用臨時目錄改寫 bus._BASE 隔離。
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import teamops
import bus


def run():
    passed = 0
    fail = []

    def check(cond, label):
        nonlocal passed
        if cond:
            passed += 1
        else:
            fail.append(label)

    # ── _compose_briefing ──────────────────────────────
    roster = [("alpha", "sonnet", "resumed（已接回）"),
              ("beta", "opus", "degraded（未接回）")]
    unread = [{"from": "alpha", "body": "我做完 step1，等指示"},
              {"from": "beta", "body": "x" * 300}]
    b = teamops._compose_briefing(123, roster, unread)
    check("epoch 123" in b, "briefing has epoch")
    check("alpha" in b and "beta" in b, "briefing lists roster")
    check("degraded（未接回）" in b, "briefing shows degraded status")
    check("2 則" in b, "briefing counts unread")
    check("…" in b, "briefing truncates long body")

    # 空收件箱分支
    b2 = teamops._compose_briefing(1, [("a", "sonnet", "resumed（已接回）")], [])
    check("無未處理回報" in b2, "briefing empty inbox branch")

    # ── _migrate_bus（改寫 bus._BASE 到臨時目錄）──────────
    tmp = tempfile.mkdtemp(prefix="zat_mig_")
    bus._BASE = tmp

    # 來源無 bus → 略過
    r0 = teamops._migrate_bus("noexist-old", "new1")
    check("略過" in r0, "migrate: no source -> skip")

    # 正常 rename：建來源 bus + 一則訊息 + 水印
    bus.append("old-s", "MAIN", "alpha", "hello")
    bus.mark_all_seen("old-s", "MAIN")
    old_dir = bus._dir("old-s")
    check(os.path.isdir(old_dir), "source bus created")
    r1 = teamops._migrate_bus("old-s", "new-s")
    check("已遷移" in r1, "migrate: rename ok")
    check(not os.path.isdir(old_dir) and os.path.isdir(bus._dir("new-s")), "migrate: moved")
    # 水印（.seen）隨之搬遷
    check(os.path.exists(bus._seen_path("new-s", "MAIN")), "migrate: watermark preserved")

    # 目標已存在 → 不整夾覆蓋，但 convo 正本必須合併過去（2026-06-30 bug 修正）
    bus.log_convo("o2", "MAIN", "a", "舊對話", ts=10.0)
    bus.append("n2", "MAIN", "a", "m")   # 目標夾先存在（inbox）
    r2 = teamops._migrate_bus("o2", "n2")
    n2_convo = [m["body"] for m in bus.read_convo("n2")]
    check("合併" in r2 and "舊對話" in n2_convo and os.path.isdir(bus._dir("o2")),
          "migrate: target exists -> convo merged (not lost), 舊夾保留")

    print(f"PASS {passed}/{passed + len(fail)}")
    if fail:
        print("FAIL:", fail)
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    run()
