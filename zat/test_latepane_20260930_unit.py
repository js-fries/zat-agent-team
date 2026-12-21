"""晚到 pane（zellij 高負載）競態的確定性單元測試（不需 live zellij）。

事故（2026-09-30 claude-team-0930-110442）：5 個 claude 同時開機，zellij 建 pane 延遲 75~85s。
backend._resolve_new_pane_id 只等 ~3.5s 就退回「拿最大 terminal id」→ 把 tester 的 pane 4 記成
integrator 並改名；下一員算格位時 pane 5 尚未出現，k 少算 1 → 切錯欄。resume 事後核驗只查
「pane id 存在」，兩員同記 pane 4 也回報成功。

涵蓋：
1. 新 pane 在預算內都沒出現、且最大 id 是既有 pane → runtime_id 必須為 None（不得撿既有隊員 pane）。
2. 新 pane 晚到（超過舊 3.5s 預算、在新預算內）→ 必須拿到正確的新 id。
3. placement_hint 遇 list-panes 暫時回空（逾時）→ 重試後用正確 k，不得當 k=0。
4. 重複 pane_id 偵測：兩員同 pane → 回傳重複清單；無重複 → 空。
"""
import subprocess

import zellij_adapter as zj
import backend
import layout


class _CP(subprocess.CompletedProcess):
    def __init__(self, rc=0, out=""):
        super().__init__(args=[], returncode=rc, stdout=out, stderr="")


def check(c, m):
    print(f"  [{'PASS' if c else 'FAIL'}] {m}")
    return bool(c)


def _quiet_backend():
    # 測試裡不真睡：backend 模組的 time.sleep 換成 no-op（子行程隔離跑，不影響其他測試）
    backend.time.sleep = lambda *_a, **_k: None
    layout.time.sleep = lambda *_a, **_k: None
    zj.new_pane = lambda *a, **k: _CP(0, "")             # 模擬 new-pane 逾時：stdout 空
    zj.rename_pane = lambda pid, name, session=None: _CP(0, "")
    layout.focus_grid_target = lambda session, k: "right"


def case_never_arrives():
    """pane 在整個預算內都沒出現，最大 id=4 是 tester 的 → 不得回 4。"""
    _quiet_backend()
    backend.NEW_PANE_POLLS = 6
    existing = {"0", "2", "3", "4"}
    zj.pane_ids_snapshot = lambda session=None: set(existing)
    zj.list_panes = lambda session=None: [{"id": int(i), "name": "x"} for i in existing]
    zj.max_terminal_id = lambda session=None: "4"
    zj.row_terminal_ids = lambda session=None: [f"terminal_{i}" for i in sorted(existing)]
    be = backend.ZellijBackend("s")
    h = be.spawn_agent(backend.SpawnSpec(agent_id="integrator", argv=["bash"], cwd=".", session_id="sid"))
    return check(h.runtime_id is None, f"晚到 pane 未現身：runtime_id 應為 None（得 {h.runtime_id!r}）")


def case_late_arrival():
    """pane 5 在第 20 次輪詢後才出現（舊碼只輪 5 次）→ 要拿到 '5'。"""
    _quiet_backend()
    backend.NEW_PANE_POLLS = 40
    existing = {"0", "2", "3", "4"}
    calls = {"n": 0}

    def snap(session=None):
        calls["n"] += 1
        return set(existing) | ({"5"} if calls["n"] > 20 else set())

    zj.pane_ids_snapshot = snap
    zj.list_panes = lambda session=None: [{"id": int(i), "name": "x"} for i in existing]
    zj.max_terminal_id = lambda session=None: "4"
    zj.row_terminal_ids = lambda session=None: [f"terminal_{i}" for i in sorted(existing)]
    be = backend.ZellijBackend("s")
    h = be.spawn_agent(backend.SpawnSpec(agent_id="integrator", argv=["bash"], cwd=".", session_id="sid"))
    return check(h.runtime_id == "5", f"晚到 pane 在預算內出現：runtime_id 應為 '5'（得 {h.runtime_id!r}）")


