"""回合邊界投遞競態回歸（2026-10-07，DEMO 20:15 coder 20 分鐘沒收到派工）。

事故鏈（transcript＋bus .delivery_log 證實）：
1. coder 的 Stop hook 20:15:07~20:15:10 跑完（zat_wake_stop.sh 已 drain 過收件箱，當時沒新信）。
2. MAIN 的派工 20:15:10.98 才 append；此時 coder 畫面是「(running Stop hooks…)」→ get_state=busy
   → send 印「對方忙碌中，已入收件箱」留箱、exit 0。
3. 20:15:11 coder 轉 idle。閒置隊員沒有任何 hook 事件會來領 → 一直到 20:35 人工補送（latency 1213s）。

修法（純新增，不改 idle 路徑、不削弱 W1/W2）：
- send 遇 busy 先問 backend.busy_kind：finishing（running Stop hooks）最多等 SEND_FINISHING_WAIT；
  working（旋轉符＋經過秒數）只給 SEND_BUSY_WAIT 的短緩衝（吸收畫面落後一幀）；等到 idle 就由寄件端自己推送。
- 等待用盡仍留箱且對方不是「工作中」→ 印明確字串＋機讀列 DELIVERY=queued … action=zat flush（exit 仍 0：
  Codex＋Copilot 紅隊一致，非零會讓 LLM 重送同一則造成重複 append；非零只留給硬錯）。
- 新子命令 zat flush <name>：對方 idle 且有未讀 → 推送（給殘留一條可機械重試的路）。

跑：python test_sendrace_20261007_unit.py
沙箱 _BASE，不碰 zellij。
"""
from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bus
import registry
import manifest
import teamops
import backend as _backend
import zellij_adapter as zj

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


class SeqBackend:
    """get_state 依序回放 states（用完停在最後一個）；busy_kind 固定；inject 可設失敗次數。"""
    def __init__(self, states, kind="working", fail_first=0):
        self._states = list(states)
        self.kind = kind
        self.fail_left = fail_first
        self.state_calls = 0
        self.kind_calls = 0
        self.injected = []

    def capabilities(self):
        return _backend.BackendCaps(delivery_mode="push", can_observe_state=True,
                                    can_capture_output=True, can_force_interrupt=True, can_tile=True)

    def get_state(self, h):
        self.state_calls += 1
        if len(self._states) > 1:
            return self._states.pop(0)
        return self._states[0]

    def busy_kind(self, h):
        self.kind_calls += 1
        return self.kind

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


def _send(fb, s, frm, to, msg, **over):
    buf = io.StringIO()
    kw = dict(_be=lambda sess: fb, _resolve_handle=lambda sess, n: _h(n),
              SEND_RETRY_WAIT=0.01, SEND_WAIT_POLL=0.01,
              SEND_BUSY_WAIT=0.05, SEND_FINISHING_WAIT=0.3)
    kw.update(over)
    with _patched(**kw):
        t0 = time.monotonic()
        with contextlib.redirect_stdout(buf):
            rc = teamops.send(s, frm, to, msg)
        dt = time.monotonic() - t0
    return rc, buf.getvalue(), dt


def test_finishing_then_idle_is_pushed():
    """事故重現（Red）：對方「收尾中」兩眼後轉 idle → 寄件端必須自己推送，不得留箱。"""
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        fb = SeqBackend(["busy", "busy", "idle"], kind="finishing")
        rc, out, _ = _send(fb, "sr1", "MAIN", "coder", "派工 RTL r001")
        check("收尾中→idle：寄件端推送成功、rc 0、水印推進",
              rc == 0 and "即時投遞 1 則" in out and len(fb.injected) == 1
              and bus.read_new("sr1", "coder") == [])
        check("W2：推送文字仍帶 [隊友訊息] 前綴與回覆提示",
              fb.injected and fb.injected[0].startswith("[隊友訊息] MAIN → coder：")
              and "zat.py send --from coder --to MAIN" in fb.injected[0])


def test_working_busy_is_short_wait_then_inbox():
    """負控制：真的在工作（旋轉符＋秒數）→ 只給短緩衝，留箱、rc 0（Stop hook 會領），不得長等。"""
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        fb = SeqBackend(["busy"], kind="working")
        rc, out, dt = _send(fb, "sr2", "MAIN", "coder", "hello", SEND_BUSY_WAIT=0.05, SEND_FINISHING_WAIT=5.0)
        check("工作中：留箱 rc 0、印忙碌中、DELIVERY=queued reason=busy、不注入", rc == 0 and "對方忙碌中" in out
              and "DELIVERY=queued to=coder reason=busy" in out and not fb.injected
              and [m["body"] for m in bus.read_new("sr2", "coder", advance=False)] == ["hello"])
        check("工作中：等待受 SEND_BUSY_WAIT 上限（<1s，未吃到 finishing 的 5s）", dt < 1.0)


