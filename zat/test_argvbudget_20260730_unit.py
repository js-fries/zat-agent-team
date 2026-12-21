"""單元測試：argv 位元組預算（2026-07-30 事故防復發）。

事故：resume 時 coder 的 30 則回放組出 35,919 B 的 role，
`claude --append-system-prompt "$(cat rolefile)"` 命令列超過 Windows CreateProcess 上限
32,767 B → bash 回 Argument list too long、claude 從未 exec → pane 內命令立刻結束 →
zellij 收掉 pane → 事後核驗只看到「pane 已消失（二次確認）」查不出原因。
tester(16.7 KB)/integrator(28.6 KB) 因此倖存，只有最大的 coder 掉。

本測試守住三件事：
1. 位元組預算會把回放則數逐級降到 role ≤ _ROLE_BYTES_BUDGET（且永遠 < 32,767）。
2. _assert_spawn_argv_safe 對超標 script+rolefile 一定 raise（不放行註定死的 pane）。
3. cap=0 邊界不會因 convo[-0:] 回傳整串而反而變成全量回放。
"""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import teamops

OS_ARGV_LIMIT = 32767

_fail = 0
def check(c, m):
    global _fail
    print(("  [PASS] " if c else "  [FAIL] ") + m)
    if not c:
        _fail += 1


def _convo(n, body_bytes):
    """n 則、每則 body 約 body_bytes 大的假對話（模擬貼 code 的 coder）。"""
    body = "X" * body_bytes
    return [{"from": "MAIN" if i % 2 else "coder", "to": "coder" if i % 2 else "MAIN",
             "body": f"{i}:{body}", "ts": i} for i in range(n)]


