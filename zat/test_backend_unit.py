"""單元測試：Phase B1 — backend 抽象（ZellijBackend）。
monkeypatch zellij_adapter 使測試不需真 zellij，驗證 primitives 正確對應底層呼叫。"""
import os, sys, types
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backend
import zellij_adapter as zj

_fail = 0
def check(c, m):
    global _fail
    print(("  [PASS] " if c else "  [FAIL] ") + m)
    if not c: _fail += 1


class _CP:
    def __init__(self, rc=0, stdout=""):
        self.returncode = rc
        self.stdout = stdout


# ---- 攔截 zj 呼叫 ----
calls = []
def _rec(tag):
    def f(*a, **k):
        calls.append((tag, a, k))
        return _CP(0, "")
    return f

try:
    SESS = "__be_test__"
    be = backend.ZellijBackend(SESS)

    # 1. 身分 / capabilities
    check(be.name() == "zellij", "name()=zellij")
    caps = be.capabilities()
    check(caps.delivery_mode == "push", "zellij caps.delivery_mode=push")
    check(caps.can_observe_state and caps.can_capture_output and caps.can_tile,
          "zellij caps：可觀測/可擷取/可平鋪")

    # 2. get_state：dump_screen 末行有 ❯ → idle，否則 busy
    zj.dump_screen = lambda pid, session=None: "some output\n❯ "
    zj.strip_ansi = lambda s: s
    h = backend.AgentHandle(backend="zellij", agent_id="alpha", runtime_id="terminal_1",
                            session_id="x")
    check(be.get_state(h) == "idle", "get_state ❯ → idle")
    zj.dump_screen = lambda pid, session=None: "thinking...\nrunning tool"
    check(be.get_state(h) == "busy", "get_state 無 ❯ → busy")
    # runtime_id 缺失 → unknown
    h0 = backend.AgentHandle(backend="zellij", agent_id="x", runtime_id=None, session_id="")
    check(be.get_state(h0) == "unknown", "get_state runtime_id=None → unknown")

    # 3. inject：write_chars 成功 + write_byte(ENTER) 成功 → True
    zj.write_chars = _rec("wc")
    zj.write_byte = _rec("wb")
    calls.clear()
    ok = be.inject(h, "hello")
    tags = [c[0] for c in calls]
    check(ok and tags == ["wc", "wb"], "inject = write_chars 後 write_byte(ENTER)")
    check(calls[1][1][1] == zj.ENTER, "inject 第二步送 ENTER byte")
    # write_chars 失敗 → 不送 ENTER、回 False
    zj.write_chars = lambda *a, **k: _CP(1, "")
    calls.clear()
    check(be.inject(h, "x") is False, "inject write_chars 失敗 → False")

    # 3b. [2026-09-07] ENTER 被當成貼上換行 → 訊息卡輸入框 → 必須補按（F2P：舊碼只送 1 次 ENTER）
    be._VERIFY_WAIT = 0.01
    be._SETTLE_PER_CHAR = 0.0
    be._SETTLE_BASE = 0.0
    zj.write_chars = _rec("wc")
    long_msg = "【MAIN → coder】" + "很長的訊息 " * 60 + "結尾 python zat.py send --from MAIN --to coder --msg \"你的回覆\""
    # 畫面：尾段仍在輸入框、其後只有空行與分隔線，沒有任何活動列
    stuck = "❯ " + long_msg + "\n\n─────────────\n  🤖 Sonnet 5  bypass permissions on"
    zj.dump_screen = lambda pid, session=None: stuck
    calls.clear()
    ok = be.inject(h, long_msg)
    n_enter = sum(1 for c in calls if c[0] == "wb" and c[1][1] == zj.ENTER)
    n_ctrlu = sum(1 for c in calls if c[0] == "wb" and c[1][1] == zj.CTRL_U)
    n_bs = sum(1 for c in calls if c[0] == "wb" and c[1][1] == zj.BACKSPACE)
    # [claude code 2026-10-01] 清框由「1 次 Ctrl-U」改為每行 Ctrl-U＋Backspace（補按的 ENTER 會在框內多出換行）
    check(ok is False and n_enter == 1 + be._ENTER_RETRIES and n_ctrlu == be._ENTER_RETRIES + 2 and n_bs == n_ctrlu,
          f"inject 卡輸入框 → 補按到上限後逐行清框並回 False（ENTER {n_enter}、Ctrl-U {n_ctrlu}、Backspace {n_bs}）")
    # B1 第二修：訊息送進忙碌隊員被 CC 排隊顯示在最底（回顯 `> …`、後面沒活動列）→ 不是卡住，不補按
    queued = "· Crunching… (3s · esc to interrupt)\n> " + long_msg + "\n─────────────\n❯ "
    zj.dump_screen = lambda pid, session=None: queued
    calls.clear()
    ok = be.inject(h, long_msg)
    check(ok and sum(1 for c in calls if c[0] == "wb") == 1, "inject 排隊回顯 `> …` → 不補按")
    # ⑤ CC 2.1.263 忙碌排隊實錄（2026-09-07 DEMO MAIN 38 欄 pane）：回顯是 `❯ 訊息…` 換行、
    #    輸入列是 `❯ Press up to edit queued messages`，沒有 `>` 回顯、沒有空 ❯、尾段後無活動列 → 舊四訊號全誤判
    real_q = ("  Ran 5 shell commands● 回覆 your-user 確認完成。✽ Transfiguring… (1m 45s · ↓ 3.0k tokens)\n"
              "  ⎿  Tip: Run /team-onboarding\n"
              "     your team in one link  ❯ " + long_msg[:20] + "\n"
              "     " + long_msg[20:60] + "\n"
              "     " + long_msg[60:] + "\n"
              "\n"
              "──────────────────────❯ Press up to edit queued messages\n"
              "──────────────────────  🤖 Sonnet 5  develop⚡medium\n")
    # ⑥ idle 隊員收長訊息實錄（2026-09-07 DEMO MAIN，第三次同型誤判）：回顯是 `❯ 訊息…` 換行到底、
    #    輸入列與框線同一行 `───────❯ `、送出瞬間尚無活動列 → ①成立、②④舊寫法都認不出 → 誤判卡框
    real_idle = ("  ⎿  Stop hook error: 你還有未讀的隊友訊息\n"
                 "❯ " + long_msg[:40] + "\n"
                 "  " + long_msg[40:100] + "\n"
                 "  " + long_msg[100:] + "\n"
                 "───────────────────────────────────────────────────❯ \n"
                 "───────────────────────────────────────────────────  🤖 Sonnet 5  develop⚡medium🧠15%/1M\n"
                 "  ⏵⏵ bypass permissions on (shift+tab to cycle) ·\n")
    zj.dump_screen = lambda pid, session=None: real_idle
    calls.clear()
    ok = be.inject(h, long_msg)
    check(ok and sum(1 for c in calls if c[0] == "wb") == 1, "inject idle 長訊息（❯ 回顯＋框線黏輸入列）→ 不補按、回 True")
    # 反例：訊息真的還在框內（尾段在、沒有 ❯ 回顯、沒有空輸入列、沒有活動列）→ 仍要判卡
    stuck = ("───────────────────────────────────────────────────❯ " + long_msg[:40] + "\n"
             "  " + long_msg[40:] + "\n"
             "───────────────────────────────────────────────────  🤖 Sonnet 5\n")
    zj.dump_screen = lambda pid, session=None: stuck
    check(be._input_pending(h, long_msg) is True, "反例：訊息真卡在框內（❯ 後接的是訊息本身且無空輸入列）→ 仍判卡")
    zj.dump_screen = lambda pid, session=None: real_q
    calls.clear()
    ok = be.inject(h, long_msg)
    check(ok and sum(1 for c in calls if c[0] == "wb") == 1, "inject 忙碌排隊（Press up to edit queued messages）→ 不補按、回 True")
    # 空的 ❯ 輸入列可見（訊息已送出、CC 尚未畫活動列）→ 不補按
    sentidle = "> " + long_msg + "\n─────────────\n❯ \n─────────────"
    zj.dump_screen = lambda pid, session=None: sentidle
    calls.clear()
    be.inject(h, long_msg)
    check(sum(1 for c in calls if c[0] == "wb") == 1, "inject 空 ❯ 輸入列可見 → 不補按")
    # B2：忙碌專屬字串優先於 ❯
    zj.dump_screen = lambda pid, session=None: "● Task Output\n  Waiting for task (esc to interrupt)\n─────\n❯ \n─────"
    check(be.get_state(h) == "busy", "get_state 有 esc to interrupt 即 busy（雖然底部有 ❯）")
    zj.dump_screen = lambda pid, session=None: "✻ Tempering… (7m 9s · ↓ 2.1k tokens)\n─────\n❯ "
    check(be.get_state(h) == "busy", "get_state 旋轉符進行列 → busy")
    zj.dump_screen = lambda pid, session=None: "● done.\n─────\n❯ \n─────"
    check(be.get_state(h) == "idle", "get_state 無忙碌訊號且有 ❯ → idle")
    # 送出成功的畫面：回顯 `> …` 之後有活動列 → 只送 1 次 ENTER（負控制：不亂補按）
    sent = "> " + long_msg + "\n\n· Tempering… (2s · esc to interrupt)\n─────────────\n❯ "
    zj.dump_screen = lambda pid, session=None: sent
    calls.clear()
    ok = be.inject(h, long_msg)
    n_enter = sum(1 for c in calls if c[0] == "wb")
    check(ok and n_enter == 1, f"inject 已送出（有活動列）→ 不補按（ENTER 共 {n_enter} 次）")
    # 第一次卡、補按一次後畫面出現活動列 → 恰好 2 次
    seq = iter([stuck, sent, sent])
    zj.dump_screen = lambda pid, session=None: next(seq)
    calls.clear()
    ok = be.inject(h, long_msg)
    n_enter = sum(1 for c in calls if c[0] == "wb")
    check(ok and n_enter == 2, f"inject 補按一次即送出 → ENTER 共 {n_enter} 次（預期 2）")
    # 畫面上根本找不到尾段（被捲走/其他內容）→ 不補按
    zj.dump_screen = lambda pid, session=None: "some other output\n❯ "
    calls.clear()
    be.inject(h, long_msg)
    check(sum(1 for c in calls if c[0] == "wb") == 1, "inject 畫面無尾段 → 不補按")
    be._VERIFY_WAIT = backend.ZellijBackend._VERIFY_WAIT
    be._SETTLE_PER_CHAR = backend.ZellijBackend._SETTLE_PER_CHAR
    be._SETTLE_BASE = backend.ZellijBackend._SETTLE_BASE

    # 4. resolve：name 匹配 list_panes
    zj.list_panes = lambda session=None: [
        {"name": "alpha", "pane_id": 5},
        {"name": "MAIN", "pane_id": 0},
    ]
    rh = be.resolve("alpha")
    check(rh is not None and rh.runtime_id == "5", "resolve name→pane_id")
    check(be.resolve("ghost") is None, "resolve 找不到 → None")
    # pane_id_hint 優先
    check(be.resolve("alpha", pane_id_hint="9").runtime_id == "9", "resolve 採 pane_id_hint")

    # 5. live_names / list_live
    check(be.live_names() == {"alpha", "MAIN"}, "live_names 收集 name")
    ll = be.list_live()
    check(len(ll) == 2 and all(isinstance(x, backend.AgentHandle) for x in ll),
          "list_live 回 AgentHandle 清單")
    # is_plugin 應被排除
    zj.list_panes = lambda session=None: [
        {"name": "alpha", "pane_id": 5},
        {"is_plugin": True, "pane_id": 99},
    ]
    check(len(be.list_live()) == 1, "list_live 排除 plugin pane")

    # 6. close：有 runtime_id → 呼 close_pane；無 → False
    zj.close_pane = lambda pid, session=None: _CP(0, "")
    check(be.close(h) is True, "close 有 runtime_id → True")
    check(be.close(h0) is False, "close runtime_id=None → False")

    # 7. get_backend 選擇器：B1 任何選擇都回 zellij（未實作 fallback）
    b1 = backend.get_backend(SESS, name="zellij")
    check(isinstance(b1, backend.ZellijBackend), "get_backend('zellij') → ZellijBackend")
    b2 = backend.get_backend(SESS, name="window")
    check(isinstance(b2, backend.WindowBackend), "get_backend('window') → WindowBackend（B2）")

except Exception as e:
    import traceback; traceback.print_exc()
    _fail += 1

print()
print("全部通過 ✅" if not _fail else f"{_fail} 項失敗 ❌")
sys.exit(1 if _fail else 0)