def test_working_then_idle_within_grace_is_pushed():
    """畫面落後一幀：第一眼 working、短緩衝內轉 idle → 也要推送（20:15:10→20:15:11 這種）。"""
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        fb = SeqBackend(["busy", "idle"], kind="working")
        rc, out, _ = _send(fb, "sr3", "MAIN", "coder", "grace")
        check("working→idle（緩衝內）：推送成功", rc == 0 and "即時投遞 1 則" in out and len(fb.injected) == 1)


def test_finishing_timeout_prints_queued_with_flush_hint():
    """收尾中等到上限仍沒轉 idle → 訊息留箱但無人會領：exit 0＋明確字串＋機讀 DELIVERY=queued＋提示 flush，不得印即時投遞。"""
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        fb = SeqBackend(["busy"], kind="finishing")
        rc, out, dt = _send(fb, "sr4", "MAIN", "coder", "stuck", SEND_FINISHING_WAIT=0.1)
        check("收尾中逾時：rc 0、字串含『未投遞』、DELIVERY=queued、zat flush、不含『即時投遞』",
              rc == 0 and "未投遞" in out and "zat.py flush coder" in out and "即時投遞" not in out
              and "DELIVERY=queued to=coder" in out and "action=zat flush coder" in out and not fb.injected)
        check("收尾中逾時：等待受 SEND_FINISHING_WAIT 上限（<1s）", dt < 1.0)


def test_idle_inject_fail_prints_queued():
    """對方 idle 但 inject 兩次都失敗（清框後回 False）→ 留箱無人領：exit 0＋DELIVERY=queued＋flush 提示（舊版沒有提示）。"""
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        fb = SeqBackend(["idle"], kind="working", fail_first=5)
        rc, out, _ = _send(fb, "sr5", "MAIN", "coder", "fail")
        check("idle 注入失敗：rc 0、投遞 0/1、DELIVERY=queued、提示 flush", rc == 0 and "投遞 0/1 則後暫停" in out
              and "zat.py flush coder" in out and "DELIVERY=queued to=coder" in out and "DELIVERY=delivered" not in out)


def test_idle_fast_path_unchanged():
    """正常 idle 路徑不付任何等待：state 只查 1 次、不問 busy_kind、<1s。"""
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        fb = SeqBackend(["idle"], kind="working")
        rc, out, dt = _send(fb, "sr6", "MAIN", "coder", "fast", SEND_BUSY_WAIT=5.0, SEND_FINISHING_WAIT=5.0)
        check("idle 快路徑：rc 0、state 1 次、kind 0 次、<1s",
              rc == 0 and fb.state_calls == 1 and fb.kind_calls == 0 and dt < 1.0 and "即時投遞 1 則" in out
              and "DELIVERY=delivered to=coder n=1" in out)


def test_backend_without_busy_kind_still_works():
    """舊 backend／window 後路沒有 busy_kind 方法 → 視為 working（短緩衝），不得炸。"""
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        fb = SeqBackend(["busy"], kind="working")
        del SeqBackend.busy_kind  # 整個類別拿掉，模擬沒有此方法的 backend
        try:
            rc, out, dt = _send(fb, "sr7", "MAIN", "coder", "legacy", SEND_FINISHING_WAIT=5.0)
        finally:
            SeqBackend.busy_kind = lambda self, h: self.kind
        check("無 busy_kind 的 backend：留箱 rc 0、不炸、<1s", rc == 0 and "對方忙碌中" in out and dt < 1.0)


