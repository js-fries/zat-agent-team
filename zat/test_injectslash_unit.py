"""單元測試：inject-slash（隊長專用白名單 slash 注入，2026-07-14）。

涵蓋 teamops.inject_slash 的三重閘：白名單 / idle 硬閘 / backend 能力閘，
以及 W2 不回歸驗證（非白名單、! 開頭、多行夾帶皆拒絕或壓平）。
不碰 zellij/claude：monkeypatch _resolve_handle 與 _BE_CACHE 假 backend。
"""
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import teamops
from backend import BackendCaps

SESS = f"__injslashtest_{os.getpid()}"
_fail = 0


def check(cond, msg):
    global _fail
    if cond:
        print(f"  [PASS] {msg}")
    else:
        _fail += 1
        print(f"  [FAIL] {msg}")


class FakeBackend:
    def __init__(self, state="idle", push=True, observable=True, inject_ok=True):
        self.state = state
        self.push = push
        self.observable = observable
        self.inject_ok = inject_ok
        self.injected = []          # 記錄實際注入的文字

    def capabilities(self):
        return BackendCaps(delivery_mode="push" if self.push else "pull",
                           can_observe_state=self.observable,
                           can_capture_output=self.observable,
                           can_force_interrupt=self.push, can_tile=self.push)

    def get_state(self, h):
        return self.state

    def inject(self, h, text, timeout=15.0):
        self.injected.append(text)
        return self.inject_ok


_HANDLE = SimpleNamespace(runtime_id="42", agent_id="alpha")
_orig_resolve = teamops._resolve_handle
teamops._resolve_handle = lambda session, name: _HANDLE if name == "alpha" else None


def run(be, name="alpha", slash="/compact"):
    teamops._BE_CACHE[SESS] = be
    return teamops.inject_slash(SESS, name, slash)


try:
    # 1. 白名單內 + idle → 注入成功、內容原封不動
    be = FakeBackend()
    check(run(be, slash="/compact") == 0 and be.injected == ["/compact"],
          "/compact idle 注入成功且原封不動")

    # 2. /compact 帶引數 → 引數透傳
    be = FakeBackend()
    check(run(be, slash="/compact 保留 FPGA 時序結論") == 0
          and be.injected == ["/compact 保留 FPGA 時序結論"], "/compact 引數透傳")

    # 3. 非白名單 slash → 拒絕、零注入（防後門）
    be = FakeBackend()
    check(run(be, slash="/quit") == 1 and be.injected == [], "非白名單 /quit 拒絕")

    # 4. ! 開頭（bash 指令）→ 拒絕（W2 不回歸）
    be = FakeBackend()
    check(run(be, slash="!rm x") == 1 and be.injected == [], "! 開頭 bash 拒絕")

    # 5. 一般文字 → 拒絕（這是 tell 的事）
    be = FakeBackend()
    check(run(be, slash="幫我查 log") == 1 and be.injected == [], "一般文字拒絕")

    # 6. 多行夾帶 → 壓平單行（第二行不會變成獨立 prompt 送出）
    be = FakeBackend()
    rc = run(be, slash="/compact\n!evil")
    check(rc == 0 and be.injected == ["/compact !evil"] and "\n" not in be.injected[0],
          "多行夾帶壓平、無第二次送出")

    # 7. busy → 拒絕、不注入、不寫收件箱（W1 硬閘）
    be = FakeBackend(state="busy")
    check(run(be) == 1 and be.injected == [], "busy 拒絕注入")

    # 8. 狀態不明 → 拒絕
    be = FakeBackend(state="unknown")
    check(run(be) == 1 and be.injected == [], "unknown 拒絕注入")

    # 9. pull backend（window 後路）→ 拒絕
    be = FakeBackend(push=False, observable=False)
    check(run(be) == 1 and be.injected == [], "pull backend 拒絕")

    # 10. 找不到隊員 → 拒絕
    be = FakeBackend()
    check(run(be, name="ghost") == 1 and be.injected == [], "查無隊員拒絕")

    # 11. write-chars 失敗 → 回傳 1
    be = FakeBackend(inject_ok=False)
    check(run(be) == 1, "注入失敗回報 rc=1")
finally:
    teamops._resolve_handle = _orig_resolve
    teamops._BE_CACHE.pop(SESS, None)

print(f"\n{'全部通過' if _fail == 0 else f'{_fail} 項失敗'}")
sys.exit(1 if _fail else 0)
