"""Live：bus 檔案爭用壓測（盲點①，2026-06-30 顧問交叉點名）。

真多程序同時對同一收件箱 append + drain，驗證：
- 無丟失（所有投遞的訊息最終都被收到）
- 無重複（at-least-once 語義下，正常無 crash 時應 exactly-once）
- 無崩潰（Windows PermissionError / database-locked 類爭用未擊穿鎖層）

用真 subprocess（非 thread）才能逼出 Windows 跨程序檔鎖爭用。
"""
import os
import sys
import json
import subprocess
import collections

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bus

SESS = f"__contend_{os.getpid()}"
N_SENDERS = 6
PER_SENDER = 40
HERE = os.path.dirname(os.path.abspath(__file__))
_fail = 0


def check(c, m):
    global _fail
    print(("  [PASS] " if c else "  [FAIL] ") + m)
    if not c:
        _fail += 1


# 子程序腳本：N 個 sender 各 append PER_SENDER 則到同一收件箱 'sink'
SENDER_SRC = f"""
import os, sys
sys.path.insert(0, {HERE!r})
import bus
sess, who, n = sys.argv[1], sys.argv[2], int(sys.argv[3])
for i in range(n):
    bus.append(sess, "sink", who, f"{{who}}#{{i}}")
"""

try:
    bus.clear(SESS)
    sender_py = os.path.join(HERE, f"_contend_sender_{os.getpid()}.py")
    with open(sender_py, "w", encoding="utf-8") as f:
        f.write(SENDER_SRC)

    env = dict(os.environ)
    env["CLAUDE_ALLOW_FOREIGN_SCRIPT"] = "1"
    procs = []
    for s in range(N_SENDERS):
        p = subprocess.Popen([sys.executable, sender_py, SESS, f"s{s}", str(PER_SENDER)],
                             env=env)
        procs.append(p)
    for p in procs:
        p.wait()

    # 全部投遞完，讀回收件箱
    msgs = bus._all_msgs(SESS, "sink")
    expected = N_SENDERS * PER_SENDER
    check(len(msgs) == expected,
          f"無丟失：投遞 {expected} 則，實收 {len(msgs)} 則")

    bodies = [m["body"] for m in msgs]
    dup = [b for b, c in collections.Counter(bodies).items() if c > 1]
    check(not dup, f"無重複 body（重複={dup[:5]}）")

    ids = sorted(m["id"] for m in msgs)
    check(ids == list(range(1, len(msgs) + 1)),
          f"id 連續無撞（1..{len(msgs)}）—— append 鎖序列化成功")

    # 每個 sender 的 PER_SENDER 則都齊
    per = collections.Counter(b.split("#")[0] for b in bodies)
    all_complete = all(per[f"s{s}"] == PER_SENDER for s in range(N_SENDERS))
    check(all_complete, f"每 sender 訊息齊全：{dict(per)}")

    os.unlink(sender_py)

finally:
    bus.clear(SESS)
    sp = os.path.join(HERE, f"_contend_sender_{os.getpid()}.py")
    if os.path.exists(sp):
        os.unlink(sp)

print()
print("全部通過 ✅" if not _fail else f"{_fail} 項失敗 ❌")
sys.exit(1 if _fail else 0)
