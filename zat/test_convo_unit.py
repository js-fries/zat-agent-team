"""單元測試：對話正本捕捉 + 回放（設計 A，2026-06-29）。

涵蓋 bus.log_convo/read_convo/convo_for 與 teamops._format_convo_replay/_compose_recovery_role。
不碰 zellij/claude，純資料層。用獨立 test session + 結束清理。
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bus
import teamops
import tempfile
import manifest as _manifest
import registry as _registry
# [claude code 2026-10-07] 沙箱化：原本 manifest/bus 走真實 ~/.claude（檔名只靠 pid），並行回歸（多個 Stop hook 同時盲跑
# 全套＋維修者手跑）在 Windows 撞 os.replace PermissionError [WinError 5]（demo zat main 收工被擋實錄）。
_SANDBOX = tempfile.mkdtemp(prefix="zat_convo_test_")
bus._BASE = _SANDBOX
_registry._BASE = _SANDBOX
_manifest._BASE = _SANDBOX
_manifest._MLOCK = os.path.join(_SANDBOX, ".zat_manifest.lock")
teamops._ROLE_BASE = _SANDBOX

SESS = f"__convotest_{os.getpid()}"
_fail = 0


def check(cond, msg):
    global _fail
    if cond:
        print(f"  [PASS] {msg}")
    else:
        _fail += 1
        print(f"  [FAIL] {msg}")


try:
    # 乾淨起點
    bus.clear(SESS)

    # 1. log_convo → read_convo round-trip
    bus.log_convo(SESS, "MAIN", "alpha", "請做時序收斂")
    time.sleep(0.01)
    bus.log_convo(SESS, "alpha", "MAIN", "收到，開始")
    time.sleep(0.01)
    bus.log_convo(SESS, "MAIN", "beta", "你寫 testbench")
    all_msgs = bus.read_convo(SESS)
    check(len(all_msgs) == 3, f"read_convo 取回 3 則（實得 {len(all_msgs)}）")
    check(all_msgs[0]["from"] == "MAIN" and all_msgs[0]["to"] == "alpha",
          "第一則 from/to 正確")
    check("ts" in all_msgs[0], "每則含 ts 時戳")

    # 2. convo_for 過濾 + 排序
    a_convo = bus.convo_for(SESS, "alpha")
    check(len(a_convo) == 2, f"alpha 視角 2 則（收到 1 + 說出 1，實得 {len(a_convo)}）")
    check(all(m["to"] == "alpha" or m["from"] == "alpha" for m in a_convo),
          "alpha 視角只含與 alpha 相關")
    check([m["body"] for m in a_convo] == ["請做時序收斂", "收到，開始"],
          "alpha 視角按時間排序")
    b_convo = bus.convo_for(SESS, "beta")
    check(len(b_convo) == 1 and b_convo[0]["body"] == "你寫 testbench",
          "beta 視角只 1 則")

    # 3. _format_convo_replay 視角措辭（from==name → 你 →；else → X → 你）
    txt, n = teamops._format_convo_replay("alpha", a_convo)
    check(n == 2, "replay 納入 2 則")
    check("MAIN → 你：請做時序收斂" in txt, "收到的訊息標『X → 你』")
    check("你 → MAIN：收到，開始" in txt, "自己說的標『你 → 對方』")

    # 4. 空對話不炸
    empty_txt, en = teamops._format_convo_replay("ghost", [])
    check(en == 0 and "無對話" in empty_txt, "空對話回放安全")

    # 5. cap 截斷標註（不靜默截斷）
    big = [{"from": "MAIN", "to": "alpha", "body": f"m{i}", "ts": i}
           for i in range(teamops._CONVO_REPLAY_CAP + 50)]
    btxt, bn = teamops._format_convo_replay("alpha", big)
    check(bn == teamops._CONVO_REPLAY_CAP, f"cap 限制納入 {teamops._CONVO_REPLAY_CAP} 則")
    check("省略" in btxt, "超量時明示省略（非靜默截斷）")
    check(f"m{teamops._CONVO_REPLAY_CAP + 49}" in btxt, "保留最新一則")
    check("m0" in btxt, "B5 condense：保留最早一則（任務起源不丟）")

    # 6. _compose_recovery_role 結構：含身分 + 防幻覺 + 對話
    role, rn = teamops._compose_recovery_role(
        "alpha", "NONCE1", "C:/work", "(no git)", "C:/work", a_convo)
    check("你是 alpha" in role, "recovery role 含身分")
    check("歷史對話僅供定位" in role and "勿重做舊指令" in role,
          "歷史不授權重做舊指令")
    check("ls" in role and "破壞性步驟之前" in role,
          "『先確認現場』限縮在改檔/破壞性步驟前（非每次必跑）")
    check("記憶已遺失" not in role and "記憶已喪失" not in role,
          "不再用『記憶已遺失』框架（避免觸發失憶/不信任行為）")
    check("請做時序收斂" in role, "對話內容確實嵌入")
    check(rn == 2, "回傳回放則數正確")

    # 7. compose_main_recovery：隊長接續上下文（簡報 + MAIN 對話回放 + 立即接續指令）
    import manifest
    msess = f"__mainrec_{os.getpid()}"
    try:
        manifest.ensure_team(msess, cwd="C:/work", bus_dir=bus._dir(msess))
        manifest.record_teammate(msess, "alpha", session_id="x", model="sonnet")
        manifest.record_teammate(msess, "beta", session_id="y", model="sonnet")
        bus.clear(msess)
        bus.log_convo(msess, "MAIN", "alpha", "你做時序收斂")
        bus.log_convo(msess, "alpha", "MAIN", "時序收斂已完成 80%")
        rec = teamops.compose_main_recovery(msess, "newsess-123")
        check("alpha" in rec and "beta" in rec, "隊長簡報含隊員名冊")
        check("你做時序收斂" in rec and "已完成 80%" in rec,
              "隊長對話回放含派工與隊員回報全文")
        check("你 → alpha：你做時序收斂" in rec, "MAIN 派工標『你 → 對方』")
        check("alpha → 你：時序收斂已完成 80%" in rec, "隊員回報標『X → 你』")
        check("resume" in rec and "newsess-123" in rec and "立即執行" in rec,
              "含對當前 session 的立即接續指令（自動化）")
    finally:
        bus.clear(msess)
        p = manifest.path(msess)
        if os.path.exists(p):
            os.unlink(p)

    # 8. _migrate_bus 目標已存在時仍合併 convo（2026-06-30 live bug 回歸）
    old_s = f"__migold_{os.getpid()}"
    new_s = f"__mignew_{os.getpid()}"
    try:
        bus.clear(old_s); bus.clear(new_s)
        bus.log_convo(old_s, "MAIN", "alpha", "舊對話:藍鯨專案", ts=100.0)
        bus.log_convo(old_s, "alpha", "MAIN", "舊回報:進行中", ts=101.0)
        # 模擬新 session 已先建 bus 目錄（MAIN/hook 造成）+ 有一則新訊息
        bus.log_convo(new_s, "MAIN", "beta", "新對話", ts=200.0)
        msg = teamops._migrate_bus(old_s, new_s)
        check("合併" in msg, f"目標存在時走合併路徑（訊息：{msg[:40]}）")
        merged = bus.read_convo(new_s)
        bodies = [m["body"] for m in merged]
        check("舊對話:藍鯨專案" in bodies and "舊回報:進行中" in bodies,
              "舊 convo 兩則已併入新夾（不再遺失→回放不為 0）")
        check("新對話" in bodies, "新夾原訊息保留")
        a_view = bus.convo_for(new_s, "alpha")
        check([m["body"] for m in a_view] == ["舊對話:藍鯨專案", "舊回報:進行中"],
              "alpha 視角依原 ts 正確排序（log_convo 保留原 ts）")
        # 冪等：再跑一次不應重複
        teamops._migrate_bus(old_s, new_s)
        check(len(bus.read_convo(new_s)) == 3, "重跑遷移去重（仍 3 則，不重複）")
    finally:
        bus.clear(old_s); bus.clear(new_s)

finally:
    bus.clear(SESS)

print()
if _fail:
    print(f"結果：{_fail} 項失敗 ❌")
    sys.exit(1)
print("全部通過 ✅")
