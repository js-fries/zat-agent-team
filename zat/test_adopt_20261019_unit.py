"""單元測試：晚到 pane 側帳 + adopt + wait-ready --strict + add 忙碌閘（2026-10-19）。

事故（claude-team-1019-163156）：第 7 員 `zat add tb_checker` 在 zellij 高負載下 478s 等不到
pane，舊碼仍寫 manifest（pane_id=null）且回 0，隊長當成功繼續派工；pane 2 分鐘後現身成孤兒。
涵蓋（不碰 zellij/claude，假 backend）：
1. spawn 回 runtime_id=None → 寫 pending 側帳、registry 無此員、回 8。
2. pending 存在時再 add → 回 7。
3. adopt：0 個 pane → 回 2 側帳保留；恰 1 個 → registry 登記、側帳刪除；2 個 → 回 3。
4. adopt --discard → close 被呼叫、側帳刪除。
5. wait_ready 逾時：預設回 0、--strict 回 1。
6. 忙碌閘：有隊員 busy → 回 6；--force → 通過閘（走到 spawn）。
"""
import os
import sys
from types import SimpleNamespace
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import teamops
import registry
import manifest
from backend import BackendCaps

SESS = f"__adopttest_{os.getpid()}"
_fail = 0


def check(cond, msg):
    global _fail
    print(("  [PASS] " if cond else "  [FAIL] ") + msg)
    if not cond:
        _fail += 1


class FakeBackend:
    def __init__(self, runtime_id=None, panes=None, states=None):
        self.runtime_id = runtime_id
        self.panes = panes or {}          # pane_name -> [pid...]
        self.states = states or {}
        self.closed = []
        self.spawned = []
        self.balanced = 0

    def name(self):
        return "zellij"

    def capabilities(self):
        return BackendCaps(delivery_mode="push", can_observe_state=True, can_capture_output=True,
                           can_force_interrupt=True, can_tile=True)

    def spawn_agent(self, spec):
        self.spawned.append(spec)
        return SimpleNamespace(runtime_id=self.runtime_id, agent_id=spec.agent_id)

    def name_matches(self, nm):
        return list(self.panes.get(nm, []))

    def close(self, h):
        self.closed.append(h.runtime_id)
        return True

    def get_state(self, h):
        return self.states.get(h.agent_id, "idle")

    def balance(self):
        self.balanced += 1

    def resolve(self, name, pane_id_hint=None):
        return SimpleNamespace(runtime_id=pane_id_hint or "1", agent_id=name)

    def live_names(self):
        return set(self.states)


# ---- 隔離：不碰 zellij/claude；manifest/registry 走真檔但用測試 session 名，結束清掉 ----
teamops.READY_POLL_TRIES = 1
teamops.READY_POLL_INTERVAL = 0
teamops._ensure_trusted = lambda cwd: True
teamops._assert_spawn_argv_safe = lambda *a, **k: None
teamops._active_mcp_flag = lambda: ""
teamops._poll_ready = lambda s, n, p: False
teamops.zj.rename_pane = lambda pid, name, session=None: SimpleNamespace(returncode=0)
teamops.bus._dir = lambda s: os.path.join(os.path.expanduser("~"), ".claude", f".zat_bus_{s}")


def _cleanup():
    for f in (teamops._pending_path(SESS, "tb_checker"), teamops._pending_path(SESS, "tester"),
              manifest.path(SESS)):
        try:
            os.unlink(f)
        except OSError:
            pass
    registry.clear(SESS)
    teamops._cleanup_session_files(SESS)


def t1_pending_written():
    _cleanup()
    be = FakeBackend(runtime_id=None)
    teamops._BE_CACHE[SESS] = be
    rc = teamops._add_impl(SESS, "tb_checker", model="opus", work_dir=os.getcwd())
    pp = teamops._pending_path(SESS, "tb_checker")
    check(rc == 8, f"pane 未出現 → 回 8（得 {rc}）")
    check(os.path.isfile(pp), "pending 側帳已寫")
    check("tb_checker" not in registry.load(SESS).get("teammates", {}), "registry 無此員（不得當成功）")
    check("tb_checker" not in (manifest.load(SESS).get("teammates") or {}), "manifest 無此員")
    sn = be.spawned[-1].spawn_name
    check(sn and sn.startswith("tb_checker~") and len(sn) == len("tb_checker~") + 8,
          f"spawn_name 帶 nonce（{sn}）")
    return sn


def t2_readd_blocked():
    be = FakeBackend(runtime_id=None)
    teamops._BE_CACHE[SESS] = be
    rc = teamops._add_impl(SESS, "tb_checker", model="opus", work_dir=os.getcwd())
    check(rc == 7, f"pending 存在時再 add → 回 7（得 {rc}）")
    check(not be.spawned, "且未 spawn 第二個 pane")


