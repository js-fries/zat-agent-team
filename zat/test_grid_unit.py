"""網格布局確定性單元測試（不需 live zellij）。

涵蓋：
1. grid_anchor —— 依目前 pane 數 k 決定新 pane 的 (錨點, 方向)，驗證 column-major 落點。
2. equalize_columns —— 模擬 zellij 欄寬 resize（邊界移動），驗證收斂到 ~100/C%。
"""
import zellij_adapter as zj
import layout

STEP = 5    # 實機 resize 約 5% 一步
MIN = 5


# ---- grid_nav_plan ---------------------------------------------------------

def run_nav_cases():
    """COLS=4：第 k 個新 pane 的導航計畫 (自 MAIN 往右 rights、往下 downs, 方向)。"""
    assert layout.COLS == 4, "本測試假設 COLS=4"
    # k -> (rights, downs, direction)
    expect = {
        1: (0, 0, "right"),   # row0 col1：留在 MAIN 往右切
        2: (1, 0, "right"),   # row0 col2：右1 到 (0,1) 往右切
        3: (2, 0, "right"),   # row0 col3
        4: (0, 0, "down"),    # row1 col0：留在 MAIN 往下切
        5: (1, 0, "down"),    # row1 col1：右1 到 (0,1) 往下切
        6: (2, 0, "down"),    # row1 col2
        7: (3, 0, "down"),    # row1 col3
        8: (0, 1, "down"),    # row2 col0：右0、下1 到 (1,0) 往下切
        9: (1, 1, "down"),    # row2 col1：右1、下1 到 (1,1) 往下切
    }
    allok = True
    for k, exp in expect.items():
        got = layout.grid_nav_plan(k)
        ok = (got == exp)
        allok &= ok
        print(f"  [{'PASS' if ok else 'FAIL'}] k={k}: -> {got}  expect {exp}")
    return allok


# ---- equalize_grid（逐排均分；模擬「每排各自獨立邊界」的真機行為）-----------

GRID_FLOOR = 4.5   # 5% 量化 grid：非 5 倍數 target（C=3）收斂下限 ~3-4%


def make_grid_sim(rows):
    """rows：list[list[寬%]]，每排總和 100。模擬「逐排獨立」幾何 + 邊界 resize。

    terminal id 依建立序：row0=terminal_0..、row1 接續編號（row-major），與真機一致。
    resize_pane(terminal_i) 只動該 cell 所屬「那一排」的邊界（呼應真機 resize 不連動他排）。
    """
    state = {"rows": [list(r) for r in rows]}
    # id -> (row, col)
    idmap = {}
    nid = 0
    for r, row in enumerate(state["rows"]):
        for col in range(len(row)):
            idmap[nid] = (r, col)
            nid += 1

    def pane_geometry(session=None):
        geo = []
        for r, row in enumerate(state["rows"]):
            x = 0
            for col, w in enumerate(row):
                # 反查 id
                pid = next(i for i, rc in idmap.items() if rc == (r, col))
                geo.append({"id": pid, "x": x, "y": r * 100, "w": int(w), "h": 90})
                x += int(w)
        return geo

    def row_terminal_ids(session=None):
        return [f"terminal_{i}" for i in range(nid)]

    def resize_pane(pane_id, amount, border, session=None):
        i = int(str(pane_id).split("_")[1])
        if i not in idmap or border != "right":
            return
        r, col = idmap[i]
        row = state["rows"][r]
        if col >= len(row) - 1:
            return
        d = -STEP if amount == "decrease" else STEP
        if MIN <= row[col] + d and MIN <= row[col + 1] - d:
            row[col] += d
            row[col + 1] -= d

    return state, pane_geometry, row_terminal_ids, resize_pane


def run_grid_case(name, rows):
    state, pg, rti, rp = make_grid_sim(rows)
    zj.pane_geometry, zj.row_terminal_ids, zj.resize_pane = pg, rti, rp
    layout.time.sleep = lambda *a, **k: None
    ok = layout.equalize_grid("sim")
    final = state["rows"]
    # equalize_grid 只均分最上排（下排靠 build 時 down-split 繼承等寬欄，非此處 resize）。
    top = final[0]
    total = sum(top) or 1
    t = total / len(top)
    worst = max(abs(w - t) for w in top)
    worst_pct = worst * 100.0 / total                 # 以「佔總寬 %」評比，與 total 單位無關
    verdict = "PASS" if worst_pct <= GRID_FLOOR else "FAIL"
    print(f"  [{verdict}] {name}: top {rows[0]} -> {top} (maxdev={worst_pct:.1f}%, ret={ok})")
    return verdict == "PASS"


print("=== grid_nav_plan 導航計畫測試（COLS=4）===")
allok = run_nav_cases()
# 注意：尾排只佔左側部分寬度（右側被整高欄覆蓋），故尾排總和 = 格數*25，非 100；
# row0 永遠滿排（sum 100）→ 提供全寬基準 fullwidth=100。目標欄線固定 25/50/75。
print("=== equalize_grid 逐排對齊全寬欄格測試 ===")
allok &= run_grid_case("單排 4 BSP", [[55, 20, 15, 10]])
allok &= run_grid_case("單排 4 重歪斜", [[70, 10, 10, 10]])
allok &= run_grid_case("2 排各 4（兩排都歪）", [[49, 25, 13, 13], [49, 25, 13, 13]])
allok &= run_grid_case("2 排 4+2（尾排不滿，佔左 50%）", [[49, 25, 13, 13], [35, 15]])
allok &= run_grid_case("2 排 4+3（尾排不滿，佔左 75%）", [[49, 25, 13, 13], [40, 20, 15]])
allok &= run_grid_case("2 排 4+1（尾排單格，佔左 25% 不動）", [[55, 20, 15, 10], [25]])
# 2026-07-23：寬 400 欄極歪起始，首邊界 85%→25% 需 ~48 步；驗證 max_passes 依寬度自適應
# （舊固定 28 步不夠會停在 ~50% 失衡）。
allok &= run_grid_case("寬400 單排4 極歪（測寬度自適應步數）", [[340, 20, 20, 20]])
print("=== 結果:", "全部通過" if allok else "有失敗", "===")
import sys
sys.exit(0 if allok else 1)
