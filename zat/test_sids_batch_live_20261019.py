"""真程序正控制（live，不在 run_zat_unit_tests 自動清單；改 backend.find_pids_by_sids 的 PowerShell
字串後必跑）：起一個 node.exe 帶 --session-id <uuid>，必須抓到它、假 uuid 必須為空。
2026-10-19：單元測試用假 PS 輸出全綠、真程序卻抓 0 個（單引號內 `t 不展成 tab），就是這支抓到的。
注意 node 的 -e 之後要先放 `--`，否則 --session-id 被當 node 選項直接退出。"""
import os, subprocess, sys, time, uuid
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import backend

sid = str(uuid.uuid4())
bogus = str(uuid.uuid4())
p = subprocess.Popen(["node", "-e", "setTimeout(function(){}, 40000)", "--", "--session-id", sid],
                     creationflags=0x08000000, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
ok = False
try:
    time.sleep(1.5)
    r = backend.find_pids_by_sids([sid, bogus])
    print("found:", {k[:8]: v for k, v in r.items()})
    ok = p.pid in r[sid] and r[bogus] == []
    ok = ok and p.pid in backend.find_pids_by_sid(sid)
    print("POSITIVE_CONTROL", "PASS" if ok else "FAIL", "pid", p.pid)
finally:
    p.kill()
sys.exit(0 if ok else 1)