def t3_adopt(sn):
    be = FakeBackend(panes={})
    teamops._BE_CACHE[SESS] = be
    rc = teamops.adopt(SESS, "tb_checker")
    check(rc == 2 and os.path.isfile(teamops._pending_path(SESS, "tb_checker")),
          f"0 個 pane → 回 2、側帳保留（得 {rc}）")
    be = FakeBackend(panes={sn: ["8", "9"]})
    teamops._BE_CACHE[SESS] = be
    rc = teamops.adopt(SESS, "tb_checker")
    check(rc == 3, f"2 個同鍵 pane → 回 3（得 {rc}）")
    be = FakeBackend(panes={sn: ["8"]})
    teamops._BE_CACHE[SESS] = be
    rc = teamops.adopt(SESS, "tb_checker")
    tm = registry.load(SESS).get("teammates", {}).get("tb_checker") or {}
    mf = (manifest.load(SESS).get("teammates") or {}).get("tb_checker") or {}
    check(rc == 9, f"恰 1 個 → 認領（_poll_ready 假回 False → 回 9；得 {rc}）")
    check(str(tm.get("pane_id")) == "8" and tm.get("model") == "opus", f"registry 登記 pane 8/opus（{tm}）")
    check(str(mf.get("pane_id")) == "8" and mf.get("session_id"), f"manifest 登記（{mf.get('pane_id')}）")
    check(not os.path.isfile(teamops._pending_path(SESS, "tb_checker")), "側帳已刪")
    rc = teamops.adopt(SESS, "tb_checker")
    check(rc == 1, f"無側帳再 adopt → 回 1（得 {rc}）")


def t4_discard():
    _cleanup()
    be = FakeBackend(runtime_id=None)
    teamops._BE_CACHE[SESS] = be
    teamops._add_impl(SESS, "tb_checker", model="opus", work_dir=os.getcwd())
    sn = be.spawned[-1].spawn_name
    be = FakeBackend(panes={sn: ["8"]})
    teamops._BE_CACHE[SESS] = be
    rc = teamops.adopt(SESS, "tb_checker", discard=True)
    check(rc == 0 and be.closed == ["8"], f"--discard → close pane 8、回 0（得 {rc}, closed={be.closed}）")
    check(not os.path.isfile(teamops._pending_path(SESS, "tb_checker")), "側帳已刪")
    check("tb_checker" not in registry.load(SESS).get("teammates", {}), "registry 仍無此員")


def t5_wait_ready_strict():
    _cleanup()
    be = FakeBackend(states={"coder": "busy"})
    teamops._BE_CACHE[SESS] = be
    teamops._resolve_handle = lambda s, n: SimpleNamespace(runtime_id="3", agent_id=n)
    rc0 = teamops.wait_ready(SESS, ["coder"])
    rc1 = teamops.wait_ready(SESS, ["coder"], strict=True, timeout=0.5)
    check(rc0 == 0, f"預設逾時回 0（得 {rc0}）")
    check(rc1 == 1, f"--strict 逾時回 1（得 {rc1}）")


def t6_busy_gate():
    _cleanup()
    registry.set_teammate(SESS, "coder", pane_id="3", role="teammate", status="ready", model="opus")
    be = FakeBackend(runtime_id=None, states={"coder": "busy"})
    teamops._BE_CACHE[SESS] = be
    teamops._resolve_handle = lambda s, n: SimpleNamespace(runtime_id="3", agent_id=n)
    rc = teamops._add_impl(SESS, "tb_checker", model="opus", work_dir=os.getcwd())
    check(rc == 6 and not be.spawned, f"coder busy → 回 6 且未 spawn（得 {rc}）")
    rc = teamops._add_impl(SESS, "tb_checker", model="opus", work_dir=os.getcwd(), force=True)
    check(rc == 8 and be.spawned, f"--force → 過閘走到 spawn（得 {rc}）")
    _cleanup()
    registry.set_teammate(SESS, "coder", pane_id="3", role="teammate", status="ready", model="opus")
    be2 = FakeBackend(runtime_id=None, states={"coder": "idle"})
    teamops._BE_CACHE[SESS] = be2
    rc = teamops._add_impl(SESS, "tester", model="opus", work_dir=os.getcwd())
    check(rc == 8 and be2.spawned, f"全隊 idle → 過閘（得 {rc}）")


if __name__ == "__main__":
    print("[adopt] 1 pending 側帳")
    sn = t1_pending_written()
    print("[adopt] 2 pending 擋再 add")
    t2_readd_blocked()
    print("[adopt] 3 adopt")
    t3_adopt(sn)
    print("[adopt] 4 discard")
    t4_discard()
    print("[adopt] 5 wait_ready strict")
    t5_wait_ready_strict()
    print("[adopt] 6 busy gate")
    t6_busy_gate()
    _cleanup()
    print("FAIL" if _fail else "ALL PASS", _fail)
    sys.exit(1 if _fail else 0)
