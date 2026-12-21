"""單元測試：Phase B5 — convo condense（確定性 head+tail，無 LLM 摘要幻覺）。"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import teamops

_fail = 0
def check(c, m):
    global _fail
    print(("  [PASS] " if c else "  [FAIL] ") + m)
    if not c: _fail += 1

try:
    CAP = teamops._CONVO_REPLAY_CAP
    HEAD = teamops._CONVO_REPLAY_HEAD

    # 1. ≤cap：全保留、無省略
    convo = [{"from": "MAIN", "to": "alpha", "body": f"m{i}"} for i in range(CAP)]
    kept, omitted, total = teamops._condense_convo(convo)
    check(len(kept) == CAP and omitted == 0 and total == CAP, "≤cap：全保留、omitted=0")

    # 2. >cap：head + tail，中段省略
    N = CAP + 50
    convo = [{"from": "MAIN", "to": "alpha", "body": f"msg{i}"} for i in range(N)]
    convo[0]["body"] = "任務起源:把模組改成C++"      # 最早 = 任務指派
    convo[-1]["body"] = "最新狀態:已完成80%"          # 最近 = 當前進度
    kept, omitted, total = teamops._condense_convo(convo)
    check(total == N, "total 正確")
    check(len(kept) == CAP, f"保留則數=cap（{len(kept)}=={CAP}）")
    check(omitted == N - CAP, f"省略則數={N-CAP}")
    bodies = [m["body"] for m in kept]
    check("任務起源:把模組改成C++" in bodies, "保留最早則（任務起源不丟）")
    check("最新狀態:已完成80%" in bodies, "保留最近則（最新狀態）")
    # head 段＝最早 HEAD 則
    check(bodies[:HEAD] == [m["body"] for m in convo[:HEAD]], f"head 段＝最早 {HEAD} 則")
    # tail 段＝最近 (cap-HEAD) 則
    check(bodies[HEAD:] == [m["body"] for m in convo[-(CAP-HEAD):]], "tail 段＝最近 (cap-head) 則")

    # 3. 格式化輸出：含省略註記 + 中段省略標記 + 任務起源 + 最新
    txt, n = teamops._format_convo_replay("alpha", convo)
    check("中段" in txt and "省略" in txt, "輸出含中段省略註記")
    check("任務起源:把模組改成C++" in txt, "輸出含任務起源")
    check("最新狀態:已完成80%" in txt, "輸出含最新狀態")
    check(n == CAP, f"回傳納入則數=cap（{n}）")

    # 4. 視角：from==name → 「你 →」；else → 「→ 你」
    convo2 = [{"from": "alpha", "to": "MAIN", "body": "我說的"},
              {"from": "MAIN", "to": "alpha", "body": "對方說的"}]
    txt2, _ = teamops._format_convo_replay("alpha", convo2)
    check("你 → MAIN：我說的" in txt2, "from==name → 你 →")
    check("MAIN → 你：對方說的" in txt2, "else → → 你")

    # 5. 空 convo
    txt3, n3 = teamops._format_convo_replay("alpha", [])
    check(n3 == 0 and "無對話" in txt3, "空 convo → 無對話紀錄")

except Exception:
    import traceback; traceback.print_exc()
    _fail += 1

print()
print("全部通過 ✅" if not _fail else f"{_fail} 項失敗 ❌")
sys.exit(1 if _fail else 0)
