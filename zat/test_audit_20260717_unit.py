"""2026-07-17 雙顧問（Codex + AGY）漏洞審查修補的單元回歸。
純測試新增，覆蓋：
  A1 inject_slash 控制字元（\\r/\\t）白名單繞過 → fail-closed 拒絕
  A2 bus 收件者名路徑穿越 → _safe_agent 消毒 + send 明確 reject
  A3 model 硬驗 _valid_model + spawn script shlex.quote（間接：注入值不改變數）
  A4 resume 對 manifest 惡意隊員名重驗 → degraded 跳過（不 spawn）
  B1 JSONL 半行損毀 → _nl_prefix 先補換行，新記錄不被毒化
  B2 registry.clear 加鎖（可與 set/del 同鎖序列化，仍正常刪檔）
  B3 tell 對話正本改為投遞成功後才記（LockTimeout 失敗不落 convo，重試不重複）
  B4 lock.py 上鎖前 seek(0)（acquire/release/reacquire 正常，offset 一致）
不碰生產碼、不接 zellij。
"""
from __future__ import annotations

import os
import json
import tempfile
import contextlib

import bus
import manifest
import registry
import teamops
import backend as _backend
from lock import file_lock, LockTimeout

_results = []


def check(desc, cond):
    _results.append((desc, bool(cond)))
    print(f"  [{'PASS' if cond else 'FAIL'}] {desc}")


def _patch_bases(tmp):
    bus._BASE = tmp
    registry._BASE = tmp
    manifest._BASE = tmp
    manifest._MLOCK = os.path.join(tmp, ".zat_manifest.lock")
    teamops._ROLE_BASE = tmp   # rolefile 也進沙箱（2026-09-06 防漏到真實 ~/.claude）


class FakeBackend:
    def __init__(self, state="idle", push=True, obs=True):
        self._state, self._push, self._obs = state, push, obs
        self.injected = []
    def capabilities(self):
        return _backend.BackendCaps(delivery_mode="push" if self._push else "pull",
                                    can_observe_state=self._obs, can_capture_output=True,
                                    can_force_interrupt=True, can_tile=True)
    def get_state(self, h):
        return self._state
    def inject(self, h, text, timeout=None):
        self.injected.append(text)
        return True
    def name(self):
        return "zellij"
    def spawn_agent(self, spec):
        # 記錄本次 spawn 的 argv，供斷言「惡意名沒被 spawn」
        FakeBackend.last_spawns.append(spec)
        return _backend.AgentHandle(backend="zellij", agent_id=spec.agent_id,
                                    runtime_id="9", session_id=spec.session_id)
    def wait_settled(self):
        return True
    def balance(self):
        pass
    def capabilities_can_observe(self):
        return self._obs


FakeBackend.last_spawns = []


def _h(name, rid="5"):
    return _backend.AgentHandle(backend="zellij", agent_id=name, runtime_id=rid, session_id="")


@contextlib.contextmanager
def _patched(**over):
    saved = {k: getattr(teamops, k) for k in over}
    try:
        for k, v in over.items():
            setattr(teamops, k, v)
        yield
    finally:
        for k, v in saved.items():
            setattr(teamops, k, v)


# ── A1: inject_slash 控制字元 fail-closed ────────────────────────────────────

def test_A1_inject_slash_ctrl_reject():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "a1"
        fb = FakeBackend(state="idle")
        with _patched(_be=lambda sess: fb, _resolve_handle=lambda sess, n: _h(n)):
            # \r 夾帶第二指令：舊碼 split()[0]=="/compact" 過白名單、注入含 \r 執行 /bug
            rc = teamops.inject_slash(s, "a", "compact\r/bug")
            check("A1 \\r 夾帶被拒（rc1）", rc == 1)
            check("A1 \\r 夾帶未注入任何字元", fb.injected == [])
            # \t 同屬 split() 分隔符
            rc = teamops.inject_slash(s, "a", "compact\t/clear")
            check("A1 \\t 夾帶被拒（rc1）", rc == 1)
            check("A1 \\t 夾帶未注入", fb.injected == [])
            # 正常 compact 仍可注入（不誤殺）
            rc = teamops.inject_slash(s, "a", "compact")
            check("A1 正常 compact 仍放行注入", rc == 0 and fb.injected == ["/compact"])


# ── A2: bus 收件者名路徑穿越 ─────────────────────────────────────────────────

