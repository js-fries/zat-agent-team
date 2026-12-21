"""bus.py 單元測試 —— append-only JSONL 收件箱 + 水印 + 並發 append 不損毀。"""
from __future__ import annotations

import os
import json
import tempfile
import threading

import bus


def _patch_base(tmp):
    bus._BASE = tmp  # 測試隔離：把 bus 根目錄指到暫存


def test_append_and_read_new():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_base(tmp)
        s = "sess1"
        assert bus.append(s, to="beta", frm="alpha", body="hi") == 1
        assert bus.append(s, to="beta", frm="alpha", body="again") == 2
        fresh = bus.read_new(s, "beta")
        assert [m["body"] for m in fresh] == ["hi", "again"]
        assert [m["from"] for m in fresh] == ["alpha", "alpha"]
        # 水印已推進 → 再讀為空
        assert bus.read_new(s, "beta") == []
        print("[OK] append + read_new + 水印推進")


def test_watermark_only_new():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_base(tmp)
        s = "sess2"
        bus.append(s, "beta", "alpha", "m1")
        bus.read_new(s, "beta")              # 消費 m1
        bus.append(s, "beta", "gamma", "m2")  # 新訊息
        fresh = bus.read_new(s, "beta")
        assert [m["body"] for m in fresh] == ["m2"]
        print("[OK] 只回水印之後的新訊息")


def test_unread_count_and_mark_seen():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_base(tmp)
        s = "sess3"
        bus.append(s, "beta", "alpha", "m1")
        bus.append(s, "beta", "alpha", "m2")
        assert bus.unread_count(s, "beta") == 2
        bus.mark_all_seen(s, "beta")          # 模擬 write-chars 即時投遞後標記
        assert bus.unread_count(s, "beta") == 0
        assert bus.read_new(s, "beta") == []  # hook 不會重複注入
        print("[OK] unread_count + mark_all_seen 防重複注入")


def test_corrupt_line_tolerated():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_base(tmp)
        s = "sess4"
        bus.append(s, "beta", "alpha", "good1")
        # 故意寫一行壞 JSON
        with open(bus.inbox_path(s, "beta"), "a", encoding="utf-8") as f:
            f.write("這行不是 JSON\n")
        bus.append(s, "beta", "alpha", "good2")
        bodies = [m["body"] for m in bus.read_new(s, "beta")]
        assert bodies == ["good1", "good2"], bodies  # 壞行被跳過，好訊息不受影響
        print("[OK] 單行損毀被容忍，不癱瘓整箱")


