"""resume-list「存活・背景」團隊單元測試（2026-09-23）。

跑：python test_resume_live_unit.py
臨時 HOME 隔離；is_live_fn 與 spawner 皆用假件，不碰 zellij / wt.exe。
"""
import os
import sys
import json
import tempfile
import importlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _fresh():
    tmp = tempfile.mkdtemp(prefix="zat_live_test_")
    os.environ["HOME"] = tmp
    os.environ["USERPROFILE"] = tmp
    import manifest
    importlib.reload(manifest)
    import teamops
    importlib.reload(teamops)
    return manifest, teamops, tmp




def run():
    m, t, tmp = _fresh()
    passed, fail = 0, []

    def check(cond, label):
        nonlocal passed
        if cond:
            passed += 1
        else:
            fail.append(label)

    # 佈置：A 活著(背景)、B 中斷、C 活著但就是目前 session、D closed
    for s in ("A", "B", "C", "D"):
        m.ensure_team(s, cwd=f"D:/proj/{s}")
        m.record_teammate(s, "coder", pane_id="1", session_id="x")
    m.mark_closed("D")
    alive = {"A", "C"}
    live_fn = lambda sess, d: sess in alive  # noqa: E731

    # 1. find_live_background：只有 A
    got = m.find_live_background(list(alive), exclude="C", is_live_fn=live_fn)
    check([c["session"] for c in got] == ["A"], f"find_live_background 只回 A，實得 {[c['session'] for c in got]}")
    check(all(c["status"] == "live" for c in got), "live 列帶 status=live")

    # 2. find_interrupted 不受影響：只有 B
    got_i = [c["session"] for c in m.find_interrupted(list(alive), exclude="C", is_live_fn=live_fn)]
    check(got_i == ["B"], f"find_interrupted 仍只回 B，實得 {got_i}")

    # 3. resume_list：中斷排前、live 排後；kinds 進 choices 檔
    t._is_team_live = live_fn
    t.zj.list_sessions = lambda: list(alive)
    rows = t.resume_list("C")
    check([r["session"] for r in rows] == ["B", "A"], f"順序 中斷→live，實得 {[r['session'] for r in rows]}")
    check([r["status"] for r in rows] == ["interrupted", "live"], "status 欄正確")
    check(t.resolve_pick(1) == "B" and t.resolve_pick(2) == "A", "resolve_pick 映射不變")
    check(t.resolve_pick_kind(1) == "interrupted" and t.resolve_pick_kind(2) == "live", "resolve_pick_kind 映射")
    check(t.resolve_pick_kind(99) == "interrupted", "超界編號退回 interrupted")

    # 4. 舊格式 choices（無 kinds）→ interrupted（向後相容；反例：舊檔被當 live 會對死 session attach）
    with open(t._choices_path(), "w", encoding="utf-8") as f:
        json.dump({"current": "C", "choices": {"1": "A"}}, f)
    check(t.resolve_pick_kind(1) == "interrupted", "舊格式 choices 相容")

    # 5. show_live_cmd：照桌面捷徑「Zellij Claude Team」同一條路（wt.exe → bash -lc → zellij_launcher.sh），
    #    只把 launcher 參數換成 attach <session>
    cmd = t.show_live_cmd("A")
    check(cmd[0].lower().endswith("wt.exe"), f"用 wt.exe 開新視窗，實得 {cmd[0]}")
    check(cmd[3:5] == ["-d", os.environ.get("USERPROFILE") or os.path.expanduser("~")], "-d 帶 USERPROFILE（與捷徑同）")
    check(cmd[5:7] == ["bash", "-lc"], "走 bash -lc（與捷徑同）")
    check(cmd[-1].endswith("zellij_launcher.sh attach A"), f"launcher 參數是 attach <session>，實得 {cmd[-1]}")
    check("--layout" not in cmd[-1], "不得帶 --layout（那會被 launcher 改成 attach --create 新 session）")

    # 6. show_live 成功（沒有既有客戶端）：spawner 被呼叫一次、拿到同一組指令、回 0
    calls = []
    none_finder = lambda s: []  # noqa: E731
    check(t.show_live("A", spawner=lambda c: calls.append(c), client_finder=none_finder) == 0, "spawn 成功回 0")
    check(calls == [t.show_live_cmd("A")], f"spawner 拿到 show_live_cmd 的指令，實得 {calls}")

    # 7. show_live 失敗（wt 不存在等）：回 1、印手貼指令、不炸
    def boom(c):
        raise FileNotFoundError("wt.exe")
    check(t.show_live("A", spawner=boom, client_finder=none_finder) == 1, "spawn 失敗回 1（fail-visible，不掉進 respawn）")

    # 7b. 🔴 一對一硬閘：已有客戶端在顯示 → 拒絕、不 spawn（使用者：禁止鏡像，一團隊一視窗組）
    calls.clear()
    check(t.show_live("A", spawner=lambda c: calls.append(c), client_finder=lambda s: [12345]) == 1, "已有客戶端→回 1")
    check(calls == [], "已有客戶端→絕不 spawn")
    # 7c. 查詢失敗（None）→ fail-closed 也拒絕、不 spawn
    check(t.show_live("A", spawner=lambda c: calls.append(c), client_finder=lambda s: None) == 1, "查不出→回 1")
    check(calls == [], "查不出→絕不盲開")
    # 7d. 預設 finder 是 find_zat_clients（真掃程序；此處只驗它回 list 或 None、不炸）
    real = t.find_zat_clients("no-such-session-zzz")
    check(real is None or real == [], f"不存在的 session 掃出空清單或 None，實得 {real}")
    # 7e. find_zat_clients 的比對：--create 也算客戶端；session 名是前綴不得誤中（靠 regex 邊界）
    import re as _re
    pat = _re.compile(r"\battach\s+(?:--create\s+)?" + _re.escape("A") + r"(?:\s|$)")
    check(bool(pat.search("zellij.exe attach --create A options --default-layout claude-solo")), "attach --create A 命中")
    check(bool(pat.search("zellij.exe attach A")), "attach A 命中")
    check(not pat.search("zellij.exe attach AB"), "attach AB 不算 A")

    # 8. 真實 session 名拼接正確；-w new 強制新視窗（不帶會塞進既有 WT 視窗的 tab，09-23 實錄）
    cmd_x = t.show_live_cmd("claude-team-0921-101240")
    check(cmd_x[-1] == f"{t._ZAT_LAUNCHER} attach claude-team-0921-101240", "真實 session 名拼接正確")
    check(cmd_x[1:3] == ["-w", "new"], f"wt.exe 必帶 -w new，實得 {cmd_x[:3]}")

    # 9. 保護閘：resume --from <活著的團隊> 必須拒絕（否則 rekey+respawn 會拆掉正在工作的團隊）
    #    A 活著；目前 session 是 C（也活著）。拒絕後 A 的 manifest 必須原封不動、C 不得長出 A 的隊員。
    before = json.dumps(m.load("A"), sort_keys=True)
    before_c = json.dumps(m.load("C"), sort_keys=True)
    rc = t.resume("C", from_session="A")
    check(rc == 1, f"resume 活團隊要回 1，實得 {rc}")
    check(json.dumps(m.load("A"), sort_keys=True) == before, "拒絕後 A 的 manifest 原封不動（沒被 rekey）")
    check(json.dumps(m.load("C"), sort_keys=True) == before_c, "拒絕後 C 的 manifest 也原封不動")
    check(os.path.exists(m.path("A")), "A 的 manifest 檔仍在")

    print(f"test_resume_live_unit: {passed} passed, {len(fail)} failed")
    for f_ in fail:
        print("  FAIL:", f_)
    return 0 if not fail else 1


if __name__ == "__main__":
    sys.exit(run())
