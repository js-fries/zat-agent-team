"""equalize_row 演算法確定性單元測試（模擬 zellij，不需 live zellij）。

兩條路徑都測：
- **cell 路徑（2026-07-23 主路徑）**：patch pane_geometry 給精確 cell 幾何，驗證在 cell 空間
  逐邊界收斂到量化下最佳（多寬度 80/120/240/400 × N=2~6）、結構變更即中止、不早停。
- **% fallback 路徑**：pane_geometry 回空 → equalize_row 應 fallback 到 _equalize_row_pct，
  沿用舊 dump-layout 整數 % 邏輯（保穩健，行為不變）。
另做資訊性對比：同起始下 cell 路徑 dev 不劣於 % 路徑。
"""
import zellij_adapter as zj
import layout

STEP = 6    # 對齊 layout.STEP_CELLS_EST（實機 resize 固定步幅，欄）
MINW = 6


# ---- cell 幾何模擬（主路徑）------------------------------------------------

def make_cell_sim(widths, step=STEP, minw=MINW):
    """widths：各 pane 寬（cells），單一橫排。resize_pane 移動 i/i+1 邊界（總寬守恆）。"""
    state = {"w": [int(x) for x in widths]}
    n = len(widths)

    def pane_geometry(session=None):
        geo, x = [], 0
        for i, w in enumerate(state["w"]):
            geo.append({"id": i, "x": x, "y": 0, "w": int(w), "h": 50})
            x += int(w)
        return geo

    def row_terminal_ids(session=None):
        return [f"terminal_{i}" for i in range(n)]

    def row_sizes(session=None):     # dump-layout 整數 % 視圖（含捨入雜訊；fallback 用）
        total = sum(state["w"]) or 1
        return [int(round(w * 100.0 / total)) for w in state["w"]]

    def resize_pane(pane_id, amount, border, session=None):
        i = int(str(pane_id).split("_")[1])
        s = state["w"]
        if border != "right" or i >= n - 1:
            return
        d = -step if amount == "decrease" else step
        if minw <= s[i] + d and minw <= s[i + 1] - d:
            s[i] += d
            s[i + 1] -= d

    return state, pane_geometry, row_terminal_ids, row_sizes, resize_pane


def _install(sim):
    state, pg, rti, rs, rp = sim
    zj.pane_geometry, zj.row_terminal_ids, zj.row_sizes, zj.resize_pane = pg, rti, rs, rp
    layout.time.sleep = lambda *a, **k: None
    return state


def run_cell_case(name, widths):
    state = _install(make_cell_sim(widths))
    ok = layout.equalize_row("sim")
    w = state["w"]
    n = len(w)
    total = sum(w)
    tw = total / n
    dev = max(abs(x - tw) for x in w)               # cell 偏差
    devpct = dev * 100.0 / total
    # 量化下可達下限＝半步(~3 cell)；容至一步(STEP) 仍算收斂成功，遠優於失衡態
    verdict = "PASS" if dev <= STEP else "FAIL"
    print(f"  [{verdict}] {name}: {widths} -> {w} "
          f"(tw={tw:.1f}, maxdev={dev:.1f}cell/{devpct:.1f}%, ret={ok})")
    return verdict == "PASS"


def run_abort_case(name, widths):
    """驗證：跑到一半 pane 數改變 → equalize_row 立即中止（回 False），不亂調殘局。"""
    state, pg, rti, rs, rp = make_cell_sim(widths)
    n0 = len(widths)
    calls = {"k": 0}

    def pg_shrink(session=None):
        calls["k"] += 1
        base = pg(session)
        if calls["k"] >= 3:                          # 第 3 次讀取時「少一個 pane」
            return base[:-1]
        return base
    zj.pane_geometry, zj.row_terminal_ids, zj.row_sizes, zj.resize_pane = pg_shrink, rti, rs, rp
    layout.time.sleep = lambda *a, **k: None
    ok = layout.equalize_row("sim")
    verdict = "PASS" if ok is False else "FAIL"      # 結構變 → 必須回 False
    print(f"  [{verdict}] {name}: 結構中途變動 → equalize_row 中止 (ret={ok})")
    return verdict == "PASS"


# ---- % fallback 路徑（pane_geometry 讀不到時）------------------------------

