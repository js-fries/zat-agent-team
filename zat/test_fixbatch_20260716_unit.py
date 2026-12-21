"""2026-07-16 批次修復單元測試（code review 17 條收斂後的修復面）：
① registry/manifest 跨程序鎖（lost update 防護）
② _write_seen 原子寫
③ ZellijBackend dead 偵測
④ tell 存原文（convo/收件箱保留換行）＋ dead 警告
⑤ _merge_unread_inboxes（遷移補未讀＋冪等）
⑥ add 保留名/LockTimeout/model 放寬；set_model 持久化
⑦ session 名 sanitize（四模組一致）
"""
from __future__ import annotations

import os
import json
import tempfile
import threading

import bus
import manifest
import registry
import teamops
import backend as _backend
from lock import LockTimeout

_results = []


def check(desc, cond):
    _results.append((desc, cond))
    print(f"  [{'PASS' if cond else 'FAIL'}] {desc}")


def _patch_bases(tmp):
    bus._BASE = tmp
    registry._BASE = tmp
    manifest._BASE = tmp
    manifest._MLOCK = os.path.join(tmp, ".zat_manifest.lock")
    teamops._ROLE_BASE = tmp   # rolefile 也進沙箱（2026-09-06 防漏到真實 ~/.claude）


# ── ① lost update 防護 ──────────────────────────────────────────────────────

def test_registry_concurrent_set():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "lk1"
        names = [f"t{i}" for i in range(40)]
        def worker(sub):
            for n in sub:
                registry.set_teammate(s, n, status="ready")
        th = [threading.Thread(target=worker, args=(names[i::4],)) for i in range(4)]
        [t.start() for t in th]
        [t.join() for t in th]
        got = set(registry.load(s)["teammates"])
        check("registry 4 執行緒×40 名並發寫零遺失", got == set(names))


def test_manifest_concurrent_record():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "lk2"
        manifest.ensure_team(s, cwd="/w", bus_dir="/b")
        names = [f"m{i}" for i in range(40)]
        def worker(sub):
            for n in sub:
                manifest.record_teammate(s, n, session_id=f"SID-{n}")
        th = [threading.Thread(target=worker, args=(names[i::4],)) for i in range(4)]
        [t.start() for t in th]
        [t.join() for t in th]
        got = set(manifest.load(s)["teammates"])
        check("manifest 4 執行緒×40 名並發寫零遺失", got == set(names))


def test_manifest_rekey_no_deadlock():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        manifest.ensure_team("rk-old", cwd="/w", bus_dir="/b")
        manifest.record_teammate("rk-old", "a", session_id="S1")
        d = manifest.rekey("rk-old", "rk-new")   # 內部呼叫 _mark_closed_unlocked，不得重入死鎖
        check("rekey 持鎖下完成且舊鍵 closed", d["session"] == "rk-new"
              and manifest.load("rk-old")["status"] == "closed")


# ── ② 水印原子寫 ────────────────────────────────────────────────────────────

def test_write_seen_atomic():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "ws1"
        bus.append(s, to="a", frm="b", body="x")
        bus.read_new(s, "a")
        check("水印寫入後可正確讀回", bus._read_seen(s, "a") == 1)
        residue = [f for f in os.listdir(bus._dir(s)) if f.endswith(".tmp")]
        check("無 .tmp 殘留（temp→replace 完成）", residue == [])


# ── ③ dead 偵測 ─────────────────────────────────────────────────────────────

class _FakeZJ:
    """替身 zellij adapter：控制 dump_screen / pane_ids_snapshot 回傳。"""
    def __init__(self, screen, ids):
        self.screen, self.ids = screen, ids
    def dump_screen(self, pid, session=None):
        return self.screen
    def strip_ansi(self, s):
        return s
    def pane_ids_snapshot(self, session=None):
        return set(self.ids)


