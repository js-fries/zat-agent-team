"""扁平 dump 單元測試（2026-10-01，live 投遞實錄）。

zellij 0.45.1（Windows）`dump-screen` 只在硬換行處輸出 \n，Claude Code TUI 的畫面幾乎整片黏成一行
（live 實錄 1042 字只有 3 個 \n；DEMO 的兩份 dump 同型）。所有逐行錨定的判讀（^旋轉符、整行 ❯、
「尾段之後的活動列」）在這種 dump 上全失效 → 訊息明明送出了仍判「卡框」→ 補按 3 次＋清框＋回 False
→ 留收件箱 → Stop hook 再餵一次（同一則被處理兩遍）。transcript 自 09-07 起累計 1069 次。
本檔三份畫面皆為真實 dump 原文，不是手寫模型。
跑：python test_flatdump_20261001_unit.py
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import zellij_adapter as zj
import backend

LIVE_SENT = '的是 zat hook 投遞路徑的測試訊息，  它說不需回覆也不需動作，我就忽略，不影響 r13。  r13 繼續進行，builder 還在階段一畫圖。下次巡看約  10:38，不派新任務。● Ran 12 stop hooks  ⎿ \xa0Stop hook error: 你還有未讀的隊友訊息  （在你即將閒置時送達）。請閱讀並視需要用  zat send 回覆，處理完再結束：  [隊友訊息] hookfixer → MAIN：[測試] zat  hook維修員 投遞路徑驗證（卡框修正 live  驗），不需回覆、不需任何動作，請忽略。\u3000  ｜\u3000【要回覆 hookfixer 必須執行此指令，  只在畫面打字對方收不到】：python  /c/Users/your-user/agent-team/zat/zat.py  send --from MAIN --to hookfixer --msg  "你的回覆"● 這則 hookfixer 測試訊息我已讀過，內容寫明不需回  覆，所以不處理。r13 照常進行，等下次巡看（約  10:38）。✻ Cooked for 12s · done 上午10:30──────────────────────────────────────────────────❯\xa0\n──────────────────────────────────────────────────  🤖 Sonnet 5.5  slp_b1_ai_test⚡medium🧠16%/1M…\n  ⏵⏵ bypass permissions on (shift+tab to cycle)\n'

DEMO_STUCK = '  我現在需要你決定一件事：你剛又下了「  全員暫停」，我不確定這是取消昨晚的續  工排程，還是只是再停一次。要不要現在  續工？  如果要續工，我剩下的只有收尾：確認  coder 的兩份附件、寫 progress.md  收工段落、統一 commit 五份  focus。大約幾分鐘，不涉及任何 RTL 或  模擬。如果之後還有要排程的事，我會用  ScheduleWakeup  設定，不再靠人發訊息叫醒。✻ Brewed for 1m 9s · done 上午9:29───────────────────────────────────────❯\xa0--to coder --msg "你的回覆"  [隊友訊息] spec_checker →  MAIN：spec_checker  STANDBY\u3000｜\u3000【要回覆 spec_checker  必須執行此指令，只在畫面打字對方收  不到】：python /c/Users/your-user/age  nt-team/zat/zat.py send --from MAIN  --to spec_checker --msg "你的回覆"\r\n───────────────────────────────────────  🤖 Sonnet 5.5  develop⚡medium🧠46…\r\n  ⏵⏵ bypass permissions on (shift+tab'

DEMO_AFTER_ENTER = '  --to coder --msg "你的回覆"  [隊友訊息] spec_checker →  MAIN：spec_checker  STANDBY\u3000｜\u3000【要回覆 spec_checker  必須執行此指令，只在畫面打字對方收不  到】：python /c/Users/your-user/agent-  team/zat/zat.py send --from MAIN  --to spec_checker --msg "你的回覆"  [隊友訊息] MAIN →  MAIN：【使用者原話】「好的  都收尾後暫停」——請把手上的收尾做完，  然後全隊暫停待命。（昨晚 19:00  那則「繼續」已由這則取代。）\u3000｜\u3000【  要回覆 MAIN 必須執行此指令，只在畫面  打字對方收不到】：python /c/Users/your-user/agent-team/zat/zat.py send  --from MAIN --to MAIN --msg  "你的回覆"✽ Polishing… (running UserPromptSubmit hooks… 1/13 ·3s)\r\n───────────────────────────────────────❯\xa0\r\n───────────────────────────────────────  🤖 Sonnet 5.5  develop⚡medium🧠46…\r\n  ⏵⏵ bypass permissions on (shift+tab'

LIVE_TEXT = ("[隊友訊息] hookfixer → MAIN：[測試] zat hook維修員 投遞路徑驗證（卡框修正 live 驗），"
             "不需回覆、不需任何動作，請忽略。　｜　【要回覆 hookfixer 必須執行此指令，只在畫面打字對方收不到】："
             "python /c/Users/your-user/agent-team/zat/zat.py send --from MAIN --to hookfixer --msg \"你的回覆\"")
STUCK_TEXT = ("[隊友訊息] spec_checker → MAIN：spec_checker STANDBY　｜　【要回覆 spec_checker 必須執行此指令，"
              "只在畫面打字對方收不到】：python /c/Users/your-user/agent-team/zat/zat.py send --from MAIN "
              "--to spec_checker --msg \"你的回覆\"")

passed, fail = 0, []


def check(cond, label):
    global passed
    if cond:
        passed += 1
    else:
        fail.append(label)


def _be():
    be = backend.ZellijBackend.__new__(backend.ZellijBackend)
    be.session = "t"
    return be


def _h():
    return backend.AgentHandle(agent_id="MAIN", runtime_id="terminal_1", backend="zellij", session_id="t")


def main():
    be = _be()
    h = _h()
    # ① live：訊息已送出（有 ❯ 回顯＋回覆＋空框 ───❯），不得判卡
    check(be._screen_pending(LIVE_SENT, LIVE_TEXT) is False, "live 已送出的扁平 dump → 不判卡框")
    # ② DEMO 09:34 卡框實錄：訊息還在 ───❯ 之後、框線之前 → 必須判卡
    check(be._screen_pending(DEMO_STUCK, STUCK_TEXT) is True, "DEMO 卡框扁平 dump → 判卡")
    # ③ DEMO 按 ENTER 後：框已空、狀態列「✽ Polishing… (running … hooks」→ 不判卡
    check(be._screen_pending(DEMO_AFTER_ENTER, STUCK_TEXT) is False, "DEMO ENTER 後空框 → 不判卡")
    # get_state：扁平 dump 下 ❯ 永遠在「最後 6 行」，舊法恆 idle；要看框上方的狀態列
    zj.dump_screen = lambda pid, session=None: LIVE_SENT
    check(be.get_state(h) == "idle", "live 空框＋done 狀態列 → idle")
    zj.dump_screen = lambda pid, session=None: DEMO_STUCK
    check(be.get_state(h) == "idle", "DEMO 卡框（框內有殘字、無忙碌列）→ idle（才會走即時推送而非收件箱）")
    zj.dump_screen = lambda pid, session=None: DEMO_AFTER_ENTER
    check(be.get_state(h) == "busy", "DEMO ENTER 後 running hooks 狀態列 → busy")
    # 正控制：扁平 dump、框上方緊貼旋轉符＋計時 → busy
    busy = LIVE_SENT.replace("✻ Cooked for 12s · done 上午10:30", "✻ Prestidigitating… (7s · ↓ 98 tokens)        Stop hook error occurred · ctrl+o to see")
    zj.dump_screen = lambda pid, session=None: busy
    check(be.get_state(h) == "busy", "扁平 dump 旋轉符＋(7s → busy")
    # 負控制：同一 dump 把狀態列換成 done → idle（確認不是任何 ✻ 都算忙）
    done = LIVE_SENT.replace("✻ Cooked for 12s · done 上午10:30", "✻ Cooked for 1m 9s · done 上午10:30")
    zj.dump_screen = lambda pid, session=None: done
    check(be.get_state(h) == "idle", "扁平 dump 旋轉符 done 列 → idle")
    # 負控制：同寄件者的另一則訊息殘留在框內，本則不在 → 不得因共同的回覆提示尾巴而判卡
    other = ("[隊友訊息] hookfixer → MAIN：另一則舊訊息　｜　【要回覆 hookfixer 必須執行此指令，只在畫面打字對方收不到】："
             "python /c/Users/your-user/agent-team/zat/zat.py send --from MAIN --to hookfixer --msg \"你的回覆\"")
    check(be._screen_pending(DEMO_STUCK, other) is False, "框內是別則訊息（同寄件者、同回覆尾巴）→ 不判本則卡框")
    # 回退：舊版無框線版面仍走逐行訊號
    zj.dump_screen = lambda pid, session=None: "some output\n❯ "
    check(be.get_state(h) == "idle", "無框線舊版面 ❯ 末行 → idle（回退逐行判讀）")
    print(f"{passed} passed, {len(fail)} failed")
    for f in fail:
        print("  FAIL:", f)
    sys.exit(1 if fail else 0)


if __name__ == "__main__":
    main()
