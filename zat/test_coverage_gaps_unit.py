"""2026-07-17 測試覆蓋缺口補強（pr-test-analyzer 8 條缺口收斂）：
close/close_all/shutdown、_migrate_bus copytree fallback、send 各分支、
broadcast/wait_ready、inbox_drain、lock.py 真逾時、CLI parse、set_model busy 分支、
WindowBackend dead 樁測。純測試新增，不動生產碼。
"""
from __future__ import annotations

import io
import os
import sys
import time
import shutil
import tempfile
import threading
import contextlib

import bus
import manifest
import registry
import teamops
import backend as _backend
from lock import file_lock, LockTimeout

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


class FakeBackend:
    def __init__(self, state="idle", observable=True, push=True, live=None):
        self._state, self._obs, self._push = state, observable, push
        self._live = live or []
        self.closed, self.injected, self.balanced = [], [], 0
    def capabilities(self):
        return _backend.BackendCaps(delivery_mode="push" if self._push else "pull",
                                    can_observe_state=self._obs, can_capture_output=True,
                                    can_force_interrupt=True, can_tile=True)
    def get_state(self, h):
        return self._state
    def inject(self, h, text, timeout=None):
        self.injected.append(text)
        return True
    def close(self, h):
        self.closed.append(h.agent_id or h.runtime_id)
    def list_live(self):
        return self._live
    def balance(self):
        self.balanced += 1
    def name(self):
        return "zellij"


def _h(name, rid="5"):
    return _backend.AgentHandle(backend="zellij", agent_id=name, runtime_id=rid, session_id="")


@contextlib.contextmanager
def _patched(**over):
    """暫時替換 teamops 模組屬性。"""
    saved = {k: getattr(teamops, k) for k in over}
    try:
        for k, v in over.items():
            setattr(teamops, k, v)
        yield
    finally:
        for k, v in saved.items():
            setattr(teamops, k, v)


# ── 1. close / close_all / shutdown ────────────────────────────────────────

def test_close_paths():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "cl1"
        check("close(MAIN) 拒絕且回 1", teamops.close(s, "MAIN") == 1)

        rf = os.path.join(tmp, "role_alpha.txt")
        open(rf, "w").close()
        manifest.ensure_team(s, cwd="/w", bus_dir="/b")
        manifest.record_teammate(s, "alpha", session_id="SID-a")
        registry.set_teammate(s, "alpha", pane_id="5", rolefile=rf)
        fb = FakeBackend()
        with _patched(_be=lambda sess: fb, _resolve_handle=lambda sess, n: _h(n)):
            rc = teamops.close(s, "alpha")
        check("close 成功：backend.close 被呼叫", rc == 0 and fb.closed == ["alpha"])
        check("close 清 registry+manifest+rolefile",
              "alpha" not in registry.load(s)["teammates"]
              and "alpha" not in manifest.load(s)["teammates"]
              and not os.path.exists(rf))


def test_close_all_covers_orphans():
    from pathlib import Path
    from unittest.mock import patch
    import recall
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "cl2"
        manifest.ensure_team(s, cwd=tmp, bus_dir=bus._dir(s))
        for nm in ("a", "b"):
            manifest.record_teammate(s, nm, session_id=f"SID-{nm}")
            registry.set_teammate(s, nm, pane_id=nm)
        bus.append(s, to="a", frm="MAIN", body="x")
        orphan = _h("ghost", rid="9")
        fb = FakeBackend(live=[orphan, _h("MAIN", rid="1")])
        with patch.object(recall, "HOME", Path(tmp) / "memory"), _patched(
                _be=lambda sess: fb, _resolve_handle=lambda sess, n: _h(n)):
            rc = teamops.close_all(s)
            with recall.database(Path(tmp)) as db:
                check("收隊保留未讀交接", db.execute(
                    "SELECT body FROM entries WHERE kind='handoff'").fetchone()[0] == "x")
        check("close_all 回 0 且記錄+孤兒都關（MAIN 除外）",
              rc == 0 and set(fb.closed) == {"a", "b", "ghost"})
        check("close_all 清 registry/bus、manifest 標 closed",
              registry.load(s)["teammates"] == {}
              and not os.path.isdir(bus._dir(s))
              and manifest.load(s)["status"] == "closed")


