"""Live：暴力中斷孤兒 GC（盲點②，2026-06-30 顧問交叉點名）。

模擬「視窗被 X 掉 / 啟動途中被 kill，底層 claude/sh 被 MSYS reparent 成孤兒」：
起一個 commandline 帶 `--session-id <uuid>` 的真 sh.exe（Name 命中 GC 過濾），不掛在任何
launcher 樹下（＝孤兒）。驗證 WindowBackend 能：
- `_find_pids_by_sid` 用 sid 精準抓到該孤兒（不靠 launcher PID）
- `close()` 把它砍乾淨
- 砍完 `_find_pids_by_sid` 回空（無殘留）
另驗 self-match 防護：用一個無關 uuid 查詢，不會誤抓執行查詢的 powershell 自己。
"""
import os
import sys
import time
import uuid
import subprocess

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backend as _backend

SESS = f"__gcorphan_{os.getpid()}"
SID = str(uuid.uuid4())
_fail = 0


def check(c, m):
    global _fail
    print(("  [PASS] " if c else "  [FAIL] ") + m)
    if not c:
        _fail += 1


NODE = r"C:\Program Files\nodejs\node.exe"

be = _backend.WindowBackend(SESS)
orphan_pid = None
try:
    if not os.path.exists(NODE):
        print(f"  [SKIP] 找不到 node.exe（{NODE}），略過孤兒 GC live 測試")
        sys.exit(0)

    # 起孤兒：node.exe 睡著 120s，commandline 帶 --session-id <SID>（模擬 MSYS reparent 走的真
    # 隊員程序——Name 命中 GC 過濾集合 claude/sh/node，且穩定存活、commandline 可靠持有 sid）。
    # 不經 launcher、不記 runtime_id → 純靠 sid 才找得到（正是暴力中斷後的孤兒處境）。
    # 用 '--' 分隔：之後的 token 成為程式參數，node 不解析（否則 node 把 --session-id 當未知
    # flag 立即退出）；但 --session-id <sid> 仍出現在 node.exe 的 commandline 供 GC 比對。
    ps = (f"$p = Start-Process -FilePath '{NODE}' "
          f"-ArgumentList '-e','setTimeout(()=>{{}},120000)','--','--session-id','{SID}' "
          f"-WindowStyle Hidden -PassThru; $p.Id")
    cp = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                        capture_output=True, text=True, timeout=20)
    launcher_pid = next((int(x) for x in (cp.stdout or "").split() if x.strip().isdigit()), None)
    time.sleep(2.0)  # 等 sh 真的起來、commandline 可被 CIM 查到

    found = be._find_pids_by_sid(SID)
    check(bool(found), f"用 sid 抓到孤兒程序（pids={found}）")
    orphan_pid = found[0] if found else None

    # self-match 防護：拿一個無關 uuid 查，不該抓到任何東西（尤其別抓到查詢用的 powershell）
    bogus = be._find_pids_by_sid(str(uuid.uuid4()))
    check(bogus == [], f"無關 uuid 查詢回空（self-match 防護，實得 {bogus}）")

    # close：用只帶 sid 的 handle（無 runtime_id，模擬 launcher 已不在）→ 應靠 sid 砍掉孤兒
    handle = _backend.AgentHandle(backend="window", agent_id="ghost",
                                  runtime_id=None, session_id=SID, pid=None)
    killed = be.close(handle)
    check(killed, "close() 回報有砍到程序（靠 sid，不靠 launcher PID）")

    time.sleep(1.5)
    after = be._find_pids_by_sid(SID)
    check(after == [], f"close 後孤兒清乾淨（殘留={after}）")
    if not after:
        orphan_pid = None

finally:
    # 保險清理：若測試中途失敗仍殺掉孤兒，不留垃圾程序
    if orphan_pid:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(orphan_pid)],
                       capture_output=True)
    # 殘掃同 sid
    for pid in be._find_pids_by_sid(SID):
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)

print()
print("全部通過 ✅" if not _fail else f"{_fail} 項失敗 ❌")
sys.exit(1 if _fail else 0)
