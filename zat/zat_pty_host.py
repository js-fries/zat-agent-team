"""zat_pty_host.py — window 後路 backend 的 ConPTY 宿主（Phase B3 完整 push，需 pywinpty）。

動機：純 Start-Process 視窗無法注入 → 閒置隊員收不到訊息。本宿主用 ConPTY 託管 claude，
擁有其 pty 輸入，背景執行緒持續輪詢該隊員的 bus 收件箱並把訊息注入 pty（＝即時 push，
連隊員乾淨停止後純閒置也能送達），等同 zellij 的 write_chars，補滿 B3 idle-after-stop 缺口。

用法：python zat_pty_host.py --agent <name> --session <S> -- <claude argv...>
- 本進程跑在 Start-Process 開的視窗裡：claude 輸出 relay 到本視窗 stdout（使用者看得到隊員）。
- 隊員自主（bus 驅動），故不轉發使用者 stdin（簡化、避免 raw-mode 複雜度）。
- claude 結束 → 本宿主結束（視窗關閉）。
"""
from __future__ import annotations

import os
import sys
import time
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bus  # noqa: E402

POLL_INTERVAL = 2.0


def _fmt_msg(m: dict) -> str:
    """與 teamops._fmt_msg 一致：附可直接執行的回覆指令，壓單行（換行=送出，避免切半）。"""
    from teamops import _fmt_msg as format_message
    return format_message({**m, "body": m.get("body", "")})


def _parse_args(argv):
    agent = session = None
    rest = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--agent":
            agent = argv[i + 1]; i += 2
        elif a == "--session":
            session = argv[i + 1]; i += 2
        elif a == "--":
            rest = argv[i + 1:]; break
        else:
            i += 1
    return agent, session, rest


def main():
    agent, session, claude_argv = _parse_args(sys.argv[1:])
    if not (agent and session and claude_argv):
        print("用法：zat_pty_host.py --agent X --session S -- <claude argv...>", file=sys.stderr)
        return 2

    from winpty import PtyProcess
    # ConPTY 託管 claude（給足夠視窗尺寸讓 TUI 正常）
    cols = int(os.environ.get("ZAT_PTY_COLS", "120"))
    rows = int(os.environ.get("ZAT_PTY_ROWS", "32"))
    proc = PtyProcess.spawn(claude_argv, dimensions=(rows, cols))

    stop = threading.Event()

    # 背景：持續輪詢 bus 收件箱 → 注入 pty（即時 push，含 idle）。
    def _poller():
        # 給 claude 數秒開機再開始注入，避免打斷啟動畫面。
        time.sleep(8)
        while not stop.is_set() and proc.isalive():
            try:
                msgs = bus.read_new(session, agent)
            except Exception:
                msgs = []
            for m in msgs:
                try:
                    proc.write(_fmt_msg(m) + "\r")
                    time.sleep(0.4)
                except Exception:
                    pass
            stop.wait(POLL_INTERVAL)

    t = threading.Thread(target=_poller, daemon=True)
    t.start()

    # 主執行緒：relay claude 輸出 → 本視窗 stdout（使用者可見隊員畫面）。
    try:
        while True:
            try:
                data = proc.read()      # 阻塞讀，EOF 拋例外
            except EOFError:
                break
            except Exception:
                break
            if not data:
                if not proc.isalive():
                    break
                continue
            try:
                sys.stdout.write(data)
                sys.stdout.flush()
            except Exception:
                pass
    finally:
        stop.set()
        try:
            if proc.isalive():
                proc.terminate(force=True)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