def test_shutdown_calls_kill_session():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "cl3"
        killed = []
        fb = FakeBackend()
        class _FakeZJ:
            @staticmethod
            def kill_session(sess):
                killed.append(sess)
        with _patched(_be=lambda sess: fb, _resolve_handle=lambda sess, n: None, zj=_FakeZJ):
            rc = teamops.shutdown(s)
        check("shutdown：close_all 後 kill_session", rc == 0 and killed == [s])


# ── 2. _migrate_bus copytree fallback ──────────────────────────────────────

def test_migrate_copytree_fallback_and_double_fail():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        old, new = "mb-old", "mb-new"
        bus.append(old, to="a", frm="MAIN", body="msg")
        orig_rename = os.rename
        def deny_rename(a, b):
            raise OSError("simulated lock (Defender)")
        try:
            os.rename = deny_rename
            r = teamops._migrate_bus(old, new)
        finally:
            os.rename = orig_rename
        check("rename 失敗走 copytree fallback（訊息+目標存在+原夾保留）",
              "copytree fallback" in r and os.path.isdir(bus._dir(new))
              and os.path.isdir(bus._dir(old))
              and [m["body"] for m in bus._all_msgs(new, "a")] == ["msg"])
        # 雙重失敗：copytree 也炸 → WARNING 字串、不拋例外
        shutil.rmtree(bus._dir(new))
        orig_ct = shutil.copytree
        def deny_ct(a, b, **kw):
            raise OSError("simulated copy fail")
        try:
            os.rename = deny_rename
            shutil.copytree = deny_ct
            r2 = teamops._migrate_bus(old, new)
        finally:
            os.rename = orig_rename
            shutil.copytree = orig_ct
        check("rename+copytree 雙失敗 → WARNING 不拋例外", "WARNING" in r2)


# ── 3. send 各分支 ──────────────────────────────────────────────────────────

def test_send_branches():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "sd1"
        # dead：回 0、留收件箱、印警告
        fb = FakeBackend(state="dead")
        buf = io.StringIO()
        with _patched(_be=lambda sess: fb, _resolve_handle=lambda sess, n: _h(n)):
            with contextlib.redirect_stdout(buf):
                rc = teamops.send(s, "alpha", "beta", "hello")
        check("send→dead：rc0+警告+訊息在收件箱",
              rc == 0 and "已消失" in buf.getvalue()
              and [m["body"] for m in bus._all_msgs(s, "beta")] == ["hello"])
        # busy：留收件箱
        fb2 = FakeBackend(state="busy")
        buf2 = io.StringIO()
        with _patched(_be=lambda sess: fb2, _resolve_handle=lambda sess, n: _h(n)):
            with contextlib.redirect_stdout(buf2):
                rc = teamops.send(s, "alpha", "beta", "again")
        check("send→busy：rc0+忙碌提示", rc == 0 and "忙碌中" in buf2.getvalue())
        # append 撞鎖 → rc=1 乾淨錯誤
        orig_append = teamops.bus.append
        def boom(session, to, frm, body):
            raise LockTimeout("t")
        try:
            teamops.bus.append = boom
            buf3 = io.StringIO()
            with contextlib.redirect_stdout(buf3):
                rc = teamops.send(s, "alpha", "beta", "x")
        finally:
            teamops.bus.append = orig_append
        check("send→append 鎖逾時：rc1 乾淨錯誤", rc == 1 and "鎖逾時" in buf3.getvalue())


# ── 4. broadcast / wait_ready ───────────────────────────────────────────────

def test_broadcast():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "bc1"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = teamops.broadcast(s, "hi")
        check("broadcast 空隊員：rc0+提示", rc == 0 and "無隊員" in buf.getvalue())
        registry.set_teammate(s, "a", pane_id="1")
        registry.set_teammate(s, "b", pane_id="2")
        calls = []
        orig_sleep = teamops.time.sleep
        with _patched(tell=lambda sess, n, m: calls.append(n) or 0):
            teamops.time.sleep = lambda x: None
            try:
                rc = teamops.broadcast(s, "hi")
            finally:
                teamops.time.sleep = orig_sleep
        check("broadcast 對每個隊員 tell 一次", rc == 0 and calls == ["a", "b"])