def case_placement_hint_retry():
    """list-panes 前兩次回空（逾時）→ placement_hint 要重試到讀到 5 個 pane 才算 k。"""
    _quiet_backend()
    seq = {"n": 0}

    def rti(session=None):
        seq["n"] += 1
        return [] if seq["n"] <= 2 else [f"terminal_{i}" for i in (0, 2, 3, 4, 5)]

    zj.row_terminal_ids = rti
    got = {}
    layout.focus_grid_target = lambda session, k: got.setdefault("k", k) or "down"
    backend.ZellijBackend("s").placement_hint()
    return check(got.get("k") == 5, f"placement_hint 應以 k=5 導航（得 k={got.get('k')!r}）")


def case_placement_hint_gives_up():
    """list-panes 重試耗盡仍空 → 必須 raise（拒絕 k=0 盲切），不得默默回 direction。"""
    _quiet_backend()
    zj.row_terminal_ids = lambda session=None: []
    called = {"n": 0}
    layout.focus_grid_target = lambda session, k: called.__setitem__("n", called["n"] + 1) or "right"
    try:
        backend.ZellijBackend("s").placement_hint()
        raised = False
    except RuntimeError:
        raised = True
    return check(raised and called["n"] == 0, f"重試耗盡應 raise 且不呼叫 focus_grid_target（raised={raised}, 呼叫={called['n']}）")


def case_ambiguous_fresh():
    """同時冒出兩個新 pane → 不得用最大 id 猜；name 匹配不到就回 None。"""
    _quiet_backend()
    backend.NEW_PANE_POLLS = 6
    existing = {"0", "2", "3"}
    zj.pane_ids_snapshot = lambda session=None: set(existing) | {"7", "8"}
    zj.max_terminal_id = lambda session=None: "8"
    zj.list_panes = lambda session=None: [{"id": int(i), "name": "bash.EXE"} for i in existing | {"7", "8"}]
    zj.row_terminal_ids = lambda session=None: [f"terminal_{i}" for i in sorted(existing)]
    be = backend.ZellijBackend("s")
    h = be.spawn_agent(backend.SpawnSpec(agent_id="coder", argv=["bash"], cwd=".", session_id="sid"))
    ok = check(h.runtime_id is None, f"兩個新 pane 無法分辨 → None（得 {h.runtime_id!r}）")
    # 正控制：其中一個 pane 已帶本員名字 → 靠 name 匹配認得出來
    zj.list_panes = lambda session=None: [{"id": 7, "name": "bash.EXE"}, {"id": 8, "name": "coder"}]
    h2 = be.spawn_agent(backend.SpawnSpec(agent_id="coder", argv=["bash"], cwd=".", session_id="sid"))
    return ok & check(h2.runtime_id == "8", f"兩個新 pane 但 name 命中 → '8'（得 {h2.runtime_id!r}）")


def case_duplicate_detection():
    fn = getattr(backend, "duplicate_pane_ids", None)
    ok = check(callable(fn), "backend.duplicate_pane_ids 存在")
    if not ok:
        return False
    tm = {"tester": {"pane_id": "4"}, "integrator": {"pane_id": "terminal_4"},
          "coder": {"pane_id": "terminal_3"}, "ghost": {"pane_id": None}}
    dup = fn(tm)
    ok &= check(dup == {"4": ["tester", "integrator"]}, f"同 pane（含 terminal_ 前綴差異）→ 列出兩員（得 {dup!r}）")
    ok &= check(fn({"a": {"pane_id": "2"}, "b": {"pane_id": "3"}}) == {}, "無重複 → 空 dict")
    return ok


if __name__ == "__main__":
    results = []
    for fn in (case_never_arrives, case_late_arrival, case_placement_hint_retry,
               case_placement_hint_gives_up, case_ambiguous_fresh, case_duplicate_detection):
        print(f"--- {fn.__name__}")
        try:
            results.append(fn())
        except Exception as e:   # 舊碼缺常數/函式 → 視為 FAIL（Red）
            print(f"  [FAIL] {fn.__name__} 例外：{type(e).__name__}: {e}")
            results.append(False)
    n_ok = sum(results)
    print(f"\n{n_ok}/{len(results)} PASS")
    raise SystemExit(0 if all(results) else 1)