def test_concurrent_append_no_loss():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_base(tmp)
        s = "sess5"
        N = 20

        def worker(frm):
            for i in range(N):
                bus.append(s, "beta", frm, f"{frm}-{i}")

        threads = [threading.Thread(target=worker, args=(f"a{j}",)) for j in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        msgs = bus._all_msgs(s, "beta")
        assert len(msgs) == 4 * N, f"預期 {4*N} 則，實得 {len(msgs)}"
        # 每行都是合法 JSON（無交錯損毀）
        with open(bus.inbox_path(s, "beta"), encoding="utf-8") as f:
            for line in f:
                json.loads(line)
        print(f"[OK] 4 執行緒並發 append {4*N} 則無遺失、無交錯損毀")


def test_drain_deliver_success():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_base(tmp)
        s = "sess6"
        bus.append(s, "beta", "alpha", "m1")
        bus.append(s, "beta", "alpha", "m2")
        got = []
        done, total = bus.drain_deliver(s, "beta", lambda m: got.append(m["body"]) or True)
        assert (done, total) == (2, 2), (done, total)
        assert got == ["m1", "m2"]
        assert bus.read_new(s, "beta") == []  # 水印已推進，不重複
        print("[OK] drain_deliver 全成功 → 水印推進、不重複投遞")


def test_drain_deliver_partial_failure_keeps_rest():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_base(tmp)
        s = "sess7"
        for b in ("m1", "m2", "m3"):
            bus.append(s, "beta", "alpha", b)
        # 第 2 則投遞失敗（模擬 pane 中途關閉）
        done, total = bus.drain_deliver(s, "beta", lambda m: m["body"] != "m2")
        assert (done, total) == (1, 3), (done, total)
        # 失敗起的訊息留箱：hook 之後仍領得到 m2/m3（不遺失）
        bodies = [m["body"] for m in bus.read_new(s, "beta")]
        assert bodies == ["m2", "m3"], bodies
        print("[OK] drain_deliver 中途失敗 → 剩餘留箱不遺失")


def test_drain_deliver_exception_keeps_rest():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_base(tmp)
        s = "sess8"
        bus.append(s, "beta", "alpha", "m1")
        bus.append(s, "beta", "alpha", "m2")

        def boom(m):
            raise RuntimeError("write-chars 炸了")

        done, total = bus.drain_deliver(s, "beta", boom)
        assert (done, total) == (0, 2), (done, total)
        bodies = [m["body"] for m in bus.read_new(s, "beta")]
        assert bodies == ["m1", "m2"], bodies
        print("[OK] drain_deliver deliver 丟例外 → 全部留箱不遺失")


def test_drain_deliver_cap():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_base(tmp)
        s = "sess9"
        for i in range(5):
            bus.append(s, "beta", "alpha", f"m{i}")
        done, total = bus.drain_deliver(s, "beta", lambda m: True, max_msgs=3)
        assert (done, total) == (3, 5), (done, total)
        # 超出上限的留箱，下輪領取（持鎖時間有界，防餓死其他寄件者）
        bodies = [m["body"] for m in bus.read_new(s, "beta")]
        assert bodies == ["m3", "m4"], bodies
        print("[OK] drain_deliver max_msgs 上限 → 超出留箱、持鎖有界")


def test_per_recipient_lock_paths():
    # 每收件箱一把鎖（防跨收件者線頭阻塞）：不同 agent 的鎖檔必須不同
    assert bus._lock_path("s", "alpha") != bus._lock_path("s", "beta")
    assert bus._lock_path("s", "alpha") == bus._lock_path("s", "alpha")
    print("[OK] per-recipient 鎖路徑分離")


def test_role_path_generation():
    import sys, os as _os
    sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
    import teamops
    p1 = teamops._role_path("s", "alpha", gen="111_1")
    p2 = teamops._role_path("s", "alpha", gen="111_2")
    pat = teamops._role_path("s", "alpha")  # gen=None → glob pattern
    assert p1 != p2 and pat.endswith("_*.txt")
    import fnmatch
    assert fnmatch.fnmatch(p1, pat) and fnmatch.fnmatch(p2, pat)
    print("[OK] rolefile 世代 token 路徑唯一、glob pattern 能涵蓋")


def test_oneline_sanitize():
    import sys, os as _os
    sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
    import teamops
    assert teamops._oneline("第一行\n第二行\r\n第三行") == "第一行 第二行 第三行"
    assert teamops._oneline("單行不變") == "單行不變"
    m = {"from": "alpha", "to": "beta", "body": "a\nb"}
    assert "\n" not in teamops._fmt_msg(m)  # 投遞字串保證單行
    print("[OK] _oneline 換行壓平 + _fmt_msg 無換行")


if __name__ == "__main__":
    test_append_and_read_new()
    test_watermark_only_new()
    test_unread_count_and_mark_seen()
    test_corrupt_line_tolerated()
    test_concurrent_append_no_loss()
    test_drain_deliver_success()
    test_drain_deliver_partial_failure_keeps_rest()
    test_drain_deliver_exception_keeps_rest()
    test_drain_deliver_cap()
    test_per_recipient_lock_paths()
    test_role_path_generation()
    test_oneline_sanitize()
    print("\n全部通過 ✅")