def test_flush_command():
    """zat flush <name>：idle＋有未讀 → 推送；無未讀 → 說明；busy → 留箱不注入。"""
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "sr8"
        bus.append(s, to="coder", frm="MAIN", body="留箱的派工")
        fb = SeqBackend(["idle"])
        buf = io.StringIO()
        with _patched(_be=lambda sess: fb, _resolve_handle=lambda sess, n: _h(n)):
            with contextlib.redirect_stdout(buf):
                rc = teamops.flush(s, "coder")
        check("flush idle＋1 未讀：推送 1 則、rc 0、水印推進", rc == 0 and "flush coder" in buf.getvalue()
              and "1 則" in buf.getvalue() and len(fb.injected) == 1 and bus.read_new(s, "coder") == [])
        buf2 = io.StringIO()
        with _patched(_be=lambda sess: fb, _resolve_handle=lambda sess, n: _h(n)):
            with contextlib.redirect_stdout(buf2):
                rc = teamops.flush(s, "coder")
        check("flush 無未讀：rc 0、說無未讀、不注入", rc == 0 and "無未讀" in buf2.getvalue() and len(fb.injected) == 1)
        bus.append(s, to="coder", frm="MAIN", body="第二則")
        fb_busy = SeqBackend(["busy"], kind="working")
        buf3 = io.StringIO()
        with _patched(_be=lambda sess: fb_busy, _resolve_handle=lambda sess, n: _h(n)):
            with contextlib.redirect_stdout(buf3):
                rc = teamops.flush(s, "coder")
        check("flush busy：留箱 rc 0、不注入（W1）", rc == 0 and "忙碌" in buf3.getvalue() and not fb_busy.injected
              and [m["body"] for m in bus.read_new(s, "coder", advance=False)] == ["第二則"])
        fb_dead = SeqBackend(["dead"])
        buf4 = io.StringIO()
        with _patched(_be=lambda sess: fb_dead, _resolve_handle=lambda sess, n: _h(n)):
            with contextlib.redirect_stdout(buf4):
                rc = teamops.flush(s, "coder")
        check("flush dead：rc 1、警告 pane 消失", rc == 1 and "消失" in buf4.getvalue())
        bus.append(s, to="nobody", frm="MAIN", body="沒人收")
        buf5 = io.StringIO()
        with _patched(_be=lambda sess: fb, _resolve_handle=lambda sess, n: None):
            with contextlib.redirect_stdout(buf5):
                rc = teamops.flush(s, "nobody")
        check("flush 找不到 pane：rc 1", rc == 1 and "找不到" in buf5.getvalue())


def test_two_sends_second_while_busy():
    """demo zat main 要求的重現形狀：42 秒內連送兩則，第二則送達時對方還在處理第一則。
    期望：第一則 idle 直推；第二則 ①對方工作中 → 不打字進忙碌框（W1）、留箱、DELIVERY=queued；
    ②對方收尾中 → 寄件端等到 idle 再推，第二則也到。兩種都不得「打進忙碌中的輸入框」。"""
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "sr9"
        # 第一則：idle → 直推
        fb = SeqBackend(["idle", "busy"], kind="working")
        rc1, out1, _ = _send(fb, s, "MAIN", "coder", "id13 建 focus 檔")
        # 第二則：對方正在處理第一則（working，整個等待期都 busy）
        rc2, out2, _ = _send(fb, s, "MAIN", "coder", "id14 派工 RTL r001", SEND_BUSY_WAIT=0.05)
        check("連送兩則／第二則對方工作中：第一則直推、第二則不打字、留箱、queued",
              rc1 == 0 and "即時投遞 1 則" in out1 and rc2 == 0 and len(fb.injected) == 1
              and "id13" in fb.injected[0] and "DELIVERY=queued to=coder reason=busy" in out2
              and [m["body"] for m in bus.read_new(s, "coder", advance=False)] == ["id14 派工 RTL r001"])
        # 對方回合結束轉 idle → flush 把第二則帶到（或對方 Stop hook 會領；這裡驗 flush 路徑）
        fb._states = ["idle"]
        buf = io.StringIO()
        with _patched(_be=lambda sess: fb, _resolve_handle=lambda sess, n: _h(n)):
            with contextlib.redirect_stdout(buf):
                rc3 = teamops.flush(s, "coder")
        check("對方轉 idle 後 flush：第二則送達、水印推進", rc3 == 0 and len(fb.injected) == 2
              and "id14" in fb.injected[1] and bus.read_new(s, "coder") == [])
        # 變體：第二則送達時對方在收尾（running Stop hooks）→ 寄件端等到 idle 自己推，不留箱
        fb2 = SeqBackend(["idle", "busy", "busy", "idle"], kind="finishing")
        _send(fb2, s, "MAIN", "tester", "第一則")
        rc4, out4, _ = _send(fb2, s, "MAIN", "tester", "第二則")
        check("連送兩則／第二則對方收尾中：等到 idle 由寄件端推送、兩則都到、不留箱",
              rc4 == 0 and "即時投遞 1 則" in out4 and len(fb2.injected) == 2
              and bus.read_new(s, "tester") == [])


