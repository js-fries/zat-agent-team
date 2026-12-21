"""即時投遞卡框死結回歸 —— 2026-10-01 DEMO 隊長整晚收不到訊息。

事故鏈（高負載：24 個 CC 進程吃掉 CPU 一半以上）：
1. inject 按 ENTER 後只看一次畫面；畫面尚未刷新（尾段不在）或 dump 失敗 → 判「已送出」回 True，
   實際訊息停在對方輸入框。
2. 補按失敗路徑只送 1 次 Ctrl-U；補按的 ENTER 已在框內產生多個換行 → 只清掉最後一行，殘字累積。
3. get_state 只在最後 6 行找 ❯；框內殘字多行把 `───❯` 擠出 6 行 → 判 busy → 之後訊息改走收件箱，
   但閒置隊長不觸發 hook → 收件箱整晚沒人領。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backend
import zellij_adapter as zj


class _CP:
    def __init__(self, rc=0):
        self.returncode = rc
        self.stdout = ""


MSG = ("[隊友訊息] MAIN → MAIN：【使用者原話】「好的 都收尾後暫停」——請把手上的收尾做完 "
       "｜ 【要回覆 MAIN 必須執行此指令】：python zat.py send --from MAIN --to MAIN --msg \"你的回覆\"")
STUCK = ("● done.\n"
         "───────────────────────────────────────❯ " + MSG[:40] + "\n"
         "  " + MSG[40:] + "\n"
         "───────────────────────────────────────  🤖 Sonnet 5.5  develop\n"
         "  ⏵⏵ bypass permissions on (shift+tab\n")
NOT_YET = ("● done.\n"
           "───────────────────────────────────────❯ \n"
           "───────────────────────────────────────  🤖 Sonnet 5.5  develop\n")


def _setup():
    calls = []

    def rec(tag):
        def f(*a, **k):
            calls.append((tag, a[1] if len(a) > 1 else None))
            return _CP(0)
        return f
    zj.write_chars = rec("wc")
    zj.write_byte = rec("wb")
    zj.strip_ansi = lambda s: s
    be = backend.ZellijBackend("__stall_test__")
    be._VERIFY_WAIT = 0.0
    be._SETTLE_PER_CHAR = 0.0
    be._SETTLE_BASE = 0.0
    h = backend.AgentHandle(backend="zellij", agent_id="MAIN", runtime_id="terminal_0", session_id="")
    return be, h, calls


def _enters(calls):
    return sum(1 for t, b in calls if t == "wb" and b == zj.ENTER)


def test_render_lag_is_not_success():
    """畫面第一次還沒刷新（看不到尾段），之後才出現卡框 → 不得在第一次就判送出。"""
    be, h, calls = _setup()
    seq = iter([NOT_YET, STUCK] + [NOT_YET] * 20)
    zj.dump_screen = lambda pid, session=None: next(seq)
    ok = be.inject(h, MSG)
    assert ok is True
    assert _enters(calls) == 2, f"刷新延遲後看到卡框必須補按（ENTER 共 {_enters(calls)} 次，預期 2）"


def test_dump_failure_is_not_success():
    """dump_screen 失敗（高負載逾時）不得算一次『確認未卡』。"""
    be, h, calls = _setup()
    state = {"n": 0}

    def dump(pid, session=None):
        state["n"] += 1
        if state["n"] == 1:
            raise TimeoutError("zellij dump-screen timeout")
        return STUCK if state["n"] == 2 else NOT_YET
    zj.dump_screen = dump
    be.inject(h, MSG)
    assert _enters(calls) == 2, f"dump 失敗後下一次看到卡框必須補按（ENTER 共 {_enters(calls)} 次）"


def test_failed_clear_removes_all_lines():
    """補按到上限仍卡 → 清框要清掉所有補按產生的行，不只最後一行。"""
    be, h, calls = _setup()
    zj.dump_screen = lambda pid, session=None: STUCK
    ok = be.inject(h, MSG)
    assert ok is False
    n_u = sum(1 for t, b in calls if t == "wb" and b == zj.CTRL_U)
    n_bs = sum(1 for t, b in calls if t == "wb" and b == getattr(zj, "BACKSPACE", -1))
    lines = 1 + be._ENTER_RETRIES + 1      # 原訊息一行＋每次 ENTER（首按＋補按）可能各多一行
    assert n_u >= lines and n_bs >= lines - 1, f"清框不足：Ctrl-U {n_u}、Backspace {n_bs}，至少要清 {lines} 行"


def test_idle_with_tall_dirty_box_is_idle():
    """閒置隊長框內殘留多行文字（❯ 被擠出最後 6 行）→ 仍應判 idle，不得判 busy。"""
    be, h, calls = _setup()
    tall = ("✻ Brewed for 1m 9s · done 上午9:29\n"
            "───────────────────────────────────────❯ --to coder --msg \"你的回覆\"  [隊友訊息] spec_checker →\n"
            + "".join(f"  殘字第 {i} 行 python zat.py send --from MAIN\n" for i in range(9))
            + "───────────────────────────────────────  🤖 Sonnet 5.5  develop⚡medium🧠46…\n"
            "  ⏵⏵ bypass permissions on (shift+tab\n")
    zj.dump_screen = lambda pid, session=None: tall
    assert be.get_state(h) == "idle", "框內多行殘字的閒置隊長被判成 busy（訊息會改走收件箱、永遠沒人領）"


def test_busy_with_tall_dirty_box_stays_busy():
    """負控制：忙碌隊員（旋轉符進行列在框上方）框內有多行字 → 仍判 busy。"""
    be, h, calls = _setup()
    tall = ("✽ Polishing… (running UserPromptSubmit hooks… 1/13 · 3s)\n"
            "───────────────────────────────────────❯ 排隊中的字\n"
            + "".join(f"  第 {i} 行\n" for i in range(9))
            + "───────────────────────────────────────  🤖 Sonnet 5.5\n")
    zj.dump_screen = lambda pid, session=None: tall
    assert be.get_state(h) == "busy"


def test_history_echo_alone_is_not_idle():
    """負控制：只有歷史回顯 `❯ 訊息`（無框線輸入列）且在 6 行外 → 不得因放寬視窗而判 idle。"""
    be, h, calls = _setup()
    scr = ("❯ 舊的使用者訊息\n" + "".join(f"  工具輸出第 {i} 行\n" for i in range(10)))
    zj.dump_screen = lambda pid, session=None: scr
    assert be.get_state(h) == "busy"


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", name)
            except AssertionError as e:
                fails += 1
                print("FAIL", name, "-", e)
    sys.exit(1 if fails else 0)