def test_wait_ready():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "wr1"
        # window 後路：不可觀測 → 直接回 0 不空轉
        fbw = FakeBackend(observable=False)
        t0 = time.monotonic()
        with _patched(_be=lambda sess: fbw):
            rc = teamops.wait_ready(s, ["a", "b"])
        check("wait_ready 不可觀測 backend 直接回 0（不空轉）",
              rc == 0 and time.monotonic() - t0 < 2)
        # 永遠 busy → 逾時仍 balance 一次
        fbb = FakeBackend(state="busy")
        orig_tries, orig_int = teamops.READY_POLL_TRIES, teamops.READY_POLL_INTERVAL
        try:
            teamops.READY_POLL_TRIES, teamops.READY_POLL_INTERVAL = 2, 0
            with _patched(_be=lambda sess: fbb, _resolve_handle=lambda sess, n: _h(n)):
                rc = teamops.wait_ready(s, ["a"])
        finally:
            teamops.READY_POLL_TRIES, teamops.READY_POLL_INTERVAL = orig_tries, orig_int
        check("wait_ready 逾時仍 balance 收尾", rc == 0 and fbb.balanced == 1)


# ── 5. inbox_drain 三分支 ───────────────────────────────────────────────────

def test_inbox_drain_branches():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "id1"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = teamops.inbox_drain(s, "a")
        check("inbox_drain 無訊息：rc0 零輸出", rc == 0 and buf.getvalue() == "")
        bus.append(s, to="a", frm="MAIN", body="m1")
        bus.append(s, to="a", frm="beta", body="m2")
        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            rc = teamops.inbox_drain(s, "a")
        out = buf2.getvalue()
        check("inbox_drain 有訊息：逐則 [隊友訊息] 格式",
              rc == 0 and out.count("[隊友訊息]") == 2)
        orig = teamops.bus.read_new
        def boom(session, agent, **kw):
            raise LockTimeout("t")
        try:
            teamops.bus.read_new = boom
            buf3 = io.StringIO()
            with contextlib.redirect_stdout(buf3):
                rc = teamops.inbox_drain(s, "a")
        finally:
            teamops.bus.read_new = orig
        check("inbox_drain 鎖逾時：rc0 靜默（hook fail-open）",
              rc == 0 and buf3.getvalue() == "")


# ── 6. lock.py 真逾時與釋放 ─────────────────────────────────────────────────

def test_file_lock_real_timeout_and_release():
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "t.lock")
        holding = threading.Event()
        release = threading.Event()
        def holder():
            with file_lock(p, timeout=5.0):
                holding.set()
                release.wait(10)
        th = threading.Thread(target=holder)
        th.start()
        holding.wait(5)
        t0 = time.monotonic()
        try:
            with file_lock(p, timeout=1.0):
                check("持鎖中第二取鎖應逾時", False)
        except LockTimeout:
            dt = time.monotonic() - t0
            check(f"真 LockTimeout 於 ~1s 觸發（{dt:.1f}s）", 0.8 <= dt <= 3.0)
        release.set()
        th.join(10)
        try:
            with file_lock(p, timeout=2.0):
                check("釋放後可再取鎖", True)
        except LockTimeout:
            check("釋放後可再取鎖", False)


# ── 7. CLI parse 層 ─────────────────────────────────────────────────────────

def test_cli_parse():
    import zat
    pa = zat.build_parser().parse_args
    a1 = pa(["--session", "s", "send", "--from", "a", "--to", "b", "--msg", "hi"])
    a2 = pa(["--session", "s", "send", "--from", "a", "--to", "b", "hi"])
    b1 = a1.msg_opt or " ".join(a1.msg_pos)
    b2 = a2.msg_opt or " ".join(a2.msg_pos)
    check("send 雙寫法（--msg / 位置參數）等價", b1 == b2 == "hi")
    a3 = pa(["--session", "s", "title", "多", "字", "組"])
    check("title 多字組收齊", " ".join(a3.text) == "多 字 組")
    orig = teamops.resolve_pick
    try:
        teamops.resolve_pick = lambda n: None
        try:
            zat.main(["--session", "s", "resume", "--pick", "99"])
            check("resume --pick 越界 → 乾淨 exit", False)
        except SystemExit as e:
            check("resume --pick 越界 → 乾淨 exit 帶訊息", "99" in str(e.code))
    finally:
        teamops.resolve_pick = orig


# ── 8. set_model busy 分支 + WindowBackend dead 樁測 ────────────────────────

