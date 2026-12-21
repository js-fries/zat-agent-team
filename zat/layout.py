"""均分布局 —— 依隊員數量選模板，把單列收斂成等寬欄（MAIN|alpha|beta|... 各 ~100/N%）。

設計（2026-06-01 使用者回饋後重寫）：
- 不再用「判斷多一個就拆一半」的鬆散增量；改為「依目前 pane 數 N → 算出固定目標邊界
  → 確定性逐邊界對位」。
- zellij resize 是相對增量（每步約 5%），且 dump-layout 只給整數 %（12 實為 12.5，
  有 ±1~2 量化雜訊）。故用「防震盪」收斂：誤差持續下降就繼續推，一旦不再下降＝已達
  grid 量化極限，立刻停手（不再瞎調造成 30/25/22/22 那種卡死）。
- 對暫態結構（pane 剛建立、claude 還在載入）會重試讀取，讀不到扁平單列才放棄。
"""
from __future__ import annotations

import time
import zellij_adapter as zj

TOLERANCE = 2       # 單邊界容差 %。⚠️ 2026-07-02 實測：zellij resize 固定 6 欄/步、無法指定量
                    # （`action resize` 不收 amount 參數）→ 可達位置以 6 欄量化，最佳只能收到
                    # 半步（±3 欄 ≈ ±2.5%）。tol=2 即最佳；收更緊只會空轉震盪，勿再調小。
MAX_PASSES = 28     # 單邊界最多 resize 次數（50→0 需 ~10 步，給足餘裕）
SETTLE_RETRIES = 5  # 結構暫態重試
SETTLE_WAIT = 0.4
COLS = 4            # 每橫排最多格數（含 MAIN）；超過往下排放 → column-major 網格
STEP_CELLS_EST = 6  # zellij resize 實測固定步幅（欄）；供 max_passes 依寬度估算與 cell 容差用。
                    # 2026-07-23 Codex 紅隊：事後 resize 最佳僅達 ±半步（≈3 欄），非完美等寬。


def _read_flat_row(session: str):
    """讀「扁平單列」的 (terminal_ids, sizes)；暫態重試。回傳 (ids, n) 或 (None, 0)。"""
    for _ in range(SETTLE_RETRIES):
        ids = zj.row_terminal_ids(session)
        n = len(ids)
        sizes = zj.row_sizes(session)
        if n >= 2 and len(sizes) == n:
            return ids, n
        time.sleep(SETTLE_WAIT)
    return None, 0


def _flat_row_cells(session: str):
    """精確 cell 幾何讀『扁平單列』：回傳依 x 排序的 [{id,x,w}]，或 None（非單列/讀不到）。

    與 equalize_grid 同源（pane_geometry），去掉 dump-layout 整數 % 的 ±1~2% 量化雜訊——
    後者在多邊界時累積成 ±1.5% 測量誤差，使防震盪迴圈誤判「誤差變大」而提早收手，停在
    比量化極限更差的位置（n=4 尤明顯）。依 x 排序，不靠 terminal_N 數字序（Codex 紅隊）。
    """
    rows = _rows_by_y(session)
    if not rows or len(rows) != 1:
        return None
    cells = sorted(rows[0], key=lambda c: c["x"])
    if len(cells) < 2:
        return None
    return [{"id": c["id"], "x": c["x"], "w": c["w"]} for c in cells]


def _read_row_cells_settled(session: str, want_n=None):
    """結構暫態重試 + 連續兩次幾何相同才採信（防 resize 後暫態快照，Codex 紅隊）。不符回 last。"""
    prev = None
    last = None
    for _ in range(SETTLE_RETRIES):
        cells = _flat_row_cells(session)
        if cells and (want_n is None or len(cells) == want_n):
            sig = tuple((c["id"], c["x"], c["w"]) for c in cells)
            if sig == prev:
                return cells
            prev, last = sig, cells
        else:
            prev = None
        time.sleep(SETTLE_WAIT)
    return last


