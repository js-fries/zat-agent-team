"""單元測試：halt（隊長強制暫停，2026-09-08）。

實錄：隊長 broadcast「全隊暫停」後 coder/tester 仍互發訊息、跑唯讀指令。tell/send 只是文字，
忙碌中的隊員讀不到也不必聽。halt 對 busy 送一個 ESC（單一控制位元組，不經 tell/send 管線），
再把暫停訊息 send 進收件箱；idle 只送訊息；dead 跳過並回 1；window backend 拒絕。
不碰 zellij/claude：假 backend + monkeypatch _resolve_handle / send / manifest.load / _live_names。
"""
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import teamops
from backend import BackendCaps

SESS = f"__halttest_{os.getpid()}"
_fail = 0


def check(cond, msg):
    global _fail
    print(("  [PASS] " if cond else "  [FAIL] ") + msg)
    if not cond:
        _fail += 1


class FakeBackend:
    def __init__(self, states, after_esc="idle", interrupt_ok=True, force=True):
        self.states = dict(states)      # name -> state
        self.after_esc = after_esc
        self.interrupt_ok = interrupt_ok
        self.force = force
        self.interrupted = []
        self.injected = []

    def capabilities(self):
        return BackendCaps(delivery_mode="push" if self.force else "pull",
                           can_observe_state=self.force, can_capture_output=self.force,
                           can_force_interrupt=self.force, can_tile=self.force)

    def get_state(self, h):
        return self.states.get(h.agent_id, "unknown")

    def interrupt(self, h, timeout=15.0):
        self.interrupted.append(h.agent_id)
        if self.interrupt_ok:
            self.states[h.agent_id] = self.after_esc
        return self.interrupt_ok

    def inject(self, h, text, timeout=15.0):
        self.injected.append((h.agent_id, text))
        return True

    def live_names(self):
        return set(self.states)


_sent = []
_orig = (teamops._resolve_handle, teamops.send, teamops.manifest.load, teamops._live_names)
teamops._resolve_handle = lambda s, n: (SimpleNamespace(runtime_id="7", agent_id=n)
                                        if n in ("coder", "tester", "integrator") else None)
teamops.send = lambda s, frm, to, body: (_sent.append((frm, to, body)), 0)[1]
teamops.manifest.load = lambda s: {"teammates": {"coder": {}, "tester": {}, "integrator": {}}}
teamops._live_names = lambda s: {"coder", "tester"}


def run(be, names=None, all_=False, msg=None):
    _sent.clear()
    teamops._BE_CACHE[SESS] = be
    return teamops.halt(SESS, names, msg=msg, all_=all_, settle=0)


try:
    # 1. busy → 送 ESC 一次、之後 idle、訊息送出、rc 0
    be = FakeBackend({"coder": "busy"})
    rc = run(be, ["coder"])
    check(rc == 0 and be.interrupted == ["coder"], "busy 隊員：ESC 送一次且只一次")
    check(len(_sent) == 1 and _sent[0][0] == "MAIN" and _sent[0][1] == "coder"
          and _sent[0][2] == teamops.HALT_DEFAULT_MSG, "ESC 後以 MAIN 身分 send 預設暫停訊息")
    check(not be.injected, "halt 不經 inject 文字管線（W1/W2 不被繞）")

    # 2. idle → 不送 ESC，只送訊息
    be = FakeBackend({"tester": "idle"})
    rc = run(be, ["tester"])
    check(rc == 0 and be.interrupted == [] and len(_sent) == 1, "idle 隊員：不送 ESC，只送訊息")

    # 3. ESC 後仍 busy → rc 1 但訊息仍送
    be = FakeBackend({"coder": "busy"}, after_esc="busy")
    rc = run(be, ["coder"])
    check(rc == 1 and be.interrupted == ["coder"] and len(_sent) == 1, "ESC 後仍忙 → rc=1、訊息照送、不連按第二次")

    # 4. write 失敗 → rc 1
    be = FakeBackend({"coder": "busy"}, interrupt_ok=False)
    check(run(be, ["coder"]) == 1, "ESC write 失敗 → rc=1")

    # 5. dead → 跳過、不送訊息、rc 1
    be = FakeBackend({"coder": "dead"})
    rc = run(be, ["coder"])
    check(rc == 1 and not _sent, "dead 隊員：跳過不送訊息，rc=1")

    # 6. 找不到 pane → 只留訊息
    be = FakeBackend({})
    rc = run(be, ["sbom"])
    check(rc == 0 and _sent == [("MAIN", "sbom", teamops.HALT_DEFAULT_MSG)] and not be.interrupted,
          "無 pane 的隊員：只留收件箱訊息")

    # 7. --all：manifest ∪ live，不含 MAIN；busy 的才 ESC
    be = FakeBackend({"coder": "busy", "tester": "idle", "integrator": "busy", "MAIN": "busy"})
    rc = run(be, all_=True)
    check(rc == 0 and sorted(be.interrupted) == ["coder", "integrator"]
          and sorted(t for _, t, _ in _sent) == ["coder", "integrator", "tester"],
          f"--all：只 ESC 忙碌者，訊息給全體，不含 MAIN（{be.interrupted}）")

    # 8. 自訂訊息壓成單行
    be = FakeBackend({"coder": "idle"})
    run(be, ["coder"], msg="第一行\n第二行")
    check("\n" not in _sent[0][2] and "第二行" in _sent[0][2], "自訂 --msg 壓平為單行")

    # 9. 無目標 → rc 1
    be = FakeBackend({"coder": "idle"})
    check(run(be, []) == 1, "沒給目標 → rc=1")

    # 10. window backend（無鍵盤通道）→ 拒絕，不送任何東西
    be = FakeBackend({"coder": "busy"}, force=False)
    rc = run(be, ["coder"])
    check(rc == 1 and not be.interrupted and not _sent, "window backend：拒絕 halt，不送 ESC 也不送訊息")

    # 11. 真 backend 型別具備 interrupt（Protocol 對齊）
    import backend as _b
    check(callable(getattr(_b.ZellijBackend, "interrupt", None))
          and callable(getattr(_b.WindowBackend, "interrupt", None)), "ZellijBackend/WindowBackend 皆實作 interrupt")
    check(_b.WindowBackend("x").interrupt(SimpleNamespace(runtime_id="1", agent_id="a")) is False,
          "WindowBackend.interrupt 恆 False")
finally:
    teamops._resolve_handle, teamops.send, teamops.manifest.load, teamops._live_names = _orig
    teamops._BE_CACHE.pop(SESS, None)

print("FAIL" if _fail else "ALL PASS", _fail)
sys.exit(1 if _fail else 0)
