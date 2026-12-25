"""zat zellij 互動層實測（對真實背景 session，用假指令 pane，不燒 claude）。
用法：python test_live.py <session>
"""
import os, sys, time
import zellij_adapter as zj

S = sys.argv[1] if len(sys.argv) > 1 else "zat-selftest"
ok = True


def check(label, cond, detail=""):
    global ok
    mark = "OK" if cond else "XX"
    if not cond:
        ok = False
    print(f"  [{mark}] {label} {detail}")


print(f"=== 對 session {S} 測試 zellij_adapter ===")

# 1. list_panes JSON 解析
panes = zj.list_panes(S)
check("list_panes 解析", len(panes) >= 1, f"(panes={len(panes)})")

# 2. max_terminal_id（建立前，MAIN=0）
mt0 = zj.max_terminal_id(S)
check("max_terminal_id 初始", mt0 is not None, f"(={mt0})")

# 3. new_pane（假指令）+ before/after diff 解析 pane_id
before = zj.pane_ids_snapshot(S)
# 用 cat 當 REPL：echo marker 後 cat 回顯 stdin，可驗證 write_chars 送達（sleep 不回顯）
zj.new_pane("worker1", os.path.expanduser("~"), ["bash", "-lc", "echo ZAT_READY_MARKER; cat"],
            session=S, close_on_exit=True)
time.sleep(1.5)
new_pid = None
for _ in range(5):
    fresh = list(zj.pane_ids_snapshot(S) - before)
    if len(fresh) == 1:
        new_pid = fresh[0]
        break
    time.sleep(0.5)
check("new_pane + diff 解析 pane_id", new_pid is not None, f"(new_pid={new_pid})")

# 4. max_terminal_id 應變大
mt1 = zj.max_terminal_id(S)
check("max_terminal_id 遞增", mt1 != mt0, f"({mt0}->{mt1})")

# 5. rename
if new_pid:
    zj.rename_pane(new_pid, "worker1", session=S)
    time.sleep(0.5)
    names = [(p.get("name") or p.get("title") or "") for p in zj.list_panes(S)]
    check("rename_pane 生效", any("worker1" in n for n in names), f"(names={names})")

# 6. dump_screen 應含 marker
if new_pid:
    time.sleep(0.5)
    scr = zj.strip_ansi(zj.dump_screen(new_pid, session=S))
    check("dump_screen 讀到輸出", "ZAT_READY_MARKER" in scr,
          f"(screen tail: {scr.strip().splitlines()[-1:] if scr.strip() else '(空)'})")

# 7. write_chars + write_byte（送一行 echo）
if new_pid:
    zj.write_chars(new_pid, "echo ZAT_TELL_OK", session=S)
    time.sleep(0.3)
    zj.write_byte(new_pid, zj.ENTER, session=S)
    time.sleep(1.0)
    scr = zj.strip_ansi(zj.dump_screen(new_pid, session=S))
    check("write_chars+Enter 送達", "ZAT_TELL_OK" in scr, "")

# 8. close_pane
if new_pid:
    zj.close_pane(new_pid, session=S)
    time.sleep(1.0)
    after_ids = zj.pane_ids_snapshot(S)
    check("close_pane 移除 pane", new_pid not in after_ids, f"(remaining={sorted(after_ids)})")

print("=== 結果:", "全部通過" if ok else "有失敗", "===")
sys.exit(0 if ok else 1)
