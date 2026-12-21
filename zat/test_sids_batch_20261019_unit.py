"""單元測試：find_pids_by_sids / kill_tree_by_sids 批次版（2026-10-19）。

事故（claude-team-1019-163156）：/exit trap Step 1a 每圈對每名隊員各跑一次 PowerShell 全程序
枚舉（6 圈×7 人），關團拖 4 分鐘；期間 close-all 介入把名冊清空，Step 1b 收到 0 人。
涵蓋（假 subprocess.run，不碰 PowerShell/taskkill）：
1. 多 sid 只發一次 PowerShell；比對正確、查無的 sid 回空 list。
2. 非法行（無 PID）被忽略；空清單不發查詢。
3. PowerShell 失敗 → 全部空 list（fail-closed，與舊行為一致）。
4. find_pids_by_sid 單 sid 版仍可用（委派批次版）。
5. kill_tree_by_sids：一次查詢、對每個 PID 各 taskkill 一次。
"""
import os
import subprocess
import sys
from types import SimpleNamespace
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backend

_fail = 0


def check(cond, msg):
    global _fail
    print(("  [PASS] " if cond else "  [FAIL] ") + msg)
    if not cond:
        _fail += 1


calls = []
A = "aaaaaaaa-1111-2222-3333-444444444444"
B = "bbbbbbbb-1111-2222-3333-444444444444"
C = "cccccccc-1111-2222-3333-444444444444"
PS_OUT = (f"100\tC:\\x\\claude.exe --session-id {A} --model opus\n"
          f"101\tsh.exe -c claude --session-id {A}\n"
          f"200\tnode.exe cli.js --session-id {B}\n"
          "garbage line without tab\n"
          "notpid\tclaude.exe --session-id zzz\n")


def fake_run(argv, **kw):
    calls.append(argv)
    if argv[0] == "powershell":
        return SimpleNamespace(returncode=0, stdout=PS_OUT, stderr="")
    return SimpleNamespace(returncode=0, stdout="", stderr="")


def fake_run_fail(argv, **kw):
    calls.append(argv)
    raise subprocess.TimeoutExpired(argv, 1)


backend.subprocess.run = fake_run

print("[sids] 1 批次查詢")
calls.clear()
r = backend.find_pids_by_sids([A, B, C])
check(sum(1 for c in calls if c[0] == "powershell") == 1, f"3 個 sid 只發 1 次 PowerShell（得 {len(calls)}）")
check(r[A] == [100, 101] and r[B] == [200] and r[C] == [], f"比對結果正確（{r}）")

print("[sids] 2 空清單／非法行")
calls.clear()
check(backend.find_pids_by_sids([]) == {} and not calls, "空清單不發查詢")
check(backend.find_pids_by_sids([None, ""]) == {}, "None/空字串被過濾")

print("[sids] 3 PowerShell 失敗 fail-closed")
backend.subprocess.run = fake_run_fail
calls.clear()
r = backend.find_pids_by_sids([A, B])
check(r == {A: [], B: []}, f"逾時 → 全空（{r}）")
backend.subprocess.run = fake_run

print("[sids] 4 單 sid 版委派")
calls.clear()
check(backend.find_pids_by_sid(A) == [100, 101], "find_pids_by_sid(A) == [100, 101]")
check(backend.find_pids_by_sid(None) == [] and len(calls) == 1, "None 不發查詢")

print("[sids] 5 kill_tree_by_sids")
calls.clear()
k = backend.kill_tree_by_sids([A, B, C])
ps_n = sum(1 for c in calls if c[0] == "powershell")
tk = [c[4] for c in calls if c[0] == "taskkill"]
check(ps_n == 1, f"一次查詢（得 {ps_n}）")
check(sorted(tk) == ["100", "101", "200"], f"taskkill 100/101/200（得 {tk}）")
check(k == {A: [100, 101], B: [200], C: []}, f"回傳 killed map（{k}）")

print("FAIL" if _fail else "ALL PASS", _fail)
sys.exit(1 if _fail else 0)
