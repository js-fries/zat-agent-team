"""閒置收件者結構缺口：寄件端一次有界補投 ＋ 投遞延遲量尺（2026-10-01，顧問紅隊 Codex＋Copilot 裁定）。

跑：python test_idledrain_20261001_unit.py
沙箱 _BASE，不碰 zellij。
"""
import os
import sys
import io
import json
import time
import contextlib
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bus
import registry
import manifest
import teamops
import backend as _backend

_results = []


def check(desc, cond):
    _results.append((desc, cond))
    print(f"  [{'PASS' if cond else 'FAIL'}] {desc}")


def _patch_bases(tmp):
    bus._BASE = tmp
    registry._BASE = tmp
    manifest._BASE = tmp
    manifest._MLOCK = os.path.join(tmp, ".zat_manifest.lock")
    teamops._ROLE_BASE = tmp


class FlakyBackend:
    """第一次 inject 失敗（模擬清框後回 False），之後成功；狀態固定 idle。"""
    def __init__(self, fail_first=1, state="idle"):
        self.fail_left = fail_first
        self.state_calls = 0
        self._state = state
        self.injected = []

    def capabilities(self):
        return _backend.BackendCaps(delivery_mode="push", can_observe_state=True,
                                    can_capture_output=True, can_force_interrupt=True, can_tile=True)

    def get_state(self, h):
        self.state_calls += 1
        return self._state

    def inject(self, h, text, timeout=None):
        if self.fail_left > 0:
            self.fail_left -= 1
            return False
        self.injected.append(text)
        return True


def _h(name, rid="5"):
    return _backend.AgentHandle(backend="zellij", agent_id=name, runtime_id=rid, session_id="")


@contextlib.contextmanager
def _patched(**over):
    saved = {k: getattr(teamops, k) for k in over}
    try:
        for k, v in over.items():
            setattr(teamops, k, v)
        yield
    finally:
        for k, v in saved.items():
            setattr(teamops, k, v)


def _log(s):
    p = bus.delivery_log_path(s)
    if not os.path.exists(p):
        return []
    return [json.loads(l) for l in open(p, encoding="utf-8") if l.strip()]


def test_retry_once_when_idle():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "idr1"
        fb = FlakyBackend(fail_first=1)
        buf = io.StringIO()
        with _patched(_be=lambda sess: fb, _resolve_handle=lambda sess, n: _h(n), SEND_RETRY_WAIT=0.01):
            with contextlib.redirect_stdout(buf):
                rc = teamops.send(s, "alpha", "beta", "hello")
        out = buf.getvalue()
        check("inject 第一次失敗、對方仍 idle → 補投成功、水印推進", rc == 0 and "補投成功 1 則" in out
              and "即時投遞 1 則" in out and bus.read_new(s, "beta") == [] and len(fb.injected) == 1)
        # 負控制：補投前對方已轉 busy → 不再注入、訊息留箱
        fb2 = FlakyBackend(fail_first=1)
        states = iter(["idle", "busy"])
        fb2.get_state = lambda h: next(states, "busy")
        buf2 = io.StringIO()
        with _patched(_be=lambda sess: fb2, _resolve_handle=lambda sess, n: _h(n), SEND_RETRY_WAIT=0.01):
            with contextlib.redirect_stdout(buf2):
                rc = teamops.send(s, "alpha", "gamma", "world")
        check("補投前對方轉 busy → 不注入、留箱 0/1", rc == 0 and "投遞 0/1 則後暫停" in buf2.getvalue()
              and not fb2.injected and [m["body"] for m in bus.read_new(s, "gamma", advance=False)] == ["world"])
        # 負控制：補投也失敗 → 只補一次，不無限重試
        fb3 = FlakyBackend(fail_first=5)
        buf3 = io.StringIO()
        with _patched(_be=lambda sess: fb3, _resolve_handle=lambda sess, n: _h(n), SEND_RETRY_WAIT=0.01):
            with contextlib.redirect_stdout(buf3):
                rc = teamops.send(s, "alpha", "delta", "again")
        check("補投也失敗 → 恰好兩次嘗試後留箱", rc == 0 and fb3.fail_left == 3
              and "投遞 0/1 則後暫停" in buf3.getvalue())
        # 正常路徑：第一次就成功 → 不等、不補投（量 state 呼叫數：send 前 1 次，無補投的第 2 次）
        fb4 = FlakyBackend(fail_first=0)
        buf4 = io.StringIO()
        with _patched(_be=lambda sess: fb4, _resolve_handle=lambda sess, n: _h(n), SEND_RETRY_WAIT=5.0):
            t0 = time.monotonic()
            with contextlib.redirect_stdout(buf4):
                teamops.send(s, "alpha", "eps", "fast")
            dt = time.monotonic() - t0
        check("正常投遞不付補投等待（<1s、state 只查 1 次）", dt < 1.0 and fb4.state_calls == 1)


def test_delivery_log():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "idr2"
        bus.append(s, to="beta", frm="alpha", body="m1")
        bus.append(s, to="beta", frm="alpha", body="m2")
        time.sleep(0.05)
        fresh = bus.read_new(s, "beta")
        rows = _log(s)
        check("read_new 領走 2 則 → 量尺 2 行 via=hook、latency≥0", len(fresh) == 2 and len(rows) == 2
              and all(r["via"] == "hook" and r["agent"] == "beta" and r["latency_s"] is not None
                      and r["latency_s"] >= 0 for r in rows)
              and [r["id"] for r in rows] == [1, 2])
        bus.append(s, to="beta", frm="alpha", body="m3")
        done, total = bus.drain_deliver(s, "beta", lambda m: True)
        rows = _log(s)
        check("drain_deliver 投遞 → 追加 via=push 行", done == total == 1 and len(rows) == 3 and rows[-1]["via"] == "push")
        # 負控制：advance=False（非破壞性讀）不記量尺
        bus.append(s, to="beta", frm="alpha", body="m4")
        bus.read_new(s, "beta", advance=False)
        check("advance=False 不記量尺", len(_log(s)) == 3)
        # 量尺寫失敗不得擋投遞：把 log 路徑指到目錄
        os.remove(bus.delivery_log_path(s))
        os.makedirs(bus.delivery_log_path(s))
        got = bus.read_new(s, "beta")
        check("量尺寫檔失敗仍正常領訊（fail-open）", [m["body"] for m in got] == ["m4"])


if __name__ == "__main__":
    test_retry_once_when_idle()
    test_delivery_log()
    bad = [d for d, ok in _results if not ok]
    print(f"\n{len(_results) - len(bad)} passed, {len(bad)} failed")
    sys.exit(1 if bad else 0)