def test_get_state_dead():
    be = _backend.ZellijBackend("s")
    h = _backend.AgentHandle(backend="zellij", agent_id="x", runtime_id="7", session_id="")
    orig = _backend.zj
    try:
        _backend.zj = _FakeZJ("", [])            # dump 空 + pane 不在快照 → dead
        check("pane 消失 → dead", be.get_state(h) == "dead")
        _backend.zj = _FakeZJ("", ["7"])         # dump 空但 pane 還在 → busy（畫面暫空）
        check("pane 在但畫面空 → busy", be.get_state(h) == "busy")
        _backend.zj = _FakeZJ("...\n❯ ", ["7"])  # 正常 prompt → idle
        check("prompt 可見 → idle", be.get_state(h) == "idle")
    finally:
        _backend.zj = orig


# ── ④ tell 存原文 + dead 警告 ───────────────────────────────────────────────

class _FakeBackend:
    def __init__(self, state):
        self._state = state
        self.injected = []
    def capabilities(self):
        return _backend.BackendCaps(delivery_mode="push", can_observe_state=True,
                                    can_capture_output=True, can_force_interrupt=True,
                                    can_tile=True)
    def get_state(self, h):
        return self._state
    def inject(self, h, text, timeout=None):
        self.injected.append(text)
        return True


def _fake_handle(name):
    return _backend.AgentHandle(backend="zellij", agent_id=name, runtime_id="9", session_id="")


def test_tell_preserves_raw_and_dead_warns():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "tl1"
        orig_rh, orig_be = teamops._resolve_handle, teamops._be
        try:
            # idle：注入壓平版，convo 存原文
            fb = _FakeBackend("idle")
            teamops._resolve_handle = lambda sess, n: _fake_handle(n)
            teamops._be = lambda sess: fb
            teamops.tell(s, "alpha", "行1\n行2")
            convo = bus.read_convo(s)
            check("tell convo 正本保留換行", convo[-1]["body"] == "行1\n行2")
            check("tell 注入文字已壓平", fb.injected and "\n" not in fb.injected[-1])
            # dead：入收件箱存原文、不注入
            fb2 = _FakeBackend("dead")
            teamops._be = lambda sess: fb2
            rc = teamops.tell(s, "alpha", "第一行\n第二行")
            inbox = bus._all_msgs(s, "alpha")
            check("tell 對 dead 隊員不注入、訊息存收件箱（原文）",
                  rc == 0 and not fb2.injected and inbox[-1]["body"] == "第一行\n第二行")
        finally:
            teamops._resolve_handle, teamops._be = orig_rh, orig_be


# ── ⑤ 未讀收件箱遷移 ────────────────────────────────────────────────────────

def test_merge_unread_inboxes_and_idempotent():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        old, new = "mg-old", "mg-new"
        bus.append(old, to="alpha", frm="MAIN", body="已讀訊息")
        bus.read_new(old, "alpha")                       # 推進水印=1
        bus.append(old, to="alpha", frm="MAIN", body="未讀A")
        bus.append(old, to="alpha", frm="beta", body="未讀B")
        os.makedirs(bus._dir(new), exist_ok=True)        # 模擬新夾已存在
        note = teamops._merge_unread_inboxes(old, new)
        got = [m["body"] for m in bus._all_msgs(new, "alpha")]
        check("只搬水印之後的未讀（2 則）", got == ["未讀A", "未讀B"] and "2" in note)
        note2 = teamops._merge_unread_inboxes(old, new)  # 重跑＝冪等
        got2 = [m["body"] for m in bus._all_msgs(new, "alpha")]
        check("重跑不重複搬（冪等）", got2 == ["未讀A", "未讀B"] and note2 == "")


# ── ⑥ add 防呆 + set_model ──────────────────────────────────────────────────

def test_add_guards():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        check("add 拒絕保留名 MAIN", teamops.add("g1", "MAIN") == 2)
        check("add 拒絕保留名 convo", teamops.add("g1", "convo") == 2)
        check("add 拒絕未知 model 別名", teamops.add("g1", "x", model="gpt-5") == 2)
        # LockTimeout → 乾淨錯誤碼非 traceback
        orig = teamops.file_lock
        def boom(path, timeout=None, poll=None):
            raise LockTimeout("test")
        try:
            teamops.file_lock = boom
            check("add 取鎖逾時回 rc=1 不裸崩", teamops.add("g1", "ok1") == 1)
        finally:
            teamops.file_lock = orig