def run_fallback_case(name, sizes):
    """pane_geometry 回空 → equalize_row 應 fallback 到 _equalize_row_pct（舊 % 邏輯）。"""
    state, _pg, rti, rs, rp = make_cell_sim([s * 3 for s in sizes])  # 只借 rti/rs/rp 形狀
    # 用純 % 模擬（沿用舊模型）覆寫 rs/rp，並讓 pane_geometry 回空強制 fallback
    pct = {"sizes": list(sizes)}

    def row_sizes(session=None):
        return list(pct["sizes"])

    def resize_pane(pane_id, amount, border, session=None):
        i = int(str(pane_id).split("_")[1])
        s = pct["sizes"]
        if border != "right" or i >= len(s) - 1:
            return
        d = -5 if amount == "decrease" else 5        # 舊模型 STEP=5%
        if 5 <= s[i] + d and 5 <= s[i + 1] - d:
            s[i] += d
            s[i + 1] -= d

    zj.pane_geometry = lambda session=None: []
    zj.row_terminal_ids = lambda session=None: [f"terminal_{i}" for i in range(len(pct["sizes"]))]
    zj.row_sizes, zj.resize_pane = row_sizes, resize_pane
    layout.time.sleep = lambda *a, **k: None
    ok = layout.equalize_row("sim")                  # 內部應走 _equalize_row_pct
    final = pct["sizes"]
    n = len(final)
    target = 100 / n
    dev = max(abs(s - target) for s in final)
    verdict = "PASS" if dev <= 4.5 else "FAIL"       # 沿用舊 GRID_FLOOR
    print(f"  [{verdict}] {name}: {sizes} -> {final} (maxdev={dev:.1f}%, ret={ok})")
    return verdict == "PASS"


def run_compare(name, widths):
    """資訊性：同起始，cell 路徑 dev 不應劣於 % 路徑（證明改測量來源的價值）。"""
    s1 = _install(make_cell_sim(widths))
    layout._equalize_row_pct("sim")                  # 直接跑 fallback 於相同 cell 模擬
    w1 = s1["w"]
    n = len(w1)
    tw = sum(w1) / n
    dev_pct = max(abs(x - tw) for x in w1)
    s2 = _install(make_cell_sim(widths))
    layout.equalize_row("sim")                       # cell 路徑
    w2 = s2["w"]
    dev_cell = max(abs(x - tw) for x in w2)
    ok = dev_cell <= dev_pct + 1e-9
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}: %-path dev={dev_pct:.1f} vs "
          f"cell-path dev={dev_cell:.1f}  ({'cell 不劣' if ok else 'cell 較差!'})")
    return ok


print("=== equalize_row cell 路徑（多寬度 × N=2~6）===")
allok = True
# 240 欄基準（clean）
allok &= run_cell_case("240欄 N=2 (MAIN獨大)", [180, 60])
allok &= run_cell_case("240欄 N=3 (33%非整)", [120, 60, 60])
allok &= run_cell_case("240欄 N=4 (BSP歪斜)", [120, 60, 36, 24])
# 各寬度 N=4 BSP 起始（MAIN 50% 起）
allok &= run_cell_case("80欄 N=4", [40, 20, 12, 8])
allok &= run_cell_case("120欄 N=4", [60, 30, 18, 12])
allok &= run_cell_case("400欄 N=4 (寬螢幕,首邊界大移動)", [200, 100, 60, 40])
allok &= run_cell_case("240欄 N=5", [120, 60, 30, 18, 12])
allok &= run_cell_case("240欄 N=6", [120, 60, 30, 12, 9, 9])
allok &= run_cell_case("已均 240欄 N=4 (免動)", [60, 60, 60, 60])
allok &= run_cell_case("極歪斜 240欄 N=4", [216, 8, 8, 8])

print("=== 結構中途變動 → 中止 ===")
allok &= run_abort_case("240欄 N=4 中途少一格", [120, 60, 36, 24])

print("=== % fallback 路徑（pane_geometry 讀不到）===")
allok &= run_fallback_case("fb 3格 BSP", [50, 25, 25])
allok &= run_fallback_case("fb 4格 BSP", [50, 25, 12, 13])
allok &= run_fallback_case("fb 已歪斜 4格", [70, 10, 10, 10])

print("=== 資訊性對比：cell 不劣於 % ===")
allok &= run_compare("cmp 400欄 N=4", [200, 100, 60, 40])
allok &= run_compare("cmp 240欄 N=6", [120, 60, 30, 12, 9, 9])

print("=== 結果:", "全部通過" if allok else "有失敗", "===")
import sys
sys.exit(0 if allok else 1)
