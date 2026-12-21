"""單元：resume 混合崩潰 + 冪等（盲點③，2026-06-30 顧問交叉點名）。

驗證兩個 resume 不變量（不碰 zellij/真 claude，注入 FakeBackend）：
- **混合崩潰**：Lead 死、某 window 隊員還活著 → resume 只重生「死的」，活的略過（不誤殺、不重複）。
- **冪等**：`/resume_agent_team` 連打兩次 → 第二次不產生重複隊員 / 重複 spawn。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bus
import manifest
import registry
import teamops
import backend as _backend

SESS = f"__residem_{os.getpid()}"
_fail = 0


def check(c, m):
    global _fail
    print(("  [PASS] " if c else "  [FAIL] ") + m)
    if not c:
        _fail += 1


class FakeBackend:
    """可控 live_names 的假 backend：spawn 記錄呼叫並把該員加入 live。"""
    def __init__(self):
        self.spawned = []
        self._live = set()

    def name(self):
        return "window"

    def capabilities(self):
        return _backend.BackendCaps(delivery_mode="pull", can_observe_state=False,
                                    can_capture_output=False, can_force_interrupt=False,
                                    can_tile=False)

    def set_live(self, names):
        self._live = set(names)

    def live_names(self):
        return set(self._live)

    def spawn_agent(self, spec):
        self.spawned.append(spec.agent_id)
        self._live.add(spec.agent_id)   # spawn 後該員視為在線
        return _backend.AgentHandle(backend="window", agent_id=spec.agent_id,
                                    runtime_id="9999", session_id=spec.session_id, pid=9999)

    def balance(self):
        return None


fake = FakeBackend()
_orig_list = teamops.zj.list_sessions
_orig_mcp = teamops._active_mcp_flag

try:
    bus.clear(SESS)
    p = manifest.path(SESS)
    if os.path.exists(p):
        os.unlink(p)
    registry.clear(SESS)

    # 建一個 active manifest：alpha + beta，皆 window backend
    manifest.ensure_team(SESS, cwd="C:/work", bus_dir=bus._dir(SESS), backend="window")
    manifest.record_teammate(SESS, "alpha", session_id="sid-alpha", model="sonnet")
    manifest.record_teammate(SESS, "beta", session_id="sid-beta", model="sonnet")
    bus.log_convo(SESS, "MAIN", "alpha", "你做 A 模組")
    bus.log_convo(SESS, "MAIN", "beta", "你做 B 模組")

    # 注入 fake backend + 樁掉外部依賴
    teamops._BE_CACHE[SESS] = fake
    teamops.zj.list_sessions = lambda: [SESS]
    teamops._active_mcp_flag = lambda: ""

    # 混合崩潰現場：alpha 還活、beta 死
    fake.set_live({"alpha"})

    rc1 = teamops.resume(SESS, from_session=SESS)
    check(rc1 == 0, "第一次 resume 回傳成功（有重生隊員）")
    check(fake.spawned == ["beta"], f"只重生死掉的 beta（實際 spawn={fake.spawned}）")
    check("alpha" not in fake.spawned, "活著的 alpha 未被重生（不誤殺/不重複）")

    # 冪等：再打一次。此時 alpha+beta 都在線。
    rc2 = teamops.resume(SESS, from_session=SESS)
    check(fake.spawned == ["beta"], f"第二次 resume 不再 spawn（仍 {fake.spawned}）—— 冪等")

    # manifest 不應出現重複隊員
    tm = manifest.load(SESS).get("teammates", {})
    check(set(tm.keys()) == {"alpha", "beta"}, f"無重複隊員（{sorted(tm.keys())}）")
    check(tm["beta"].get("session_id") and tm["beta"]["session_id"] != "sid-beta",
          "beta 記錄了新 session_id（舊的已失效）")

finally:
    teamops.zj.list_sessions = _orig_list
    teamops._active_mcp_flag = _orig_mcp
    teamops._BE_CACHE.pop(SESS, None)
    bus.clear(SESS)
    registry.clear(SESS)
    pp = manifest.path(SESS)
    if os.path.exists(pp):
        os.unlink(pp)
    import glob
    for rf in glob.glob(teamops._role_path(SESS, "*")):
        try:
            os.unlink(rf)
        except OSError:
            pass

print()
print("全部通過 ✅" if not _fail else f"{_fail} 項失敗 ❌")
sys.exit(1 if _fail else 0)
