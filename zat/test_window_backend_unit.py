"""單元測試：Phase B2 — WindowBackend（pwsh 視窗後路 backend）。
mock subprocess / registry / _pid_alive，不真的開視窗，驗證 process 生命週期邏輯。"""
import os, sys, types, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backend
import registry

_fail = 0
def check(c, m):
    global _fail
    print(("  [PASS] " if c else "  [FAIL] ") + m)
    if not c: _fail += 1


class _CP:
    def __init__(self, rc=0, stdout=""):
        self.returncode = rc
        self.stdout = stdout


# 攔截 subprocess.run
calls = []
class _FakeSub:
    SubprocessError = Exception
    def __init__(self, responder):
        self._r = responder
    def run(self, args, **k):
        calls.append((list(args), k))
        return self._r(args)

try:
    SESS = "__win_test__"
    be = backend.WindowBackend(SESS)

    # 1. 身分 / capabilities
    check(be.name() == "window", "name()=window")
    caps = be.capabilities()
    check(caps.delivery_mode == "pull", "window caps.delivery_mode=pull（B2 無 push）")
    check(not caps.can_observe_state, "window 不可觀測狀態")
    check(not caps.can_capture_output, "window 不可擷取畫面")
    check(not caps.can_tile, "window 不可平鋪")
    check(be.placement_hint() is None, "placement_hint=None")

    # 2. spawn_agent：寫 launcher.sh + Start-Process 取 PID
    def _resp_spawn(args):
        # powershell Start-Process → 回 PID
        return _CP(0, "12345")
    backend.subprocess = _FakeSub(_resp_spawn)
    calls.clear()
    spec = backend.SpawnSpec(agent_id="alpha", argv=["bash", "-lc", "echo hi; claude --x"],
                             cwd="C:/w", session_id="sid-1")
    h = be.spawn_agent(spec)
    check(h.runtime_id == "12345" and h.pid == 12345, "spawn 取得 PID 當 runtime_id")
    check(h.backend == "window" and h.agent_id == "alpha", "handle 欄位正確")
    # launcher 檔有被寫出且含 script
    lp = be._launcher_path("alpha")
    body = open(lp, encoding="utf-8").read() if os.path.exists(lp) else ""
    check("claude --x" in body and body.startswith("#!/bin/bash"), "launcher.sh 寫出 script")
    # powershell 指令含 Start-Process + bash + -PassThru
    ps_call = calls[-1][0]
    joined = " ".join(ps_call)
    check("powershell" in ps_call[0] and "Start-Process" in joined and "-PassThru" in joined,
          "spawn 用 powershell Start-Process -PassThru")
    os.unlink(lp)

    # spawn 失敗（無數字 PID）→ runtime_id None
    backend.subprocess = _FakeSub(lambda a: _CP(0, "ERROR no pid"))
    h2 = be.spawn_agent(backend.SpawnSpec(agent_id="beta", argv=["bash", "-lc", "x"],
                                          cwd="C:/w", session_id="s"))
    check(h2.runtime_id is None, "spawn 無 PID → runtime_id None")
    if os.path.exists(be._launcher_path("beta")): os.unlink(be._launcher_path("beta"))

    # 3. close（session_id-based）：用 sid 找真 claude PID 殺 + 殺 launcher bash 樹
    #    ⚠️ MSYS reparent 使 claude.exe 跑出 launcher bash 樹外，必須靠 sid 精準定位（live 實證）。
    kill_calls = []
    be._find_pids_by_sid = lambda sid: [2001, 2002] if sid == "sid-X" else []
    be._taskkill_tree = lambda pid: (kill_calls.append(pid), True)[1]
    okc = be.close(backend.AgentHandle(backend="window", agent_id="a", runtime_id="999",
                                       session_id="sid-X", pid=999))
    check(okc and set(kill_calls) == {2001, 2002, 999},
          "close 用 sid 殺真 claude(2001/2002)+殺 launcher bash 樹(999)")
    # 無 sid 也無 runtime_id → 殺不到
    kill_calls.clear()
    be._find_pids_by_sid = lambda sid: []
    check(be.close(backend.AgentHandle(backend="window", agent_id="a", runtime_id=None,
                                       session_id="")) is False, "close 無 sid/runtime → False")

    # 4. get_state（session_id-based）：sid 對應 claude 存活→unknown，否則 dead
    be._find_pids_by_sid = lambda sid: [3001] if sid == "live-sid" else []
    check(be.get_state(backend.AgentHandle("window", "a", "1", "live-sid")) == "unknown",
          "sid 存活 → unknown（不可觀測 idle/busy）")
    check(be.get_state(backend.AgentHandle("window", "a", "1", "dead-sid")) == "dead",
          "sid 無對應程序 → dead")

    # 5. capture_output → None；inject → False（B2 無 push）
    check(be.capture_output(backend.AgentHandle("window", "a", "1", "")) is None,
          "capture_output=None")
    check(be.inject(backend.AgentHandle("window", "a", "1", ""), "hi") is False,
          "inject=False（無 push 通道）")

    # 6. resolve / live_names / list_live：靠 registry（含 session_id）+ sid 存活
    registry.load = lambda s: {"teammates": {
        "alpha": {"pane_id": "555", "session_id": "sid-alpha"},
        "beta": {"pane_id": "777", "session_id": "sid-beta"}}}
    be._find_pids_by_sid = lambda sid: [9000] if sid == "sid-alpha" else []  # 只有 alpha 活
    rh = be.resolve("alpha")
    check(rh is not None and rh.runtime_id == "555" and rh.session_id == "sid-alpha",
          "resolve 由 registry 取 pid+session_id")
    check(be.resolve("ghost") is None, "resolve 無記錄 → None")
    check(be.live_names() == {"alpha"}, "live_names 只含 sid 存活者（beta 已死被濾）")
    ll = be.list_live()
    check(len(ll) == 1 and ll[0].agent_id == "alpha", "list_live 只回 sid 存活隊員")

    # 7. balance no-op（不丟例外）
    be.balance()
    check(True, "balance no-op")

    # 8. get_backend 選擇：ZAT_BACKEND=window → WindowBackend；明示 name 優先
    os.environ.pop("ZAT_BACKEND", None)
    import manifest
    manifest.load = lambda s: {}   # 無 backend 記錄
    check(isinstance(backend.get_backend(SESS), backend.ZellijBackend),
          "預設（無 env/manifest）→ ZellijBackend（安全預設，不誤判 window）")
    check(isinstance(backend.get_backend(SESS, name="window"), backend.WindowBackend),
          "明示 name=window → WindowBackend")
    os.environ["ZAT_BACKEND"] = "window"
    check(isinstance(backend.get_backend(SESS), backend.WindowBackend),
          "ZAT_BACKEND=window → WindowBackend")
    os.environ.pop("ZAT_BACKEND", None)
    manifest.load = lambda s: {"backend": "window"}
    check(isinstance(backend.get_backend(SESS), backend.WindowBackend),
          "manifest.backend=window → WindowBackend（B4 用）")

except Exception as e:
    import traceback; traceback.print_exc()
    _fail += 1

print()
print("全部通過 ✅" if not _fail else f"{_fail} 項失敗 ❌")
sys.exit(1 if _fail else 0)
