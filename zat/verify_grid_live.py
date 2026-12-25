#!/usr/bin/env python
"""真機驗證網格建立 + 均分（用輕量 bash dummy pane，不開 claude）。

用法：python verify_grid_live.py <session> [N]
驗證 layout.focus_grid_target（move-focus 導航）+ new-pane 是否建出正確 column-major 網格，
以及 layout.balance 是否把欄寬均分。驗完自動關掉 dummy pane（不動 MAIN）。
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import zellij_adapter as zj  # noqa: E402
import layout  # noqa: E402

S = sys.argv[1]
N = int(sys.argv[2]) if len(sys.argv) > 2 else 7
CWD = os.path.expanduser("~")


def show_grid(tag):
    geo = zj.pane_geometry(S)
    if not geo:
        print(f"  [{tag}] pane_geometry 空！"); return
    # 依 y 分列（容差 1），列內依 x 排
    rows = {}
    for p in sorted(geo, key=lambda p: (p["y"], p["x"])):
        key = next((yk for yk in rows if abs(yk - p["y"]) <= 1), p["y"])
        rows.setdefault(key, []).append(p)
    print(f"  [{tag}] 共 {len(geo)} pane，{len(rows)} 列：")
    for y in sorted(rows):
        cells = rows[y]
        total = sum(c["w"] for c in cells) or 1
        desc = "  ".join(f"id{c['id']}(w={c['w']},{round(c['w']*100/total)}%)" for c in cells)
        print(f"     y={y}: {desc}")


print(f"== 驗證 session={S}, N={N} dummy ==")
for _ in range(N):
    k = len(zj.row_terminal_ids(S))            # 新 pane 將成為第 k 個
    direction = layout.focus_grid_target(S, k)
    time.sleep(0.15)
    zj.new_pane(f"dummy{k}", CWD, ["bash", "-lc", "sleep 600"], session=S,
                close_on_exit=True, direction=direction)
    time.sleep(0.8)

print("\n[A] 建立後（balance 前）：")
show_grid("built")

print("\n[B] balance() ...")
ok = layout.balance(S)
print("    balance 回傳 =", ok)
show_grid("balanced")

print("\n[C] 清理 dummy pane（保留 MAIN=terminal_0）...")
for tid in zj.row_terminal_ids(S):
    if tid != "terminal_0":
        zj.close_pane(tid, session=S)
        time.sleep(0.2)
print("    done. 剩餘:", zj.row_terminal_ids(S))