def test_set_model_persists():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "sm1"
        manifest.ensure_team(s, cwd="/w", bus_dir="/b")
        manifest.record_teammate(s, "coder", session_id="SID", model="sonnet")
        orig_rh, orig_be = teamops._resolve_handle, teamops._be
        try:
            fb = _FakeBackend("idle")
            teamops._resolve_handle = lambda sess, n: _fake_handle(n)
            teamops._be = lambda sess: fb
            rc = teamops.set_model(s, "coder", "claude-fable-5")
            m = manifest.load(s)["teammates"]["coder"]["model"]
            check("set_model 寫入 manifest（resume 用）", rc == 0 and m == "claude-fable-5")
            check("idle 時注入 /model", any("/model claude-fable-5" in t for t in fb.injected))
            check("set_model 拒絕未知 model", teamops.set_model(s, "coder", "gpt-5") == 2)
        finally:
            teamops._resolve_handle, teamops._be = orig_rh, orig_be


# ── ⑧ zat.py 頂層 LockTimeout 攔截（對抗審查 HIGH：resume 撞鎖不得裸崩）───────

def test_cli_toplevel_locktimeout():
    import zat
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        orig = manifest.set_title
        def boom(session, title):
            raise LockTimeout("test-lock")
        try:
            manifest.set_title = boom
            try:
                zat.main(["--session", "lt-x", "title", "hello"])
                check("CLI 撞 LockTimeout 收斂為 SystemExit", False)
            except SystemExit as e:
                msg = str(e.code)
                check("CLI 撞 LockTimeout 收斂為乾淨錯誤（非裸 traceback）",
                      "取狀態檔鎖逾時" in msg)
            except LockTimeout:
                check("CLI 撞 LockTimeout 收斂為乾淨錯誤（非裸 traceback）", False)
        finally:
            manifest.set_title = orig


# ── ⑨ 未讀搬遷部分失敗＝斷點續搬（對抗審查 MEDIUM：不重複投遞）────────────────

def test_merge_partial_failure_resumes():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        old, new = "pf-old", "pf-new"
        for i in range(3):
            bus.append(old, to="a", frm="MAIN", body=f"m{i}")
        os.makedirs(bus._dir(new), exist_ok=True)
        # 第 2 則 append 失敗一次（模擬鎖逾時），之後恢復
        orig_append = bus.append
        state = {"fails": 1}
        def flaky(session, to, frm, body):
            if session == new and body == "m1" and state["fails"]:
                state["fails"] -= 1
                raise RuntimeError("simulated lock timeout")
            return orig_append(session, to=to, frm=frm, body=body)
        try:
            import teamops as _t
            _t.bus.append = flaky
            _t._merge_unread_inboxes(old, new)   # m0 成功、m1 炸 → 該 agent 中止
            _t._merge_unread_inboxes(old, new)   # 重跑：應從 m1 續搬，不重複 m0
        finally:
            _t.bus.append = orig_append
        got = [m["body"] for m in bus._all_msgs(new, "a")]
        check("部分失敗重跑＝斷點續搬零重複", got == ["m0", "m1", "m2"])


# ── ⑦ sanitize 一致性 ───────────────────────────────────────────────────────

def test_session_sanitize():
    bad = 'team:x*?"<>|'
    for fn, label in [(bus._dir, "bus"), (registry._path, "registry"),
                      (manifest.path, "manifest"), (teamops._lock_path, "teamops lock")]:
        base = os.path.basename(fn(bad))
        ok = not any(c in base for c in ':*?"<>|')
        check(f"{label} 路徑無 Windows 非法字元", ok)


if __name__ == "__main__":
    for f in [test_registry_concurrent_set, test_manifest_concurrent_record,
              test_manifest_rekey_no_deadlock, test_write_seen_atomic,
              test_get_state_dead, test_tell_preserves_raw_and_dead_warns,
              test_merge_unread_inboxes_and_idempotent, test_add_guards,
              test_set_model_persists, test_cli_toplevel_locktimeout,
              test_merge_partial_failure_resumes, test_session_sanitize]:
        f()
    failed = [d for d, ok in _results if not ok]
    print()
    if failed:
        print(f"FAIL {len(failed)}/{len(_results)}：" + "；".join(failed))
        raise SystemExit(1)
    print(f"全部通過 ✅ ({len(_results)}/{len(_results)})")
