"""單元測試：CLAUDE_CONTINUITY_ROLE 環境變數注入（2026-08-25）。

覆蓋 teamops.add()／teamops.resume() 兩處 spawn script，各恰好注入一次
`export CLAUDE_CONTINUITY_ROLE=<shlex.quote(name)>;`，供 PostCompact hook
（post-compact-reinject.py）在 compact 後判斷角色、載入專案續航 manifest。
不碰生產碼、不接 zellij／claude（FakeBackend 記錄 spawn 的 argv，斷言字串內容）。
"""
from __future__ import annotations

import os
import shlex
import tempfile
import contextlib

import bus
import manifest
import teamops
import backend as _backend

_results = []


def check(desc, cond):
    """本檔的 runner（run_zat_unit_tests.py）以 subprocess 執行，靠檔尾
    SystemExit(1) 判定失敗即可，但 check() 額外立即 assert——防呆給任何
    未來可能 import 此模組（而非 subprocess 執行）的呼叫方，不讓失敗被
    _results 吞掉、只印字卻回報成功（Codex code review 2026-08-25 點名）。"""
    _results.append((desc, bool(cond)))
    print(f"  [{'PASS' if cond else 'FAIL'}] {desc}")
    if not cond:
        raise AssertionError(desc)  # 不用 assert：python -O 會把 assert 整句移除，等於防禦失效


def _patch_bases(tmp):
    bus._BASE = tmp
    manifest._BASE = tmp
    manifest._MLOCK = os.path.join(tmp, ".zat_manifest.lock")
    teamops._ROLE_BASE = tmp   # rolefile 也進沙箱（2026-09-06 防漏到真實 ~/.claude）


class FakeBackend:
    def __init__(self, state="idle"):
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

    def name(self):
        return "zellij"

    def spawn_agent(self, spec):
        FakeBackend.last_spawns.append(spec)
        return _backend.AgentHandle(backend="zellij", agent_id=spec.agent_id,
                                    runtime_id="9", session_id=spec.session_id)

    def wait_settled(self):
        return True

    def balance(self):
        pass


FakeBackend.last_spawns = []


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


def _export_count(script: str, name: str) -> int:
    expected = f"export CLAUDE_CONTINUITY_ROLE={shlex.quote(name)}; "
    return script.count(expected)


# ── add()：script 恰好一次 export CLAUDE_CONTINUITY_ROLE=<name> ─────────────

def test_add_injects_continuity_role_once():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = f"__continuityrole_add_{os.getpid()}"
        FakeBackend.last_spawns = []
        fb = FakeBackend(state="idle")
        with _patched(_be=lambda sess: fb,
                      _live_names=lambda sess: [],
                      _active_mcp_flag=lambda: "",
                      _git_branch=lambda c: "main"):
            rc = teamops.add(s, "coder", model="sonnet", no_wait=True, work_dir=tmp)
        check("add() 正常返回", rc == 0)
        check("add() 確實觸發一次 spawn", len(FakeBackend.last_spawns) == 1)
        script = FakeBackend.last_spawns[0].argv[2]
        check("add() script 恰好一次 export CLAUDE_CONTINUITY_ROLE=coder",
              _export_count(script, "coder") == 1)
        # 沿用既有 name，不映射成別名——manifest 的 roles 鍵值就該直接對上 zat 隊員名
        check("add() 沒有把角色改名成別的字串", "CLAUDE_CONTINUITY_ROLE=tester" not in script)


# ── resume()：同一機制、同一 name ────────────────────────────────────────────

def test_resume_injects_continuity_role_once():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = f"__continuityrole_resume_{os.getpid()}"
        manifest.ensure_team(s, cwd=tmp, bus_dir=bus._dir(s))
        manifest.record_teammate(s, "integrator", session_id="sid-integrator",
                                 model="sonnet", cwd=tmp)
        data = manifest.load(s)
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
        check("resume() 確實觸發一次 spawn", len(FakeBackend.last_spawns) == 1)
        script = FakeBackend.last_spawns[0].argv[2]
        check("resume() script 恰好一次 export CLAUDE_CONTINUITY_ROLE=integrator",
              _export_count(script, "integrator") == 1)


# ── export 必須在 claude 指令之前生效（時機檢查，不只是「存在」）───────────

def test_export_precedes_claude_invocation():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        s = f"__continuityrole_order_{os.getpid()}"
        FakeBackend.last_spawns = []
        fb = FakeBackend(state="idle")
        with _patched(_be=lambda sess: fb,
                      _live_names=lambda sess: [],
                      _active_mcp_flag=lambda: "",
                      _git_branch=lambda c: "main"):
            teamops.add(s, "tester", model="sonnet", no_wait=True, work_dir=tmp)
        check("恰有一次 spawn", len(FakeBackend.last_spawns) == 1)
        script = FakeBackend.last_spawns[0].argv
        check("script 走 bash -lc（shell invocation 形狀未變）",
              script[0] == "bash" and script[1] == "-lc" and len(script) > 2)
        body = script[2]
        export_pos = body.find("export CLAUDE_CONTINUITY_ROLE=")
        claude_pos = body.find("claude --session-id")
        check("export CLAUDE_CONTINUITY_ROLE 存在", export_pos != -1)
        check("claude 指令存在", claude_pos != -1)
        check("export 在 claude 指令之前執行（同一個 ; 分隔的 shell script，順序即生效順序）",
              0 <= export_pos < claude_pos)


# ── _ASCII_NAME 閘在先：resume 對惡意 manifest 名不會走到 export 這一步 ─────

def test_resume_malicious_manifest_name_never_reaches_export():
    with tempfile.TemporaryDirectory() as tmp:
        _patch_bases(tmp)
        # 注意：session 名稱本身也會被 export 進 script（ZAT_SESSION=...），故意避開
        # 讓 session 名稱含有跟惡意隊員名相同的子字串，否則 "evil" in script 斷言會
        # 對 session 名稱誤判為偽陽性（本檔第一版就踩過這個雷：session 叫
        # "...evilname..." 導致斷言誤判 FAIL，實際 production 邏輯是對的）。
        s = f"__continuityrole_badname_{os.getpid()}"
        manifest.ensure_team(s, cwd=tmp, bus_dir=bus._dir(s))
        manifest.record_teammate(s, "good", session_id="sid-good", model="sonnet", cwd=tmp)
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
        scripts = [sp.argv[2] for sp in FakeBackend.last_spawns]
        # 精確比對完整 export 語句，不用模糊子字串（子字串判斷曾被 session 名稱本身
        # 的 "evil" 誤傷過一次，見上方註解）——直接確認惡意角色從未被 export 過。
        check("惡意名沒被拿去 export（既有 _ASCII_NAME 閘先擋掉，不靠本次改動兜底）",
              all(_export_count(sc, "..\\evil") == 0 for sc in scripts))
        check("合法名仍正確 export", any(_export_count(sc, "good") == 1 for sc in scripts))


if __name__ == "__main__":
    test_add_injects_continuity_role_once()
    test_resume_injects_continuity_role_once()
    test_export_precedes_claude_invocation()
    test_resume_malicious_manifest_name_never_reaches_export()
    total = len(_results)
    failed = sum(1 for _, ok in _results if not ok)
    print(f"\n{total - failed}/{total} passed")
    raise SystemExit(1 if failed else 0)