def test_A2_bus_safe_agent():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "a2"
        # _safe_agent 中和穿越，落在 bus 目錄內
        p = bus.inbox_path(s, "..\\..\\victim")
        d = bus._dir(s)
        check("A2 惡意收件者名 inbox 仍在 bus 目錄內",
              os.path.dirname(os.path.abspath(p)) == os.path.abspath(d))
        # 安全性質＝結果不含路徑分隔符（/ \\）→ 無法跳出目錄；'.' 白名單允許（.seen 等正規檔名），
        # 但單純 '..' 無分隔符時只是普通檔名一部分，不構成穿越（dirname 已證仍在 bus 目錄內）。
        base = os.path.basename(p)
        check("A2 惡意字元被消毒（basename 無路徑分隔符）",
              "\\" not in base and "/" not in base)
        # 正常名為 no-op
        check("A2 正常名不變", os.path.basename(bus.inbox_path(s, "coder")) == "coder.jsonl")


def test_A2_send_rejects_bad_to():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "a2b"
        fb = FakeBackend()
        with _patched(_be=lambda sess: fb, _resolve_handle=lambda sess, n: _h(n)):
            rc = teamops.send(s, "MAIN", "..\\evil", "hi")
            check("A2 send 惡意 to 明確 reject（rc1）", rc == 1)
            # 收件箱未被建立在穿越路徑
            check("A2 send 惡意 to 未寫任何收件箱檔",
                  not os.path.exists(bus.inbox_path(s, "..\\evil")) or
                  os.path.getsize(bus.inbox_path(s, "..\\evil")) == 0)


# ── A3: model 硬驗 ───────────────────────────────────────────────────────────

def test_A3_valid_model():
    ok = ["sonnet", "opus", "haiku", "claude-fable-5", "claude-opus-4-8",
          "claude-haiku-4-5-20251001"]
    bad = ["claude-x; rm -rf /", "claude-$(whoami)", "claude-a`id`", "gpt-4",
           "claude-", "claude- x", "sonnet; ls", ""]
    check("A3 合法 model 全通過", all(teamops._valid_model(m) for m in ok))
    check("A3 注入型/非法 model 全拒絕", all(not teamops._valid_model(m) for m in bad))


# ── A4: resume 對 manifest 惡意名重驗 ────────────────────────────────────────

def test_A4_resume_rejects_bad_manifest_name():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "a4"
        # 直接手動寫一份含惡意隊員名的 manifest（模擬被竄改）
        manifest.ensure_team(s, cwd=tmp, bus_dir=bus._dir(s))
        manifest.record_teammate(s, "good", session_id="sid-good", model="sonnet", cwd=tmp)
        # 繞過 record_teammate 的正常路徑，直接塞惡意名進 manifest 檔
        data = manifest.load(s)
        data["teammates"]["..\\evil"] = {"session_id": "sid-evil", "model": "sonnet", "cwd": tmp}
        data["status"] = "active"
        manifest.save(s, data)

        FakeBackend.last_spawns = []
        fb = FakeBackend(state="idle")
        with _patched(_be=lambda sess: fb,
                      _resolve_handle=lambda sess, n: None,
                      _live_names=lambda sess: [],
                      _active_mcp_flag=lambda: "",
                      _git_branch=lambda c: "main",
                      _compose_recovery_role=lambda *a, **k: ("ROLE", 0),
                      _compose_briefing=lambda *a, **k: "",
                      _format_convo_replay=lambda *a, **k: ("", 0)):
            teamops.resume(s, from_session=s)
        spawned = [sp.agent_id for sp in FakeBackend.last_spawns]
        check("A4 惡意 manifest 名未被 spawn", "..\\evil" not in spawned)
        check("A4 合法名仍被 spawn", "good" in spawned)


# ── B1: JSONL 半行損毀 ───────────────────────────────────────────────────────

def test_B1_half_line_not_poisoned():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "b1"
        os.makedirs(bus._dir(s), exist_ok=True)
        path = bus.inbox_path(s, "coder")
        # 模擬崩潰留下的半行（無換行收尾）
        with open(path, "w", encoding="utf-8") as f:
            f.write('{"id": 1, "body": "half')  # 缺收尾與換行
        bus.append(s, to="coder", frm="MAIN", body="clean-after-crash")
        # 讀回：壞行跳過，新記錄完整可解析
        good = []
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    good.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
        bodies = [g.get("body") for g in good]
        check("B1 新記錄未被半行黏住污染，可完整解析", "clean-after-crash" in bodies)
        # 檔尾補了換行後，第二次 append 再讀仍乾淨
        bus.append(s, to="coder", frm="MAIN", body="second")
        cnt = 0
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    json.loads(line); cnt += 1
                except json.JSONDecodeError:
                    pass
        check("B1 兩則乾淨記錄皆可讀（壞行外）", cnt == 2)