def equalize_row(session: str, tol: int = TOLERANCE, max_passes: int = MAX_PASSES) -> bool:
    """依 pane 數 N 把單列收斂到 ~100/N% 等寬。回傳是否達標（品質報告）。

    2026-07-23（Codex 紅隊後改）：測量改用**精確 cell 幾何**（pane_geometry），在 cell 空間
    逐累積邊界對位——消除舊 dump-layout 整數 % 的量化雜訊造成的「提早收手」。max_passes 依
    實際寬度估算（避免 50%→25% 首邊界在寬螢幕撞固定上限）。幾何讀不到 → fallback 舊 % 路徑
    （`_equalize_row_pct`，保穩健）。仍受 zellij resize 固定步幅限制：最佳僅達 ±半步，不承諾完美等寬。
    """
    cells = _read_row_cells_settled(session)      # 初始 settle + 偵測扁平單列
    if cells is None:
        return _equalize_row_pct(session, tol=tol, max_passes=max_passes)
    n = len(cells)
    if n <= 1:
        return True
    total = sum(c["w"] for c in cells) or 1
    target_w = total / n
    tol_cells = max(2, STEP_CELLS_EST // 2)                 # ≈半步；量化下可達下限
    passes = max(max_passes, total // STEP_CELLS_EST + 6)   # 依寬度估足夠步數
    movers = [f"terminal_{c['id']}" for c in cells]          # 依 x 排序後的 mover
    init_ids = [c["id"] for c in cells]                       # 起始 id 序（供中途結構突變偵測）

    for i in range(n - 1):
        desired_cum = (i + 1) * target_w                    # 邊界 i 的絕對 cell 位置
        prev_err = None
        last_amount = None
        for _ in range(passes):
            cur = _flat_row_cells(session)
            # 數量或 id 序列變更（AGY 紅隊 D3：同數量 id 抽換也算突變）→ 放棄不亂調 stale id
            if not cur or len(cur) != n or [c["id"] for c in cur] != init_ids:
                return False
            cum = sum(c["w"] for c in cur[:i + 1])
            err = abs(cum - desired_cum)
            if err <= tol_cells:
                break
            if prev_err is not None and err >= prev_err:
                if last_amount is not None:                 # overshoot/無進展 → 退一步落最佳位
                    rev = "increase" if last_amount == "decrease" else "decrease"
                    zj.resize_pane(movers[i], rev, "right", session=session)
                    time.sleep(0.15)
                break
            prev_err = err
            last_amount = "decrease" if cum > desired_cum else "increase"
            zj.resize_pane(movers[i], last_amount, "right", session=session)
            time.sleep(0.15)

    final = _flat_row_cells(session)
    if not final or len(final) != n:
        return False
    return max(abs(c["w"] - target_w) for c in final) <= tol_cells + STEP_CELLS_EST


def _equalize_row_pct(session: str, tol: int = TOLERANCE, max_passes: int = MAX_PASSES) -> bool:
    """Fallback：dump-layout 整數 % 讀取路徑（pane_geometry 讀不到欄位時用；行為同 2026-06-01 版）。

    保留原「累積邊界 + 防震盪」邏輯不動——當精確 cell 幾何不可用時仍能均分（雖受 % 量化雜訊）。
    """
    ids, n = _read_flat_row(session)
    if n == 0:
        # 可能只有 MAIN 一個 pane（無隊員）→ 視為已均分；否則結構非扁平單列，不亂動
        return len(zj.row_terminal_ids(session)) <= 1
    if n <= 1:
        return True
    target = 100.0 / n

    for i in range(n - 1):
        desired_cum = (i + 1) * target          # pane i 右邊界的絕對位置（%）
        prev_err = None
        last_amount = None
        for _ in range(max_passes):
            sizes = zj.row_sizes(session)
            if len(sizes) != n:
                return False                     # 結構變了（pane 增減），放棄不亂調
            cum = sum(sizes[:i + 1])
            err = abs(cum - desired_cum)
            if err <= tol:
                break                            # 已到位
            if prev_err is not None and err >= prev_err:
                # overshoot：剛才那步把誤差弄大了 → 退回一步，落在看過的最佳位置（防止停在較差處）
                if last_amount is not None:
                    rev = "increase" if last_amount == "decrease" else "decrease"
                    zj.resize_pane(ids[i], rev, "right", session=session)
                    time.sleep(0.12)
                break
            prev_err = err
            last_amount = "decrease" if cum > desired_cum else "increase"
            zj.resize_pane(ids[i], last_amount, "right", session=session)
            time.sleep(0.12)

    sizes = zj.row_sizes(session)
    # grid 量化下單格最大偏差容忍 tol + 一格步幅；回傳僅作品質報告
    return len(sizes) == n and max(abs(s - target) for s in sizes) <= tol + 5


def grid_nav_plan(k: int) -> tuple[int, int, str]:
    """純函式：第 k 個（0-based）新 pane 的「導航計畫」+ 分割方向。

    zellij 0.44 沒有 by-id focus，只能用 move-focus 導航。約定：每次建立前先把焦點
    歸零到 MAIN(0,0)，再依本計畫往右 rights 次、往下 downs 次，到達「要被分割的既有
    pane」，最後以 direction 切出第 k 個 pane。column-major 網格、row-major 建立。

    回傳 (rights, downs, direction)。格位 (row,col)=divmod(k, COLS)：
    - row==0：append 到第一排 → 目標 (0,col-1)，往 right 切。
    - row>=1：目標＝正上方 (row-1,col)，往 down 切（該欄獨立縱切 → 最後一排不滿時
      其餘欄維持整高，符合 mockup）。
    """
    row, col = divmod(k, COLS)
    if row == 0:
        return max(col - 1, 0), 0, "right"
    return col, row - 1, "down"


def _reset_focus_to_main(session: str) -> None:
    """spam move-focus up/left → 確定性回到左上角 MAIN(0,0)（邊界 no-op，與先前焦點無關）。"""
    for _ in range(8):
        zj.move_focus("up", session=session)
        time.sleep(0.04)
    for _ in range(8):
        zj.move_focus("left", session=session)
        time.sleep(0.04)


def focus_grid_target(session: str, k: int) -> str:
    """把焦點移到「第 k 個 pane 要分割的既有 pane」，回傳分割方向。

    執行 grid_nav_plan：歸零到 MAIN → right×rights → down×downs。teamops 取回 direction
    後直接 new-pane（new-pane 會分割「目前焦點」pane）。

    關鍵（2026-06-02 真機修正）：在「第一排→第二排」轉換點（k==COLS）先把第一排各欄
    均分等寬。之後每個 down-split 都是縱切、繼承所屬欄的等寬 → 各排欄寬恆等、自動對齊，
    完全不必事後對下排做 resize（非對稱樹下事後 resize 下排會錯亂，例如 4+3 尾排）。
    一次即可：down-split 不改欄寬，後續各排都繼承同一組等寬欄。
    """
    rights, downs, direction = grid_nav_plan(k)
    if k == COLS:                                 # row0 已滿、即將下切 row1：先均分第一排
        equalize_row(session)
        time.sleep(0.2)
    _reset_focus_to_main(session)
    for _ in range(rights):
        zj.move_focus("right", session=session)
        time.sleep(0.08)
    for _ in range(downs):
        zj.move_focus("down", session=session)
        time.sleep(0.08)
    return direction


def _rows_by_y(session: str):
    """把目前所有 terminal pane 依 y 分排（容差 1），排內依 x 左→右。

    回傳 list[list[cell]]（外層依 y 由上到下）；每個 cell＝{id,x,y,w,h}。讀不到回 None。
    """
    geo = zj.pane_geometry(session)
    if not geo:
        return None
    rows: dict[int, list[dict]] = {}
    for p in sorted(geo, key=lambda p: (p["y"], p["x"])):
        key = next((yk for yk in rows if abs(yk - p["y"]) <= 1), p["y"])
        rows.setdefault(key, []).append(p)
    return [rows[y] for y in sorted(rows)]


def equalize_grid(session: str, tol: int = TOLERANCE, max_passes: int = MAX_PASSES) -> bool:
    """多排網格：只均分**最上排**各欄寬到 ~100/COLS%；下排靠 down-split 繼承等寬欄。

    關鍵（2026-06-02 真機定版）：建立時已在 row0→row1 轉換點先把第一排均分（見
    focus_grid_target），之後每個 down-split 縱切繼承等寬欄 → 各排欄寬恆等、天生對齊。
    故收尾 balance 只需把最上排再對齊一次即可（idempotent）；**不可**對下排做 resize——
    非對稱樹（尾排不滿、有整高欄）下事後 resize 下排會把欄寬弄亂（4+3 → 70/8/35 慘案）。
    寬度來源＝list-panes 幾何；沿用累積邊界 + 防震盪 + overshoot 退一步。
    """
    rows = None
    for _ in range(SETTLE_RETRIES):
        rows = _rows_by_y(session)
        if rows and sum(len(r) for r in rows) >= 2:
            break
        time.sleep(SETTLE_WAIT)
    if not rows:
        return False

    top = rows[0]                                 # 最上排（y 最小）＝各欄頭，定義欄寬
    c = len(top)
    if c <= 1:
        return True
    movers = [f"terminal_{cell['id']}" for cell in top]   # 左→右
    target = 100.0 / c                            # 最上排為滿排 → 每欄 100/COLS%
    total_w = sum(cell["w"] for cell in top) or 1
    passes = max(max_passes, total_w // STEP_CELLS_EST + 6)  # 2026-07-23：依寬度估足夠步數（與 row 一致）

    def top_pcts():
        cur = _rows_by_y(session)
        if not cur:
            return None
        row = cur[0]
        total = sum(x["w"] for x in row) or 1
        return [x["w"] * 100.0 / total for x in row]

    for i in range(c - 1):
        desired_cum = (i + 1) * target
        prev_err = None
        last_amount = None
        for _ in range(passes):
            pj = top_pcts()
            if pj is None or len(pj) != c:
                break                             # 結構變了，跳過不亂調
            cum = sum(pj[:i + 1])
            err = abs(cum - desired_cum)
            if err <= tol:
                break
            if prev_err is not None and err >= prev_err:
                if last_amount is not None:       # overshoot → 退回一步，落最佳位置
                    rev = "increase" if last_amount == "decrease" else "decrease"
                    zj.resize_pane(movers[i], rev, "right", session=session)
                    time.sleep(0.12)
                break
            prev_err = err
            last_amount = "decrease" if cum > desired_cum else "increase"
            zj.resize_pane(movers[i], last_amount, "right", session=session)
            time.sleep(0.12)
    return True


def balance(session: str) -> bool:
    """對外入口：依目前 pane 數選布局模板並套用。

    - n<=1：只有 MAIN，無需動。
    - n<=COLS：單列等寬（走已驗證的 equalize_row，dump-layout 扁平讀取）。
    - n>COLS：column-major 網格，**逐排**均分各 cell 寬（equalize_grid，幾何讀取）；
      列高由 down-split 天生 50/50，最後一排不滿時該欄維持寬度（符合 mockup）。
    """
    ids = zj.row_terminal_ids(session)
    n = len(ids)
    if n <= 1:
        return True
    if n <= COLS:
        return equalize_row(session)
    return equalize_grid(session)
