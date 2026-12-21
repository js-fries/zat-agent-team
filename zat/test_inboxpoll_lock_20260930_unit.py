"""inbox_drain（輪詢 hook 用）遇收件箱鎖被佔住時要快速讓步 —— 2026-09-30 紅字事故回歸。

事故：隊友 zat send 即時投遞時，drain_deliver 在 MAIN 收件箱鎖內打字＋按 Enter；
打字觸發 MAIN 的 UserPromptSubmit → zat_inbox_poll.sh → inbox_drain → read_new 等同一把鎖
（舊 timeout 15s ＞ hook timeout 10s/8s）→ 每次即時投遞後隊長畫面印紅字
「zat_inbox_poll.sh timed out after 10s」。
修法：inbox_drain 用短鎖逾時（INBOX_DRAIN_LOCK_TIMEOUT），取不到就這輪不領（訊息留箱、不遺失）。
其他 read_new 呼叫者維持 15s 不變。
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time

import bus
import teamops
from lock import file_lock


def _hold_lock(path, hold_s, ready):
    with file_lock(path, timeout=5.0):
        ready.set()
        time.sleep(hold_s)


def test_inbox_drain_yields_fast_when_locked():
    with tempfile.TemporaryDirectory() as tmp:
        bus._BASE = tmp
        s, agent = "sess_lk", "MAIN"
        bus.append(s, to=agent, frm="checker", body="hello")
        ready = threading.Event()
        th = threading.Thread(target=_hold_lock, args=(bus._lock_path(s, agent), 6.0, ready))
        th.start()
        assert ready.wait(3.0)
        t0 = time.monotonic()
        rc = teamops.inbox_drain(s, agent)
        dt = time.monotonic() - t0
        th.join()
        assert rc == 0
        # 必須遠小於 hook timeout（PreToolUse 8s / UserPromptSubmit 10s）
        assert dt < 3.0, f"inbox_drain 被鎖卡了 {dt:.1f}s（應快速讓步）"
        # 訊息沒被吃掉：鎖放開後仍讀得到
        assert [m["body"] for m in bus.read_new(s, agent)] == ["hello"]
        print(f"[OK] 鎖被佔時 inbox_drain {dt:.1f}s 讓步，訊息留箱未遺失")


def test_inbox_drain_normal_path_unchanged():
    with tempfile.TemporaryDirectory() as tmp:
        bus._BASE = tmp
        s, agent = "sess_ok", "MAIN"
        bus.append(s, to=agent, frm="builder", body="m1")
        teamops.inbox_drain(s, agent)
        assert bus.read_new(s, agent) == []  # 已被 drain、水印推進
        print("[OK] 無鎖爭用時 inbox_drain 照常排空")


def test_read_new_default_timeout_unchanged():
    import inspect
    assert inspect.signature(bus.read_new).parameters.get("timeout") is None or \
        inspect.signature(bus.read_new).parameters["timeout"].default == 15.0
    print("[OK] read_new 預設鎖逾時仍為 15s（其他呼叫者行為不變）")


if __name__ == "__main__":
    fails = 0
    for fn in (test_inbox_drain_yields_fast_when_locked, test_inbox_drain_normal_path_unchanged,
               test_read_new_default_timeout_unchanged):
        try:
            fn()
        except AssertionError as e:
            fails += 1
            print(f"[FAIL] {fn.__name__}: {e}")
    print("ALL PASS" if not fails else f"{fails} FAIL")
    sys.exit(1 if fails else 0)