try:
    BUDGET = teamops._ROLE_BYTES_BUDGET
    HARD = teamops._ROLE_BYTES_HARD
    CAP = teamops._CONVO_REPLAY_CAP

    check(HARD < OS_ARGV_LIMIT, f"硬上限 {HARD} < OS argv 上限 {OS_ARGV_LIMIT}")
    check(BUDGET <= HARD, f"預算 {BUDGET} ≤ 硬上限 {HARD}")

    # 1. 小對話：不觸發降級，回放則數維持 cap
    small = _convo(CAP, 40)
    role, n = teamops._compose_recovery_role("coder", "nonce", "C:/w", "main", "C:/w", small)
    check(n == CAP, f"小對話不降級（回放 {n} 則 == cap {CAP}）")
    check(len(role.encode("utf-8")) <= BUDGET, "小對話 role 在預算內")

    # 2. 重現事故量級（30 則 × 1.2 KB ≈ 36 KB）→ 必須自動降級且壓進預算
    big = _convo(CAP, 1200)
    role, n = teamops._compose_recovery_role("coder", "nonce", "C:/w", "main", "C:/w", big)
    size = len(role.encode("utf-8"))
    check(size <= BUDGET, f"事故量級被壓進預算（{size} B ≤ {BUDGET} B）")
    check(size < OS_ARGV_LIMIT, f"事故量級 role < OS argv 上限（{size} < {OS_ARGV_LIMIT}）")
    check(0 < n < CAP, f"回放則數被調降但不為 0（{n} 則）")

    # 3. 極端：每則就 8 KB，砍到剩幾則也仍在預算內（不得放行超標）
    huge = _convo(CAP, 8000)
    role, n = teamops._compose_recovery_role("coder", "nonce", "C:/w", "main", "C:/w", huge)
    size = len(role.encode("utf-8"))
    check(size <= HARD, f"極端量級不超硬上限（{size} B ≤ {HARD} B）")
    check(size < OS_ARGV_LIMIT, f"極端量級 role < OS argv 上限（{size}）")

    # 4. 硬閘：超大 rolefile 一定 raise
    fd, big_rf = tempfile.mkstemp(suffix=".txt")
    os.close(fd)
    with open(big_rf, "w", encoding="utf-8") as f:
        f.write("A" * (HARD + 5000))
    raised = False
    try:
        teamops._assert_spawn_argv_safe("coder", "claude --append-system-prompt \"$(cat x)\"", big_rf)
    except RuntimeError:
        raised = True
    check(raised, "超大 rolefile → _assert_spawn_argv_safe raise（不 spawn）")

    # 5. 硬閘不誤擋正常大小
    with open(big_rf, "w", encoding="utf-8") as f:
        f.write("A" * 5000)
    ok = True
    try:
        teamops._assert_spawn_argv_safe("coder", "claude --append-system-prompt \"$(cat x)\"", big_rf)
    except RuntimeError:
        ok = False
    check(ok, "正常大小 rolefile 不被誤擋")
    os.remove(big_rf)

    # 6. cap=0 邊界：convo[-0:] 舊坑不得回傳整串
    kept, omitted, total = teamops._condense_convo(_convo(10, 10), cap=0, head=6)
    check(len(kept) == 0 and omitted == 10 and total == 10,
          f"cap=0 → 不回放（kept={len(kept)}, omitted={omitted}）")

    # 7. 降 cap 時 head/tail 切段仍正確（不得用模組常數切）
    conv = _convo(100, 10)
    conv[0]["body"] = "ORIGIN"
    conv[-1]["body"] = "LATEST"
    txt, n = teamops._format_convo_replay("coder", conv, cap=10)
    check(n == 10, f"cap=10 → 回放 10 則（實得 {n}）")
    check("ORIGIN" in txt and "LATEST" in txt, "降 cap 後仍保留任務起源與最新狀態")
    check("省略" in txt, "降 cap 後明示中段省略（不靜默截斷）")

    # ---- 完整對話正本指標（2026-07-30）：回放被壓縮時，隊員必須知道去哪讀全文 ----
    conv = _convo(CAP, 1200)
    role_no_ptr, _ = teamops._compose_recovery_role("coder", "n", "C:/w", "main", "C:/w", conv)
    check("完整對話正本" not in role_no_ptr, "未給 convo_path 時不加指標段（相容舊呼叫）")
    role_ptr, n_ptr = teamops._compose_recovery_role(
        "coder", "n", "C:/w", "main", "C:/w", conv,
        convo_path=r"C:\Users\your-user\.claude\.zat_bus_x\convo.jsonl")
    check("完整對話正本" in role_ptr, "有 convo_path 時附上完整正本指標段")
    check("convo.jsonl" in role_ptr, "指標段含實際檔案路徑")
    check(f"共 **{len(conv)} 則**" in role_ptr, f"指標段標明正本總則數（{len(conv)}）")
    check(len(role_ptr.encode("utf-8")) <= BUDGET,
          f"加了指標段仍在預算內（{len(role_ptr.encode('utf-8'))} B）")

    # ---- resume 前置孤兒清掃（2026-07-30 使用者要求）：範圍必須只限本團隊舊 sid ----
    ALIVE = {"sid-coder": [111, 112], "sid-tester": [222], "sid-other-team": [999]}
    calls = []

    def fake_find(sid):
        return list(ALIVE.get(sid, []))

    def fake_kill(sid):
        calls.append(sid)
        return list(ALIVE.get(sid, []))

    _orig_find, _orig_kill = teamops._backend.find_pids_by_sid, teamops._backend.kill_tree_by_sid
    teamops._backend.find_pids_by_sid, teamops._backend.kill_tree_by_sid = fake_find, fake_kill
    try:
        tms = {
            "coder": {"session_id": "sid-coder"},        # 舊 sid 有孤兒、不在線 → 該清
            "tester": {"session_id": "sid-tester"},      # 舊 sid 有孤兒、但在線 → 不可清
            "integrator": {"session_id": "sid-gone"},    # 舊 sid 已無程序 → 不用清
            "nosid": {},                                 # 無 sid → 略過
        }
        swept = teamops._sweep_stale_teammates(tms, live_names=["tester"])
        check(calls == ["sid-coder"], f"只清本團隊、不在線的舊 sid（實際清了 {calls}）")
        check("sid-other-team" not in calls, "不會碰其他團隊的 sid")
        check(len(swept) == 1 and swept[0].startswith("coder("), f"回報清掃結果（{swept}）")

        # 清掃失敗不得讓 resume 整體炸掉
        def boom(sid):
            raise RuntimeError("taskkill 掛了")

        teamops._backend.kill_tree_by_sid = boom
        ok = True
        try:
            teamops._sweep_stale_teammates({"coder": {"session_id": "sid-coder"}}, live_names=[])
        except Exception:
            ok = False
        check(ok, "清掃失敗被吞掉、不擋 resume")
    finally:
        teamops._backend.find_pids_by_sid, teamops._backend.kill_tree_by_sid = _orig_find, _orig_kill

except Exception as e:
    import traceback
    traceback.print_exc()
    _fail += 1

print(("FAIL: %d" % _fail) if _fail else "ALL PASS")
sys.exit(1 if _fail else 0)
