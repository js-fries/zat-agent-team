"""zat hook-poll（輪詢 hook 單一入口）回歸 —— 2026-09-30 紅字事故第二輪。

事故：高負載（Vivado＋兩隊十幾個 CC 同時觸發 hook）時 python 冷啟動每支要數秒，
舊 zat_inbox_poll.sh 一次起 2~3 支（事件名解析、inbox-drain、MAIN 另跑 context-watch、包 JSON），
合計 10~20s 撞 hook timeout 印「timed out after 10s」。
修法：合併成 `zat hook-poll` 一支 python，輸出與舊 hook 逐字相同。
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import tempfile

import bus
import teamops
import zat


def _run(session, agent, event):
    ns = argparse.Namespace(session=session, agent=agent, event=event)
    buf = io.StringIO()
    code = None
    with contextlib.redirect_stdout(buf):
        try:
            zat.cmd_hook_poll(ns)
        except SystemExit as e:
            code = e.code
    return code, buf.getvalue().strip()


def test_message_wrapped_with_event_name():
    with tempfile.TemporaryDirectory() as tmp:
        bus._BASE = tmp
        bus.append("s_hp", to="coder", frm="MAIN", body="hello")
        code, out = _run("s_hp", "coder", "UserPromptSubmit")
        assert code == 0
        d = json.loads(out)["hookSpecificOutput"]
        assert d["hookEventName"] == "UserPromptSubmit"
        assert d["additionalContext"].startswith("【收件匣")
        assert "hello" in d["additionalContext"]
        # 已排空：第二次必須回 {}（exactly-once，不重複注入）
        assert _run("s_hp", "coder", "PreToolUse") == (0, "{}")


def test_batch_preserves_order_and_avoids_old_decodes():
    from unittest.mock import patch
    with tempfile.TemporaryDirectory() as tmp:
        bus._BASE = tmp
        for i, sender in enumerate(["MAIN", "coder", "MAIN", "tester"]):
            bus.append("batch", to="tester", frm=sender, body=f"part{i}")
        _, out = _run("batch", "tester", "PreToolUse")
        assert out.count("zat.py send") == 2
        assert "--to tester" not in out
        assert [out.index(f"part{i}") for i in range(4)] == sorted(out.index(f"part{i}") for i in range(4))
        with patch.object(bus, "_all_msgs", side_effect=AssertionError):
            assert not bus.read_new("batch", "tester", advance=False)
            assert not bus.read_new("batch", "tester")
        bus.append("batch", to="tester", frm="MAIN", body="next")
        assert [m["body"] for m in bus.read_new("batch", "tester")] == ["next"]


def test_empty_inbox_returns_empty_json():
    with tempfile.TemporaryDirectory() as tmp:
        bus._BASE = tmp
        assert _run("s_hp2", "coder", "PreToolUse") == (0, "{}")


def test_main_merges_context_watch_and_non_main_skips_it():
    orig = teamops.context_watch
    calls = []

    def fake(session, agent, **kw):
        calls.append(agent)
        return "CTXWATCH-LINE"
    teamops.context_watch = fake
    try:
        with tempfile.TemporaryDirectory() as tmp:
            bus._BASE = tmp
            code, out = _run("s_hp3", "MAIN", "UserPromptSubmit")      # 空收件箱，只有 watch
            ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
            assert ctx.endswith("\nCTXWATCH-LINE")
            bus.append("s_hp3", to="MAIN", frm="tester", body="msg1")  # 訊息在前、watch 在後
            code, out = _run("s_hp3", "MAIN", "PreToolUse")
            ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
            assert ctx.index("msg1") < ctx.index("CTXWATCH-LINE")
            assert _run("s_hp3", "coder", "PreToolUse") == (0, "{}")   # 非 MAIN 不呼叫 watch
            assert calls == ["MAIN", "MAIN"]
    finally:
        teamops.context_watch = orig


def test_context_watch_error_is_fail_open():
    orig = teamops.context_watch

    def boom(session, agent, **kw):
        raise RuntimeError("zellij gone")
    teamops.context_watch = boom
    try:
        with tempfile.TemporaryDirectory() as tmp:
            bus._BASE = tmp
            bus.append("s_hp4", to="MAIN", frm="tester", body="still-delivered")
            code, out = _run("s_hp4", "MAIN", "PreToolUse")
            assert code == 0
            assert "still-delivered" in json.loads(out)["hookSpecificOutput"]["additionalContext"]
    finally:
        teamops.context_watch = orig


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