def test_inbox_status():
    """zat inbox：列每位隊員未讀數與最早未讀的 id／寄件者／時間（唯讀，不推水印）。"""
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "sr10"
        registry.save(s, {"teammates": {"coder": {"pane_id": "5"}, "tester": {"pane_id": "6"}}})
        bus.append(s, to="coder", frm="MAIN", body="派工 A")
        bus.append(s, to="coder", frm="MAIN", body="派工 B")
        bus.append(s, to="MAIN", frm="tester", body="回報")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = teamops.inbox_status(s)
        out = buf.getvalue()
        check("inbox：coder 2 則未讀、最早 id=1 from MAIN；tester 0；MAIN 1 則 from tester；rc 0",
              rc == 0 and "coder" in out and "未讀 2" in out and "id=1" in out and "from=MAIN" in out
              and "tester" in out and "未讀 0" in out and "MAIN" in out and "未讀 1" in out
              and len(bus.read_new(s, "coder", advance=False)) == 2)
        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            rc = teamops.inbox_status(s, name="coder")
        check("inbox coder：只列 coder、列出每則未讀 id/from/摘要", rc == 0 and "派工 A" in buf2.getvalue()
              and "派工 B" in buf2.getvalue() and "tester" not in buf2.getvalue())


def test_delivery_terminal_state_table():
    """投遞契約（顧問 2026-10-07 A）：每種收件者狀態序列的終態只能是 delivered／queued（且 flush 是同一條生產路徑）／dead，
    且 queued 的信在收件者 idle 後 flush 必到。假 backend 不自動 ack（inject 只記錄）。"""
    table = [
        # (states, kind, fail_first, 預期 DELIVERY, flush 後是否送達)
        (["idle"],                      "working",   0, "delivered", None),
        (["busy", "idle"],              "working",   0, "delivered", None),      # 畫面落後一幀
        (["busy", "busy", "idle"],      "finishing", 0, "delivered", None),      # 收尾中等到 idle
        (["busy"],                      "working",   0, "queued",    True),      # 真忙 → 留箱 → idle 後 flush 到
        (["busy"],                      "finishing", 0, "queued",    True),      # 收尾逾時 → 留箱 → flush 到
        (["idle"],                      "working",   9, "queued",    True),      # idle 但注入一直失敗 → 留箱；flush 時注入恢復
        (["dead"],                      "working",   0, "dead",      None),
    ]
    for i, (states, kind, fail_first, expect, flush_ok) in enumerate(table):
        with tempfile.TemporaryDirectory() as tmp:
            _patch_bases(tmp)
            s = f"ts{i}"
            fb = SeqBackend(list(states), kind=kind, fail_first=fail_first)
            rc, out, _ = _send(fb, s, "MAIN", "coder", f"msg{i}", SEND_FINISHING_WAIT=0.1)
            got = next((ln.split()[0].split("=", 1)[1] for ln in out.splitlines() if ln.startswith("DELIVERY=")), None)
            consumed = bus.read_new(s, "coder", advance=False) == []
            check(f"終態表 #{i} {states}/{kind}/fail{fail_first} → DELIVERY={expect}",
                  rc == 0 and got == expect and (consumed if expect == "delivered" else not consumed))
            if flush_ok:
                fb._states = ["idle"]
                fb.fail_left = 0
                buf = io.StringIO()
                with _patched(_be=lambda sess: fb, _resolve_handle=lambda sess, n: _h(n)):
                    with contextlib.redirect_stdout(buf):
                        rc2 = teamops.flush(s, "coder")
                check(f"終態表 #{i} queued → idle 後 flush 送達、水印推進",
                      rc2 == 0 and f"msg{i}" in (fb.injected[-1] if fb.injected else "")
                      and bus.read_new(s, "coder") == [])


def test_old_queued_message_rides_along():
    """舊信已在箱（對方當時忙）、新 send 時對方 idle → 兩則一起送達（drain 全部未讀），舊信不會被新信跳過。"""
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "old1"
        fb = SeqBackend(["busy"], kind="working")
        _send(fb, s, "MAIN", "coder", "舊信", SEND_BUSY_WAIT=0.01)
        fb._states = ["idle"]
        rc, out, _ = _send(fb, s, "MAIN", "coder", "新信")
        check("舊信搭新信一起送達：DELIVERY=delivered n=2、順序舊→新、水印清空",
              rc == 0 and "DELIVERY=delivered to=coder n=2" in out and len(fb.injected) == 2
              and "舊信" in fb.injected[0] and "新信" in fb.injected[1] and bus.read_new(s, "coder") == [])