def test_set_model_busy_branch():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "smb"
        manifest.ensure_team(s, cwd="/w", bus_dir="/b")
        manifest.record_teammate(s, "coder", session_id="SID", model="sonnet")
        fb = FakeBackend(state="busy")
        buf = io.StringIO()
        with _patched(_be=lambda sess: fb, _resolve_handle=lambda sess, n: _h(n)):
            with contextlib.redirect_stdout(buf):
                rc = teamops.set_model(s, "coder", "opus")
        check("set_model 忙碌：仍記錄 manifest、提示未即時切換、rc0",
              rc == 0 and manifest.load(s)["teammates"]["coder"]["model"] == "opus"
              and "未執行" in buf.getvalue() and not fb.injected)


def test_tell_inject_failure_fallback():
    """2026-07-17：tell idle 注入失敗須後援入收件箱（原本忽略回傳值＝訊息真遺失）。"""
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "tif"
        class FailInject(FakeBackend):
            def inject(self, h, text, timeout=None):
                return False
        fb = FailInject(state="idle")
        buf = io.StringIO()
        with _patched(_be=lambda sess: fb, _resolve_handle=lambda sess, n: _h(n)):
            with contextlib.redirect_stdout(buf):
                rc = teamops.tell(s, "alpha", "重要任務")
        check("tell 注入失敗：rc0+警告+訊息落收件箱",
              rc == 0 and "注入失敗" in buf.getvalue()
              and [m["body"] for m in bus._all_msgs(s, "alpha")] == ["重要任務"])


def test_inject_slash_msys_hardening():
    """2026-07-17 實錄：Git Bash 把 /compact 參數轉成 C:/Program Files/Git/compact。
    ①裸字自動補斜線 ②已知轉換形狀還原 ③非白名單仍拒絕。"""
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "isx"
        fb = FakeBackend(state="idle")
        with _patched(_be=lambda sess: fb, _resolve_handle=lambda sess, n: _h(n)):
            rc = teamops.inject_slash(s, "a", "compact")
            check("裸字 compact 自動補斜線注入", rc == 0 and fb.injected[-1] == "/compact")
            rc = teamops.inject_slash(s, "a", "C:/Program Files/Git/compact")
            check("MSYS 轉換形狀還原後注入", rc == 0 and fb.injected[-1] == "/compact")
            rc = teamops.inject_slash(s, "a", "C:/Program Files/Git/model claude-fable-5")
            check("MSYS 轉換 model 帶參數還原", rc == 0
                  and fb.injected[-1] == "/model claude-fable-5")
            n0 = len(fb.injected)
            check("非白名單裸字仍拒絕", teamops.inject_slash(s, "a", "rm -rf x") == 1
                  and len(fb.injected) == n0)
            check("非白名單路徑形狀仍拒絕", teamops.inject_slash(s, "a", "C:/x/dangerous") == 1
                  and len(fb.injected) == n0)


def test_window_backend_dead_stub():
    wb = _backend.WindowBackend("s")
    h = _backend.AgentHandle(backend="window", agent_id="x", runtime_id="123",
                             session_id="dead-sid-uuid")
    orig = wb._sid_alive
    try:
        wb._sid_alive = lambda sid: False
        check("WindowBackend sid 無存活程序 → dead", wb.get_state(h) == "dead")
        wb._sid_alive = lambda sid: True
        check("WindowBackend sid 存活 → unknown（不可觀測 TUI）",
              wb.get_state(h) == "unknown")
    finally:
        wb._sid_alive = orig


if __name__ == "__main__":
    for f in [test_close_paths, test_close_all_covers_orphans, test_shutdown_calls_kill_session,
              test_migrate_copytree_fallback_and_double_fail, test_send_branches,
              test_broadcast, test_wait_ready, test_inbox_drain_branches,
              test_file_lock_real_timeout_and_release, test_cli_parse,
              test_set_model_busy_branch, test_tell_inject_failure_fallback,
              test_inject_slash_msys_hardening, test_window_backend_dead_stub]:
        f()
    failed = [d for d, ok in _results if not ok]
    print()
    if failed:
        print(f"FAIL {len(failed)}/{len(_results)}：" + "；".join(failed))
        raise SystemExit(1)
    print(f"全部通過 ✅ ({len(_results)}/{len(_results)})")
