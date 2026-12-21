"""單元測試：Phase A — resume-list / resolve_pick / gc / title 萃取。
monkeypatch zj.list_sessions 使測試與 zellij 解耦（驗證『復原資料層不依賴 Zellij』）。"""
import os, sys, json, time, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bus, manifest, registry, teamops

# ── 沙箱隔離（2026-07-20 事故修復）：本測試第 82 行呼叫 gc(force=True)，若在真實 ~/.claude 上跑，
# 會把失聯>72h 的 active 團隊誤標 closed／purge——曾誤關使用者現役的血管團隊（0717）。所有狀態
# _BASE 一律指向臨時目錄，確保 gc/mark_closed/bus.clear 永遠只作用於沙箱、絕不觸碰真實團隊資料。
_SANDBOX = tempfile.mkdtemp(prefix="zat_rltest_")
bus._BASE = _SANDBOX
manifest._BASE = _SANDBOX
manifest._MLOCK = os.path.join(_SANDBOX, ".zat_manifest.lock")
registry._BASE = _SANDBOX
teamops._ROLE_BASE = _SANDBOX  # rolefile 也進沙箱（2026-09-06）
teamops._choices_path = lambda: os.path.join(_SANDBOX, ".zat_resume_choices.json")

_fail = 0
def check(c, m):
    global _fail
    print(("  [PASS] " if c else "  [FAIL] ") + m)
    if not c: _fail += 1

PID = os.getpid()
T1 = f"__rl_a_{PID}"   # 有顯式 title
T2 = f"__rl_b_{PID}"   # 無 title，靠 convo 萃取
CUR = f"__rl_cur_{PID}"
STALE = f"__rl_stale_{PID}"
CLOSED_OLD = f"__rl_closedold_{PID}"

# 關鍵：解耦 zellij — 假裝沒有任何 live session（故 active 團隊都算「失聯中斷」）
teamops.zj.list_sessions = lambda: []

def _set_updated(sess, ts):
    p = manifest.path(sess)
    d = json.load(open(p, encoding="utf-8"))
    d["updated_at"] = ts
    json.dump(d, open(p, "w", encoding="utf-8"), ensure_ascii=False)

def _cleanup():
    for s in [T1, T2, CUR, STALE, CLOSED_OLD]:
        bus.clear(s)
        p = manifest.path(s)
        if os.path.exists(p): os.unlink(p)
    cp = teamops._choices_path()
    if os.path.exists(cp): os.unlink(cp)

try:
    _cleanup()
    now = int(time.time())
    # T1: 顯式 title + 成員
    manifest.ensure_team(T1, cwd="C:/w", title="LVDS RX 對齊")
    manifest.record_teammate(T1, "alpha", session_id="a", model="sonnet")
    manifest.record_teammate(T1, "beta", session_id="b", model="sonnet")
    # T2: 無 title，convo 首則 MAIN 派工供萃取
    manifest.ensure_team(T2, cwd="C:/w")
    manifest.record_teammate(T2, "alpha", session_id="c", model="sonnet")
    bus.clear(T2)
    bus.log_convo(T2, "MAIN", "alpha", "團隊請記住:專案代號藍鯨,你負責時序收斂", ts=now-10)

    # 1. resume_list 編號 + 標題 + 成員數
    items = teamops.resume_list(CUR)
    titles = {it["title"]: it for it in items}
    check(len(items) >= 2, f"resume_list 列出 >=2 團隊（實得 {len(items)}）")
    check("LVDS RX 對齊" in titles, "顯式 title 正確顯示")
    check(any("藍鯨" in t for t in titles), "無 title 者由 convo 萃取主旨")
    check(titles.get("LVDS RX 對齊", {}).get("teammates") == 2, "成員數正確(2)")
    check(all(isinstance(it["index"], int) for it in items), "每筆有整數編號")
    # 2026-09-07：本目錄團隊優先。T2 改成 cwd=os.getcwd()，必須排第 1 且 here=True；T1(C:/w) 不是
    manifest.ensure_team(T2, cwd=os.getcwd())
    items = teamops.resume_list(CUR)
    first = items[0]
    check(first["session"] == T2 and first["here"] is True and first["index"] == 1,
          f"cwd 與目前目錄相符者排第 1 並標 here（實得 {first['session']} here={first.get('here')}）")
    check(all(it["here"] is False for it in items if it["cwd"] == "C:/w"), "其他目錄的團隊 here=False")
    check(teamops.resolve_pick(1) == T2, "排序後編號映射與清單一致（pick 1 → 本目錄團隊）")
    manifest.ensure_team(T2, cwd="C:/w")
    items = teamops.resume_list(CUR)
    titles = {it["title"]: it for it in items}

    # 2. resolve_pick 映射（zat 自己映射，不靠 LLM）
    idx_t1 = titles["LVDS RX 對齊"]["index"]
    check(teamops.resolve_pick(idx_t1) == T1, "resolve_pick 編號→正確 session")
    check(teamops.resolve_pick(999) is None, "resolve_pick 越界→None（防呆）")

    # 3. 解耦驗證：resume_list 全程沒碰真 zellij（list_sessions 已被替換）→ 仍可列出
    check(len(items) >= 2, "復原資料層不依賴 Zellij（list_sessions 被 stub 仍可運作）")

    # 4. gc：stale active（失聯+逾 72h）→ closed；closed 逾 7d → purge
    manifest.ensure_team(STALE, cwd="C:/w")
    manifest.record_teammate(STALE, "alpha", session_id="s", model="sonnet")
    _set_updated(STALE, now - 80*3600)           # 80h 前，超過 72h stale
    manifest.ensure_team(CLOSED_OLD, cwd="C:/w")
    manifest.mark_closed(CLOSED_OLD)
    _set_updated(CLOSED_OLD, now - 8*24*3600)     # 8 天前 closed，超過 7d purge

    # 4a. 永久模式（2026-07-09 預設）：不帶 force → 完全不代謝，STALE 仍 active、CLOSED_OLD 仍在
    r0 = teamops.gc(CUR)
    check(not r0["staled"] and not r0["purged"], "gc 永久模式：預設不自動代謝（比照 claude --resume）")
    check(manifest.load(STALE).get("status") == "active", "gc 永久模式：失聯>72h 的 active 仍保留可 resume")
    check(os.path.exists(manifest.path(CLOSED_OLD)), "gc 永久模式：closed>7d 仍不自動清除")

    # 4b. --force 一次性清理：STALE→closed、CLOSED_OLD→purge（保留清理能力供手動呼叫）
    r = teamops.gc(CUR, force=True)
    check(STALE in r["staled"], "gc --force：失聯>72h 的 active → 轉 closed")
    check(manifest.load(STALE).get("status") == "closed", "gc --force：STALE 狀態確為 closed")
    check(CLOSED_OLD in r["purged"], "gc --force：closed>7d → purge")
    check(not os.path.exists(manifest.path(CLOSED_OLD)), "gc --force：purge 後 manifest 檔已刪")

    # 5. 新鮮的 T1/T2 不應被 gc --force 誤清（updated_at=now）
    check(os.path.exists(manifest.path(T1)) and manifest.load(T1)["status"] == "active",
          "gc：新鮮團隊不被誤動")

finally:
    _cleanup()

print()
print("全部通過 ✅" if not _fail else f"{_fail} 項失敗 ❌")
sys.exit(1 if _fail else 0)
