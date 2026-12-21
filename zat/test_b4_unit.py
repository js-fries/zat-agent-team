"""單元測試：Phase B4 — manifest backend 欄位 + 跨 backend liveness。"""
import os, sys, time, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import manifest, bus

_fail = 0
def check(c, m):
    global _fail
    print(("  [PASS] " if c else "  [FAIL] ") + m)
    if not c: _fail += 1

PID = os.getpid()
ZJ = f"__b4_zellij_{PID}"
WIN = f"__b4_window_{PID}"
CUR = f"__b4_cur_{PID}"

def _cleanup():
    for s in [ZJ, WIN, CUR]:
        p = manifest.path(s)
        if os.path.exists(p): os.unlink(p)

try:
    _cleanup()

    # 1. ensure_team backend：首次設定同步寫 original_backend + reason=normal
    manifest.ensure_team(ZJ, cwd="C:/w", backend="zellij")
    d = manifest.load(ZJ)
    check(d["backend"] == "zellij", "ensure_team 記 backend")
    check(d["original_backend"] == "zellij", "首次設定同步寫 original_backend")
    check(d["backend_reason"] == "normal", "backend_reason 初值 normal")

    # 2. set_resume_backend：backend 更新、original 不動、reason=fallback
    manifest.set_resume_backend(ZJ, "window", reason="fallback")
    d = manifest.load(ZJ)
    check(d["backend"] == "window", "set_resume_backend 更新 backend")
    check(d["original_backend"] == "zellij", "original_backend 跨 backend 後仍保留")
    check(d["backend_reason"] == "fallback", "backend_reason=fallback")

    # 3. find_interrupted is_live_fn：backend-aware 存活判斷
    manifest.ensure_team(ZJ, backend="zellij")  # 重設 original 不變
    manifest.record_teammate(ZJ, "a", session_id="sz", model="sonnet")
    manifest.ensure_team(WIN, cwd="C:/w", backend="window")
    manifest.record_teammate(WIN, "a", session_id="sw", model="sonnet")

    # is_live_fn：window 團隊靠隊員程序存活（這裡假裝 WIN 的隊員活著、ZJ 的死了）
    def fake_live(sess, data):
        be = data.get("backend")
        if be == "window":
            return sess == WIN   # 假裝 WIN 活
        return False             # 假裝 zellij 團隊 session 都不在了
    cands = manifest.find_interrupted([], exclude=CUR, is_live_fn=fake_live)
    sessions = {c["session"]: c for c in cands}
    check(ZJ in sessions, "zellij 團隊（不在 live）→ 判為中斷")
    check(WIN not in sessions, "window 團隊（隊員存活）→ 不算中斷（backend-aware）")
    check(sessions.get(ZJ, {}).get("backend") == "zellij", "find_interrupted 回傳帶 backend 欄位")

    # 4. 無 is_live_fn → 退回純 zellij session 判斷（向後相容）
    cands2 = manifest.find_interrupted([ZJ], exclude=CUR)  # ZJ 在 live → 不算中斷
    check(all(c["session"] != ZJ for c in cands2), "無 is_live_fn：ZJ 在 live_sessions → 不中斷")
    cands3 = manifest.find_interrupted([], exclude=CUR)     # 都不在 live
    check(any(c["session"] == ZJ for c in cands3), "無 is_live_fn：ZJ 不在 live → 中斷")

except Exception:
    import traceback; traceback.print_exc()
    _fail += 1
finally:
    _cleanup()

print()
print("全部通過 ✅" if not _fail else f"{_fail} 項失敗 ❌")
sys.exit(1 if _fail else 0)