def test_inbox_watch():
    """投遞健康訊號（顧問 B）：收件者 idle 且最早未讀超過 INBOX_WATCH_SEC → 一行；忙碌／新鮮／無未讀 → 無輸出。"""
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "iw1"
        registry.save(s, {"teammates": {"coder": {"pane_id": "5"}, "tester": {"pane_id": "6"}, "idle_ok": {"pane_id": "7"}}})
        bus.append(s, to="coder", frm="MAIN", body="留箱的派工")     # coder idle、老信 → 要報
        bus.append(s, to="tester", frm="MAIN", body="忙碌中的信")     # tester busy → 不報
        states = {"coder": "idle", "tester": "busy", "idle_ok": "idle"}
        fb = SeqBackend(["idle"])
        fb.get_state = lambda h: states[h.agent_id]
        now = time.time() + 60
        with _patched(_be=lambda sess: fb, _resolve_handle=lambda sess, n: _h(n)):
            out = teamops.inbox_watch(s, now=now)
            fresh = teamops.inbox_watch(s, now=time.time())
        check("inbox-watch：只報 coder（idle＋老信），含 id/from/等待秒數/flush 指令；不報 busy 的 tester、無未讀的 idle_ok",
              "[inbox-watch] coder" in out and "tester" not in out and "idle_ok" not in out
              and "id=1" in out and "from=MAIN" in out and "flush coder" in out and out.count("\n") == 0)
        check("inbox-watch：信還新鮮（<門檻）→ 無輸出（不撞寄件端等待／Stop hook 的正常競態）", fresh == "")
        check("inbox-watch 純讀：水印未推進", len(bus.read_new(s, "coder", advance=False)) == 1)


def test_zellij_busy_kind_on_real_screens():
    """ZellijBackend.busy_kind：真實 dump 形狀。Stop hooks 收尾 → finishing；UserPromptSubmit hooks／旋轉符秒數 → working；
    idle 畫面 → idle；dump 讀不到 → unknown。"""
    be = _backend.ZellijBackend.__new__(_backend.ZellijBackend)
    be.session = "t"
    h = _h("coder", "terminal_3")
    saved = zj.dump_screen
    try:
        zj.strip_ansi = lambda s: s
        stop_hooks = ('  我繼續待命。✻ Cooked for 12s · done 上午8:15───────────────────────❯\xa0\n'
                      '───────────────────────  🤖 Sonnet 5.5  develop⚡medium🧠46…\n')
        stop_hooks = stop_hooks.replace("✻ Cooked for 12s · done 上午8:15",
                                        "✽ Polishing… (running Stop hooks… 2/12 · 3s)")
        zj.dump_screen = lambda pid, session=None: stop_hooks
        check("busy_kind：(running Stop hooks → finishing", be.busy_kind(h) == "finishing")
        ups = stop_hooks.replace("Stop hooks", "UserPromptSubmit hooks")
        zj.dump_screen = lambda pid, session=None: ups
        check("busy_kind：(running UserPromptSubmit hooks → working（回合剛開始，不是收尾）", be.busy_kind(h) == "working")
        spin = stop_hooks.replace("✽ Polishing… (running Stop hooks… 2/12 · 3s)", "✻ Prestidigitating… (7s · ↓ 98 tokens)")
        zj.dump_screen = lambda pid, session=None: spin
        check("busy_kind：旋轉符＋(7s → working", be.busy_kind(h) == "working")
        idle = stop_hooks.replace("✽ Polishing… (running Stop hooks… 2/12 · 3s)", "✻ Cooked for 12s · done 上午8:15")
        zj.dump_screen = lambda pid, session=None: idle
        check("busy_kind：done 列 → idle", be.busy_kind(h) == "idle")
        zj.dump_screen = lambda pid, session=None: ""
        check("busy_kind：dump 空 → unknown", be.busy_kind(h) == "unknown")
        # 無框線舊版面：逐行回退
        zj.dump_screen = lambda pid, session=None: "some output\n✽ Polishing… (running Stop hooks… 1/3 · 1s)\n❯ \n"
        check("busy_kind：無框線版面逐行回退 → finishing", be.busy_kind(h) == "finishing")
    finally:
        zj.dump_screen = saved


def main():
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            print(name)
            try:
                fn()
            except Exception as e:  # noqa: BLE001
                check(f"{name} 未丟例外", False)
                print(f"    EXC {type(e).__name__}: {e}")
    fails = [d for d, ok in _results if not ok]
    print(f"\n{len(_results) - len(fails)} passed, {len(fails)} failed")
    for d in fails:
        print("  FAIL:", d)
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
