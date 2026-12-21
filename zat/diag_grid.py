#!/usr/bin/env python
"""網格布局真機診斷 —— 在 zellij session 內執行，把輸出貼回給 Claude 驗證。

驗證兩個尚未真機確認的假設：
  ①list-panes --json 的幾何欄位名（pane_x/pane_columns…）是否被 pane_geometry 正確讀到。
  ②欄寬均分後是否真的等寬（resize -p terminal_i right 是否移動整欄邊界）。
"""
import os
import sys
import json

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import zellij_adapter as zj  # noqa: E402
import layout  # noqa: E402

sess = os.environ.get("ZELLIJ_SESSION_NAME", "")
print(f"== session = {sess or '(空，靠當前 zellij)'} ==\n")

# 1) pane_geometry 解析結果（空 = 欄位名沒對上，需看 §3 真實欄位修正）
geo = zj.pane_geometry(sess or None)
print(f"[1] pane_geometry()  共 {len(geo)} 個 terminal pane：")
print(json.dumps(geo, ensure_ascii=False, indent=2))

# 2) row_terminal_ids（movers 來源）
print("\n[2] row_terminal_ids():", zj.row_terminal_ids(sess or None))

# 3) 第一個 terminal pane 的「原始」欄位名（純量欄位），供 geo 為空時對照
raw = zj.list_panes(sess or None)
term = next((p for p in raw if not p.get("is_plugin")), None)
print("\n[3] 原始 list-panes 第一個 terminal pane 的純量欄位：")
if term:
    print(json.dumps({k: v for k, v in term.items()
                      if not isinstance(v, (dict, list))}, ensure_ascii=False, indent=2))
else:
    print("  (沒抓到 terminal pane)")

# 4) 跑一次 balance，再看欄寬是否收斂
print("\n[4] balance() ...")
ok = layout.balance(sess or None)
geo2 = zj.pane_geometry(sess or None)
if geo2:
    miny = min(p["y"] for p in geo2)
    heads = sorted([p for p in geo2 if p["y"] == miny], key=lambda p: p["x"])
    total = sum(p["w"] for p in heads) or 1
    pcts = [round(p["w"] * 100.0 / total, 1) for p in heads]
    print(f"   balance 回傳 = {ok}；最上排欄寬% = {pcts}（理想各 {round(100/len(heads),1)}）")
else:
    print(f"   balance 回傳 = {ok}；pane_geometry 仍為空 → 看 §3 修欄位名")