def test_B1_nl_prefix_helper():
    with tempfile.TemporaryDirectory() as tmp:
        f_nonl = os.path.join(tmp, "a.jsonl")
        with open(f_nonl, "w", encoding="utf-8") as f:
            f.write("x")  # 無換行收尾
        check("B1 檔尾非換行→回 '\\n'", bus._nl_prefix(f_nonl) == "\n")
        f_nl = os.path.join(tmp, "b.jsonl")
        with open(f_nl, "w", encoding="utf-8") as f:
            f.write("x\n")
        check("B1 檔尾換行→回 ''", bus._nl_prefix(f_nl) == "")
        check("B1 不存在檔→回 ''", bus._nl_prefix(os.path.join(tmp, "none")) == "")


# ── B2: registry.clear 加鎖仍正常刪檔 ───────────────────────────────────────

def test_B2_registry_clear_locked():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "b2"
        registry.set_teammate(s, "coder", pane_id="1")
        check("B2 clear 前 registry 檔存在", os.path.exists(registry._path(s)))
        registry.clear(s)
        check("B2 clear 後 registry 檔已刪", not os.path.exists(registry._path(s)))
        # clear 不因鎖而拋（可重複呼叫）
        try:
            registry.clear(s)
            check("B2 clear 冪等（再呼叫不拋）", True)
        except Exception:
            check("B2 clear 冪等（再呼叫不拋）", False)


# ── B3: tell 投遞成功才記 convo（失敗不落，重試不重複）───────────────────────

def test_B3_tell_convo_only_on_success():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = "b3"
        # 讓對方忙碌 → 走 append 路徑；預先鎖住該收件箱 → append LockTimeout → tell 應 return 1 且不記 convo
        fb = FakeBackend(state="busy")
        lock_path = bus._lock_path(s, "coder")
        os.makedirs(bus._dir(s), exist_ok=True)
        with _patched(_be=lambda sess: fb, _resolve_handle=lambda sess, n: _h(n)):
            with file_lock(lock_path, timeout=5.0):
                rc = teamops.tell(s, "coder", "task-1")
            check("B3 append 鎖逾時 → tell return 1", rc == 1)
        convo = bus.read_convo(s)
        check("B3 失敗時未寫 convo（無重複來源）",
              all(c.get("body") != "task-1" for c in convo))

        # 成功路徑（idle 注入）→ 記一次 convo
        fb2 = FakeBackend(state="idle")
        with _patched(_be=lambda sess: fb2, _resolve_handle=lambda sess, n: _h(n)):
            rc = teamops.tell(s, "coder", "task-2")
            check("B3 成功注入 → rc0", rc == 0)
        convo = bus.read_convo(s)
        n2 = sum(1 for c in convo if c.get("body") == "task-2")
        check("B3 成功時 convo 恰記一則", n2 == 1)


# ── B4: lock.py 上鎖前 seek(0)，acquire/release/reacquire ─────────────────────

def test_B4_lock_reacquire():
    with tempfile.TemporaryDirectory() as tmp:
        lp = os.path.join(tmp, ".zat_lock_b4")
        for i in range(3):
            try:
                with file_lock(lp, timeout=3.0):
                    pass
            except LockTimeout:
                check(f"B4 第{i+1}次取鎖不逾時", False)
                break
        else:
            check("B4 連續 acquire/release/reacquire 皆成功（顯式解鎖生效）", True)


if __name__ == "__main__":
    tests = [
        test_A1_inject_slash_ctrl_reject,
        test_A2_bus_safe_agent, test_A2_send_rejects_bad_to,
        test_A3_valid_model,
        test_A4_resume_rejects_bad_manifest_name,
        test_B1_half_line_not_poisoned, test_B1_nl_prefix_helper,
        test_B2_registry_clear_locked,
        test_B3_tell_convo_only_on_success,
        test_B4_lock_reacquire,
    ]
    for t in tests:
        t()
    passed = sum(1 for _, c in _results if c)
    total = len(_results)
    print(f"\n{'全部通過 ✅' if passed == total else '有失敗 ❌'} ({passed}/{total})")
    raise SystemExit(0 if passed == total else 1)
