"""單元測試：隊員排序位 slot + 模型記憶（2026-07-30 實錄兩個症狀）。

症狀 1：resume 後 coder 跑到最後一格（原本該在隊長後第一位）。
  根因：resume 的 spawn 順序＝manifest dict 插入序，而「同名隊員 degraded → 重新 add」
  會把它挪到 dict 尾端，之後每次 resume 都固化在最後。
症狀 2：coder 沒有記得上次用的模型（opus → sonnet）。
  根因：`teamops.add` 簽名硬寫 model="sonnet"，重建同名隊員時把 manifest 的 opus 覆寫成 sonnet；
  之後 resume 的 transcript 偵測讀到的也是 sonnet session，錯誤固化。
"""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

_fail = 0
def check(c, m):
    global _fail
    print(("  [PASS] " if c else "  [FAIL] ") + m)
    if not c:
        _fail += 1

# 沙箱：把 manifest 的檔案根目錄指到暫存夾，不碰真 manifest
_TMP = tempfile.mkdtemp(prefix="zat_slot_test_")
import manifest
manifest._BASE = _TMP
manifest._MLOCK = os.path.join(_TMP, ".zat_manifest.lock")

try:
    S = "test-slot-session"
    manifest.ensure_team(S, cwd=_TMP)

    # 1. 依序建立 → slot 應為 1,2,3
    for nm in ("coder", "tester", "integrator"):
        manifest.record_teammate(S, nm, session_id=f"sid-{nm}", model="sonnet")
    d = manifest.load(S)
    slots = {n: i.get("slot") for n, i in (d.get("teammates") or {}).items()}
    check(slots == {"coder": 1, "tester": 2, "integrator": 3}, f"建立序＝slot 1/2/3（{slots}）")

    # 2. 重現症狀：移除 coder 再重新 add（dict 序變 tester/integrator/coder）
    manifest.remove_teammate(S, "coder")
    manifest.record_teammate(S, "coder", session_id="sid-coder-2", model="sonnet")
    raw_order = list((manifest.load(S).get("teammates") or {}).keys())
    check(raw_order == ["tester", "integrator", "coder"],
          f"dict 插入序確實被打亂（{raw_order}）← 這就是舊 bug 的來源")

    # 3. 但 ordered_teammates 必須把它排回原位（slot 記憶）
    ordered = [n for n, _ in manifest.ordered_teammates(manifest.load(S))]
    check(ordered == ["coder", "tester", "integrator"],
          f"ordered_teammates 依 slot 還原順序（{ordered}）")

    # 4. 全新隊員接在最後
    manifest.record_teammate(S, "newbie", session_id="sid-new")
    ordered = [n for n, _ in manifest.ordered_teammates(manifest.load(S))]
    check(ordered == ["coder", "tester", "integrator", "newbie"], f"新隊員排最後（{ordered}）")

    # 5. 舊 manifest（無 slot 欄）回填時不改變當下觀感順序
    d = manifest.load(S)
    for tm in d["teammates"].values():
        tm.pop("slot", None)
    manifest.save(S, d)
    manifest.record_teammate(S, "coder", status="resumed")   # 觸發回填
    ordered = [n for n, _ in manifest.ordered_teammates(manifest.load(S))]
    check(ordered == ["tester", "integrator", "coder", "newbie"],
          f"無 slot 舊檔按當下 dict 序回填、不亂跳（{ordered}）")

    # 6. set_slot 手動改位
    manifest.set_slot(S, "coder", 1)
    ordered = [n for n, _ in manifest.ordered_teammates(manifest.load(S))]
    check(ordered[0] == "coder", f"set_slot 把 coder 拉回第一格（{ordered}）")
    check(len(set(ordered)) == 4 and len(ordered) == 4, "set_slot 後不重複、不遺漏隊員")

    # 7. record_teammate 不得被外部 fields 覆寫 slot（保護排序穩定）
    before = manifest.load(S)["teammates"]["coder"]["slot"]
    manifest.record_teammate(S, "coder", slot=99, status="resumed")
    after = manifest.load(S)["teammates"]["coder"]["slot"]
    check(before == after, f"record_teammate 不吃外部 slot 覆寫（{before}=={after}）")

    # ---- 模型記憶 ----
    import teamops
    calls = []
    _orig_impl = teamops._add_impl
    teamops._add_impl = lambda session, name, model=None, no_wait=False, work_dir=None: (
        calls.append((name, model)) or 0)
    try:
        manifest.record_teammate(S, "coder", model="opus")
        teamops.add(S, "coder")                       # 不指定 → 該沿用 opus
        check(calls[-1] == ("coder", "opus"), f"未指定 model 時沿用 manifest 記憶（{calls[-1]}）")
        teamops.add(S, "coder", model="haiku")        # 顯式指定 → 優先
        check(calls[-1] == ("coder", "haiku"), f"顯式 model 優先於記憶（{calls[-1]}）")
        teamops.add(S, "brandnew")                    # 沒記憶 → sonnet
        check(calls[-1] == ("brandnew", "sonnet"), f"查不到記憶退回 sonnet（{calls[-1]}）")
        manifest.record_teammate(S, "dirty", model="not-a-model")
        teamops.add(S, "dirty")                       # 髒值 → 不採用
        check(calls[-1] == ("dirty", "sonnet"), f"manifest 髒 model 不採用、退 sonnet（{calls[-1]}）")
    finally:
        teamops._add_impl = _orig_impl

    check("/mcp" in teamops.SLASH_WHITELIST, "/mcp 已加入可注入白名單（供 pane 內驗 MCP）")

except Exception:
    import traceback
    traceback.print_exc()
    _fail += 1

print(("FAIL: %d" % _fail) if _fail else "ALL PASS")
sys.exit(1 if _fail else 0)
