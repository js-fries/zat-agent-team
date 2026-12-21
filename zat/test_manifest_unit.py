"""manifest.py 單元測試（階段 1：durable team manifest）。

跑：python test_manifest_unit.py
用臨時 HOME 隔離，不污染真實 ~/.claude。
"""
import os
import sys
import json
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _fresh_env():
    """把 manifest 的 _BASE 指到臨時目錄，回傳 manifest 模組（重載）。"""
    import importlib
    tmp = tempfile.mkdtemp(prefix="zat_test_")
    os.environ["HOME"] = tmp
    os.environ["USERPROFILE"] = tmp
    import manifest
    importlib.reload(manifest)
    return manifest, tmp


def run():
    m, tmp = _fresh_env()
    S = "test-session"
    passed = 0
    fail = []

    def check(cond, label):
        nonlocal passed
        if cond:
            passed += 1
        else:
            fail.append(label)

    # 1. 不存在時 load 回 skeleton
    d = m.load(S)
    check(d["status"] == "active" and d["teammates"] == {}, "skeleton load")

    # 2. ensure_team 首建 + 欄位
    m.ensure_team(S, cwd="/work", bus_dir="/bus", lead_session_id="LEAD-1")
    d = m.load(S)
    check(d["cwd"] == "/work" and d["bus_dir"] == "/bus"
          and d["lead_session_id"] == "LEAD-1", "ensure_team fields")
    check(os.path.exists(m.path(S)), "manifest file written")

    # 3. record_teammate 存 session_id + 重建上下文
    m.record_teammate(S, "alpha", session_id="UUID-A", model="sonnet",
                      cwd="/work", rolefile="/r/a.txt", mcp=True, pane_id="terminal_1")
    d = m.load(S)
    a = d["teammates"]["alpha"]
    check(a["session_id"] == "UUID-A" and a["model"] == "sonnet"
          and a["mcp"] is True and "created_at" in a, "record_teammate")

    # 4. 二次 record 部分更新（pane_id 變）不蓋掉 created_at
    ca = m.load(S)["teammates"]["alpha"]["created_at"]
    m.record_teammate(S, "alpha", pane_id="terminal_2")
    a2 = m.load(S)["teammates"]["alpha"]
    check(a2["pane_id"] == "terminal_2" and a2["session_id"] == "UUID-A"
          and a2["created_at"] == ca, "partial update keeps fields")

    # 5. remove_teammate
    m.record_teammate(S, "beta", session_id="UUID-B", model="sonnet")
    m.remove_teammate(S, "alpha")
    d = m.load(S)
    check("alpha" not in d["teammates"] and "beta" in d["teammates"], "remove_teammate")

    # 6. mark_closed 保留檔案、status=closed
    m.mark_closed(S)
    d = m.load(S)
    check(d["status"] == "closed" and os.path.exists(m.path(S)), "mark_closed keeps file")

    # 7. closed 後再 record → 視為新一代：status 回 active、舊隊員清空、epoch 變
    old_epoch = d["epoch"]
    import time as _t
    _t.sleep(1.1)  # epoch 用秒級 timestamp，確保不同
    m.record_teammate(S, "gamma", session_id="UUID-G", model="opus")
    d = m.load(S)
    check(d["status"] == "active" and list(d["teammates"]) == ["gamma"]
          and d["epoch"] != old_epoch, "reopen as new epoch")

    # 7b. set_title 對 closed manifest：復活成 active 但**保留隊員**（2026-07-09 資料遺失修）
    #     對比案例 7：record_teammate=新一代(清空)，但 set_title=metadata 操作(不清)。
    m.mark_closed(S)
    m.set_title(S, "續跑任務")
    d = m.load(S)
    check(d["status"] == "active" and list(d["teammates"]) == ["gamma"]
          and d["title"] == "續跑任務", "set_title(closed) 保留隊員、不清空")

    # 8. 壞檔（半寫/非 JSON）→ 唯讀 load() 回 skeleton 不崩（供 .get 型唯讀端降級）
    with open(m.path(S), "w", encoding="utf-8") as f:
        f.write("{ broken json")
    d = m.load(S)
    check(d["status"] == "active" and d["teammates"] == {}, "corrupt file -> skeleton (唯讀 load 寬容)")

    # 8b. 損毀檔上跑會 save 的 mutator → fail-closed raise ManifestCorrupt，絕不以空骨架覆寫
    #     （2026-07-20 雙顧問修：舊行為是靜默覆寫損毀檔＝會抹掉真實隊員名冊的 wipe bug）
    import glob as _g
    _raised = False
    try:
        m.ensure_team(S)
    except m.ManifestCorrupt:
        _raised = True
    check(_raised, "corrupt file + mutator -> raise ManifestCorrupt (fail-closed 不覆寫)")
    with open(m.path(S), encoding="utf-8") as f:
        check(f.read() == "{ broken json", "corrupt 原檔保留、未被空骨架覆寫")
    check(len(_g.glob(m.path(S) + ".corrupt.*")) >= 1, "corrupt 檔已備份為 .corrupt.<ts> 副本")

    # 9. atomic write 產出合法 JSON（用全新 session，非損毀檔）
    m.ensure_team("atomic-sess", cwd="/w")
    with open(m.path("atomic-sess"), encoding="utf-8") as f:
        json.load(f)  # 不丟例外即合法
    check(True, "valid json after save")

    # ── 階段 2：find_interrupted / rekey ──────────────────────────
    # 10. find_interrupted：active 且 session 已死 → 命中；session 還活 → 不中
    m.ensure_team("dead-sess", cwd="/w", bus_dir="/b")
    m.record_teammate("dead-sess", "alpha", session_id="U1", model="sonnet")
    m.ensure_team("live-sess", cwd="/w", bus_dir="/b")
    m.record_teammate("live-sess", "beta", session_id="U2", model="sonnet")
    cands = m.find_interrupted(live_sessions=["live-sess"], exclude=None)
    names = [c["session"] for c in cands]
    check("dead-sess" in names and "live-sess" not in names, "find_interrupted live filter")

    # 11. exclude 當前 session
    cands2 = m.find_interrupted(live_sessions=[], exclude="dead-sess")
    check("dead-sess" not in [c["session"] for c in cands2], "find_interrupted exclude")

    # 12. closed / 無隊員的不算中斷
    m.ensure_team("empty-sess", cwd="/w")  # 無隊員
    m.mark_closed("dead-sess")             # 已收尾
    cands3 = m.find_interrupted(live_sessions=[], exclude=None)
    s3 = [c["session"] for c in cands3]
    check("empty-sess" not in s3 and "dead-sess" not in s3, "find_interrupted skip closed/empty")

    # 13. rekey：搬到新 session，新鍵 active、舊鍵 closed
    m.ensure_team("old-k", cwd="/w", bus_dir="/b")
    m.record_teammate("old-k", "gamma", session_id="U3", model="opus")
    nd = m.rekey("old-k", "new-k")
    check(nd["session"] == "new-k" and nd["status"] == "active"
          and "gamma" in nd["teammates"], "rekey moves data")
    check(m.load("old-k")["status"] == "closed", "rekey closes old")
    check(m.load("new-k")["teammates"]["gamma"]["session_id"] == "U3", "rekey keeps session_id")

    # 14. dismiss → status=dismissed，find_interrupted 排除
    m.ensure_team("nag-sess", cwd="/w", bus_dir="/b")
    m.record_teammate("nag-sess", "d1", session_id="UD", model="sonnet")
    check(any(c["session"] == "nag-sess" for c in m.find_interrupted([], None)), "nag detected before dismiss")
    m.dismiss("nag-sess")
    check(m.load("nag-sess")["status"] == "dismissed", "dismiss sets status")
    check(not any(c["session"] == "nag-sess" for c in m.find_interrupted([], None)), "dismissed excluded")

    # 15. TTL：updated_at 很舊 → max_age_hours 過濾掉（但無 TTL 時仍出現）
    m.ensure_team("old-team", cwd="/w", bus_dir="/b")
    m.record_teammate("old-team", "o1", session_id="UO", model="sonnet")
    d = m.load("old-team")
    d["updated_at"] = 1  # 1970，極舊
    m.save("old-team", d)
    m.save("old-team", {**m.load("old-team"), "updated_at": 1})  # save 會覆寫 updated_at，再壓回
    # 直接寫檔確保 updated_at=1（save 會蓋成 now，故繞過用底層）
    import json as _j
    with open(m.path("old-team"), encoding="utf-8") as f:
        raw = _j.load(f)
    raw["updated_at"] = 1
    with open(m.path("old-team"), "w", encoding="utf-8") as f:
        _j.dump(raw, f)
    seen_no_ttl = any(c["session"] == "old-team" for c in m.find_interrupted([], None))
    seen_ttl = any(c["session"] == "old-team" for c in m.find_interrupted([], None, max_age_hours=72))
    check(seen_no_ttl and not seen_ttl, "TTL filters stale only when set")

    print(f"PASS {passed}/{passed + len(fail)}")
    if fail:
        print("FAIL:", fail)
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    run()
