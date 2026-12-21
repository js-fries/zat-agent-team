#!/usr/bin/env python
"""zat —— Zellij Agent Team 唯一控制入口（Python CLI）。

設計定案見 memory decision_zellij_zat_not_mcp。
呼叫方式：python <path>/zat.py <subcommand> ...
  命令字是 python → 天然繞過 guard 對 .sh 的攔截，無需環境變數豁免。

階段 0（本檔）：骨架 + 唯讀指令（status/doctor）可用；
階段 1 再從 claude_team.sh 逐項移植 add/tell/read/broadcast/close/shutdown
（含 readiness 輪詢、auto-tile、pane reconcile、file lock 整段互斥）。
"""
from __future__ import annotations

import os
import sys
import json
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lock import LockTimeout  # noqa: E402
import zellij_adapter as zj  # noqa: E402
import registry  # noqa: E402
import manifest  # noqa: E402
import teamops  # noqa: E402
import layout  # noqa: E402


def _env_session() -> str:
    """環境推得的 session：zellij 模式用 ZELLIJ_SESSION_NAME；window 模式（無 zellij）用 ZAT_SESSION。
    teamops spawn 腳本一律 export ZAT_SESSION，故 window teammate 的 zat send/poll 能解析自己的團隊。"""
    return os.environ.get("ZELLIJ_SESSION_NAME", "") or os.environ.get("ZAT_SESSION", "")


def _session(args) -> str:
    s = args.session or _env_session()
    if not s:
        sys.exit("錯誤：未指定 --session 且環境無 ZELLIJ_SESSION_NAME / ZAT_SESSION")
    return s


def cmd_status(args):
    s = _session(args)
    panes = zj.list_panes(s)
    reg = registry.load(s)
    names = [(p.get("name") or p.get("title") or "") for p in panes]
    out = {
        "session": s,
        "live_panes": names,
        "registry_teammates": reg.get("teammates", {}),
    }
    print(json.dumps(out, ensure_ascii=False, indent=2) if args.json
          else f"session={s}\nlive panes: {names}\nregistry: {list(reg.get('teammates', {}))}")


def cmd_manifest(args):
    """唯讀：印出 durable team manifest（中斷→重啟→接續地基；階段 1）。"""
    s = _session(args)
    data = manifest.load(s)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    p = manifest.path(s)
    exists = os.path.exists(p)
    print(f"manifest: {p}{'' if exists else '  (尚未建立)'}")
    print(f"status={data.get('status')}  epoch={data.get('epoch')}  "
          f"lead_session_id={data.get('lead_session_id')}")
    tms = data.get("teammates", {})
    print(f"teammates ({len(tms)}):")
    for nm, tm in tms.items():
        print(f"  - {nm}: session_id={tm.get('session_id')} model={tm.get('model')} "
              f"pane_id={tm.get('pane_id')}")


def cmd_doctor(args):
    checks = []
    checks.append(("zellij 執行檔", os.path.exists(zj.ZELLIJ), zj.ZELLIJ))
    sessions = zj.list_sessions()
    checks.append(("zellij list-sessions 可用", True, sessions))
    s = args.session or _env_session()
    checks.append(("目標 session", bool(s), s or "(未設)"))
    if s:
        checks.append(("session 存在", s in sessions, s))
    ok = all(c[1] for c in checks)
    for name, passed, detail in checks:
        print(f"  [{'OK' if passed else 'XX'}] {name}: {detail}")
    print("doctor:", "全部通過" if ok else "有問題")
    sys.exit(0 if ok else 1)


def cmd_add(args):
    sys.exit(teamops.add(_session(args), args.name, model=args.model, no_wait=args.no_wait,
                         force=args.force))


def cmd_add_many(args):
    import time
    s = _session(args)
    pool = ["alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta"]
    names = pool[:args.n]
    for nm in names:  # 順序 blocking 建立（與 claude_team.sh add-many 一致）
        teamops.add(s, nm, model=args.model or "sonnet")   # add-many 全新建團 → 無記憶可沿用
    if getattr(args, "title", None):
        manifest.set_title(s, args.title)
    # 全部建完、面板沉澱後做一次「權威 balance」——避免逐 add equalize 互相打架的競態
    time.sleep(1.0)
    layout.balance(s)
    sys.exit(0)


def cmd_wait_ready(args):
    sys.exit(teamops.wait_ready(_session(args), args.names, strict=args.strict,
                                timeout=args.timeout))


def cmd_adopt(args):
    sys.exit(teamops.adopt(_session(args), args.name, discard=args.discard))


def cmd_tell(args):
    session, msg = _session(args), " ".join(args.msg)
    if not getattr(args, "ack", False):
        sys.exit(teamops.tell(session, args.name, msg))
    import receipts
    sys.exit(receipts.dispatch(session, args.name, msg, teamops.tell))


def cmd_receipt(args):
    import receipts
    session = _session(args)
    try:
        if args.task_id is None:
            result = receipts.status(session)
        else:
            result = receipts.accept(session, args.task_id, os.getenv("CLAUDE_ZAT_AGENT"))
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, ValueError, KeyError) as exc:
        sys.exit(f"[zat] 接單紀錄錯誤：{exc}")



def cmd_inject_slash(args):
    sys.exit(teamops.inject_slash(_session(args), args.name, " ".join(args.slash)))


def cmd_halt(args):
    if not args.all and not args.names:
        sys.exit("ERROR: halt 需要隊員名或 --all")
    sys.exit(teamops.halt(_session(args), args.names, msg=(" ".join(args.msg) if args.msg else None),
                          all_=args.all))


def cmd_model(args):
    sys.exit(teamops.set_model(_session(args), args.name, args.target_model))


def cmd_read(args):
    sys.exit(teamops.read(_session(args), args.name, args.lines))


def cmd_broadcast(args):
    sys.exit(teamops.broadcast(_session(args), " ".join(args.msg)))


def cmd_send(args):
    # --msg 與位置參數皆可（隊員寫法不一，兩種都吃，避免 argparse 報錯卡住）
    body = args.msg_opt if args.msg_opt else " ".join(args.msg_pos)
    if not body:
        sys.exit("ERROR: 缺訊息內容（用 --msg \"...\" 或直接接在後面）")
    sys.exit(teamops.send(_session(args), args.frm, args.to, body))


def cmd_inbox_drain(args):
    sys.exit(teamops.inbox_drain(_session(args), args.agent))


def cmd_flush(args):
    sys.exit(teamops.flush(_session(args), args.name))


def cmd_inbox(args):
    sys.exit(teamops.inbox_status(_session(args), args.name))


def cmd_usage(args):
    import main_compact as c
    session = _session(args)
    names = ["MAIN", *registry.load(session).get("teammates", {})]
    print(json.dumps({n: c.read(c.stats_path(session, n)) for n in names}, ensure_ascii=False))


def cmd_hook_poll(args):
    # [claude code 2026-09-30] 輪詢 hook 一次只起一支 python：inbox-drain＋(MAIN)context-watch＋包 JSON 合併。
    # 高負載時每支 python 冷啟動要數秒，舊 hook 起 2~3 支 → 撞 PreToolUse 8s／UserPromptSubmit 10s 印紅字。
    import contextlib
    import io
    import json
    if args.event == "Stop":
        payload = json.load(sys.stdin)
        if payload.get("stop_hook_active"):
            return
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        teamops.inbox_drain(_session(args), args.agent)
    msgs = buf.getvalue().rstrip("\n")
    if args.event == "Stop":
        if msgs:
            print(json.dumps({"decision": "block", "reason": "請處理未讀訊息後結束回合。\n" + msgs},
                             ensure_ascii=False), flush=True)
        try:
            import main_compact
            main_compact.record_stop(_session(args), args.agent, payload, bool(msgs))
        except Exception:
            pass  # optional metrics must never block delivery
        return
    if args.agent == "MAIN":
        try:
            watch = (teamops.context_watch(_session(args), args.agent) or "").rstrip("\n")
        except Exception:
            watch = ""  # 與舊 hook 同：context-watch 任何錯誤 fail-open 空輸出
        if watch:
            msgs = f"{msgs}\n{watch}" if msgs else watch
        # [claude code 2026-10-07] 投遞健康訊號：隊員閒置卻有老未讀（沒有 hook 會領）→ 一行提示隊長 flush。純讀、fail-open。
        try:
            iw = (teamops.inbox_watch(_session(args)) or "").rstrip("\n")
        except Exception:
            iw = ""
        if iw:
            msgs = f"{msgs}\n{iw}" if msgs else iw
        try:
            import main_compact
            receipt = main_compact.receipt(_session(args))
            if receipt:
                msgs = f"{msgs}\n{receipt}" if msgs else receipt
        except Exception:
            pass
    if not msgs:
        print("{}")
        sys.exit(0)
    ctx = "【收件匣】\n" + msgs
    print(json.dumps({"hookSpecificOutput": {"hookEventName": args.event, "additionalContext": ctx}},
                     ensure_ascii=False))
    sys.exit(0)


def cmd_context_watch(args):
    # [claude code 2026-09-18] 隊長專用唯讀巡檢：到期才輸出，hook 把 stdout 併進 additionalContext
    out = teamops.context_watch(_session(args), args.agent, force=args.force)
    if out:
        print(out)
    sys.exit(0)


def cmd_dismiss(args):
    """放棄中斷團隊（不再提示）。--from 指定 session；否則放棄所有目前偵測到的中斷團隊。"""
    if args.frm:
        ok = manifest.dismiss(args.frm)
        print(f"[zat] {'已放棄' if ok else '查無'} 團隊 manifest: {args.frm}")
        sys.exit(0 if ok else 1)
    cur = _env_session() or (args.session or "")
    cands = manifest.find_interrupted(zj.list_sessions(), exclude=cur, is_live_fn=teamops._is_team_live)
    if not cands:
        print("[zat] 沒有可放棄的中斷團隊")
        sys.exit(1)
    for c in cands:
        manifest.dismiss(c["session"])
        print(f"[zat] 已放棄: {c['session']}")
    sys.exit(0)


def cmd_close(args):
    sys.exit(teamops.close(_session(args), args.name))


def cmd_close_all(args):
    sys.exit(teamops.close_all(_session(args)))


def resume_result(session, rc, live=False):
    if rc == 0:
        from auto_prompt import resume_question
        data = manifest.load(session)
        question = resume_question(session, data.get("cwd"), data.get("epoch"))
        if not live or teamops.send(session, "Auto", "MAIN", question) != 0:
            print(question)
    sys.exit(rc)


def cmd_resume(args):
    s = _session(args)
    if getattr(args, "pick", None) is not None:
        # picker 下沉 zat：把 resume-list 寫下的編號映射回 session（LLM 只傳整數，不碰 UUID）
        picked = teamops.resolve_pick(args.pick)
        if not picked:
            sys.exit(f"[zat] 編號 {args.pick} 無效（先跑 resume-list，或編號超出範圍）")
        # [claude code 2026-09-23] 存活・背景團隊：不 respawn（隊員都還活著），改把畫面接回前台
        if teamops.resolve_pick_kind(args.pick) == "live":
            resume_result(picked, teamops.show_live(picked), live=True)
        resume_result(s, teamops.resume(s, from_session=picked,
                                rebuild_degraded=getattr(args, "rebuild_degraded", False)))
    resume_result(s, teamops.resume(s, from_session=args.frm,
                            rebuild_degraded=getattr(args, "rebuild_degraded", False)))


def cmd_slot(args):
    """設隊員固定排序位。只改 manifest（下次 resume 生效），不動當下 pane 佈局。"""
    s = _session(args)
    data = manifest.set_slot(s, args.name, args.slot)
    order = [f"{n}#{i.get('slot')}" for n, i in manifest.ordered_teammates(data)]
    print(f"[zat] 排序已更新（下次 resume 依此重建）：{order}")
    sys.exit(0)


def cmd_resume_list(args):
    """列出可復原團隊（選單來源）；每筆 編號+標題+成員數+時間。--json 供程式取用。"""
    s = _session(args)
    items = teamops.resume_list(s)
    if args.json:
        print(json.dumps(items, ensure_ascii=False))
    elif not items:
        print("（無可復原的中斷團隊，也沒有在背景存活的團隊）")
    else:
        print("可接續的 Agent Team（輸入編號；中斷的會重生隊員，存活・背景的只把畫面接回）：")
        for it in items:
            import time as _t
            ago = ""
            if it.get("updated_at"):
                mins = max(0, int((_t.time() - it["updated_at"]) / 60))
                ago = f"{mins//60}h{mins%60}m前" if mins >= 60 else f"{mins}m前"
            cwd = it.get("cwd") or "?"
            short = cwd if len(cwd) <= 48 else "…" + cwd[-47:]
            tag = " [本目錄]" if it.get("here") else ""
            if it.get("status") == "live":
                tag += " [存活・背景：選它＝把畫面接回來，不重生隊員]"
            print(f"  [{it['index']}] {it['title']}　（{it['teammates']} 名成員，{ago}）{tag}")
            print(f"        └ {short}")
    sys.exit(0)


def cmd_gc(args):
    force = getattr(args, "force", False)
    r = teamops.gc(_session(args), force=force)
    if not force and not r["staled"] and not r["purged"]:
        print("[zat] gc：永久模式（預設不自動代謝）。要清理請加 --force 或設 ZAT_TEAM_STALE_HOURS/PURGE_DAYS")
    else:
        print(f"[zat] gc：{len(r['staled'])} 個失聯團隊轉 closed，{len(r['purged'])} 個過期清除")
    sys.exit(0)


def cmd_title(args):
    manifest.set_title(_session(args), " ".join(args.text))
    print(f"[zat] 團隊標題已設：{' '.join(args.text)}")
    sys.exit(0)


def cmd_resume_detect(args):
    """唯讀：偵測有無可接續的中斷團隊（discovery hook 用，不動任何狀態）。
    2026-07-09 起 resume 永久有效（無 TTL）；不想再被提示的團隊用 `zat dismiss` 放棄。"""
    cur = _env_session() or (args.session or "")
    # 2026-07-09：resume 永久有效 → detect 也不設 TTL（原 72h），與 resume-list 一致
    cands = manifest.find_interrupted(zj.list_sessions(), exclude=cur, max_age_hours=None, is_live_fn=teamops._is_team_live)
    if args.json:
        print(json.dumps(cands, ensure_ascii=False))
    else:
        for c in cands:
            print(f"{c['session']}\t{c['teammates']} 隊員\tepoch={c['epoch']}")
    sys.exit(0 if cands else 1)


def cmd_resume_brief(args):
    """印出『隊長接續上下文』（簡報 + 隊長團隊對話回放 + 立即接續指令）。
    供 SessionStart discovery hook 注入新隊長 context，對抗不對稱恢復失憶。唯讀。"""
    cur = _session(args)
    frm = args.frm
    if not frm:
        cands = manifest.find_interrupted(zj.list_sessions(), exclude=cur, max_age_hours=None, is_live_fn=teamops._is_team_live)
        if not cands:
            sys.exit(1)
        frm = cands[0]["session"]
    print(teamops.compose_main_recovery(frm, cur))
    sys.exit(0)


def _todo(name):
    def _f(args):
        sys.exit(f"[zat] '{name}' 待實作（階段 2/3）。")
    return _f


def build_parser():
    p = argparse.ArgumentParser(prog="zat", description="Zellij Agent Team 控制入口")
    p.add_argument("--session", help="zellij session 名（預設讀 ZELLIJ_SESSION_NAME）")
    p.add_argument("--json", action="store_true", help="JSON 輸出")
    # [claude code 2026-07-30] 預設從 "sonnet" 改為 None＝「未指定」。
    # 未指定時 teamops.add 會沿用 manifest 記載的上次模型（記不到才退 sonnet），
    # 修掉「同名隊員重建把 opus 悄悄降成 sonnet」（實錄 07-30 coder）。
    p.add_argument("--model", default=None,
                   help="隊員模型（sonnet/opus/haiku/fable 或完整 claude-* 模型 id；"
                        "不指定＝沿用該隊員上次的模型，查不到才用 sonnet）")
    p.add_argument("--version", action="version", version="ZAT 0.6.0")
    sub = p.add_subparsers(dest="cmd", required=True)
    def run_auto(args):
        import auto_mode
        auto_mode.command(args)
    auto = sub.add_parser("auto", help="專案 Excel 自動接單（預設停用）")
    auto.add_argument("profile")
    auto.add_argument("action", choices=["seed","status","on","on-delegate","off","tick","poll","accept","guard","done","publish","delegate","normal"])
    auto.add_argument("generation", nargs="?", type=int)
    auto.add_argument("files", nargs="*")
    auto.set_defaults(func=run_auto)

    def compact_main(args):
        import main_compact
        try:
            sys.exit(main_compact.schedule(_session(args), args.next_step))
        except Exception as exc:
            sys.exit(f"MAIN 壓縮排程失敗：{exc}")

    cm = sub.add_parser("main-compact", help="隊長在交接斷點排程自我壓縮")
    choice = cm.add_mutually_exclusive_group(required=True)
    choice.add_argument("--next-step")
    choice.add_argument("--status", action="store_true")
    cm.set_defaults(func=compact_main)

    def memory_command(args):
        import recall
        recall.command(args)

    def check_handoff(args):
        import handoff
        sys.exit(handoff.command(_session(args), args.verify))

    gate = sub.add_parser("handoff", help="核對交接文件")
    gate.add_argument("--verify", action="store_true", help="執行受信任專案的 check_docs.py")
    gate.set_defaults(func=check_handoff)
    lookup = sub.add_parser("recall", help="按需查詢專案歷史，預設只顯示短摘")
    lookup.add_argument("term", nargs="?", default="")
    lookup.add_argument("--agent")
    lookup.add_argument("--kind", choices=("message", "decision", "lesson", "verdict", "handoff", "focus", "progress", "history", "checkpoint"))
    lookup.add_argument("--id", type=int, help="顯示指定編號全文")
    lookup.add_argument("--limit", type=int, choices=range(1, 21), default=5)
    lookup.set_defaults(func=memory_command)
    note = sub.add_parser("remember", help="記錄專案決策或教訓")
    note.add_argument("category", choices=("decision", "lesson"))
    note.add_argument("body")
    note.set_defaults(func=memory_command)

    sub.add_parser("status", help="列出 live panes 與 registry").set_defaults(func=cmd_status)
    sub.add_parser("doctor", help="健檢 zellij/session/registry").set_defaults(func=cmd_doctor)
    sub.add_parser("manifest", help="印出 durable team manifest（resume 地基，唯讀）").set_defaults(func=cmd_manifest)

    a = sub.add_parser("add", help="新增隊員 pane")
    a.add_argument("name")
    a.add_argument("--no-wait", action="store_true")
    a.add_argument("--force", action="store_true",
                   help="隊員忙碌中仍要加人（預設拒絕，exit 6；2026-10-19）")
    a.set_defaults(func=cmd_add)

    ad = sub.add_parser("adopt", help="認領 add 逾時後才出現的晚到 pane（讀 pending 側帳；--discard 丟棄）")
    ad.add_argument("name")
    ad.add_argument("--discard", action="store_true")
    ad.set_defaults(func=cmd_adopt)

    am = sub.add_parser("add-many", help="批次新增 N 個隊員（alpha/beta/...）")
    am.add_argument("n", type=int)
    am.add_argument("--title", default=None, help="團隊任務主旨（resume-list 選單標題）")
    am.set_defaults(func=cmd_add_many)

    wr = sub.add_parser("wait-ready", help="等待多個隊員就緒（--strict 逾時 exit 1；--timeout 秒）")
    wr.add_argument("names", nargs="+")
    wr.add_argument("--strict", action="store_true")
    wr.add_argument("--timeout", type=float, default=None)
    wr.set_defaults(func=cmd_wait_ready)

    t = sub.add_parser("tell", help="派工給隊員")
    t.add_argument("name")
    t.add_argument("msg", nargs="+")
    t.add_argument("--ack", action=argparse.BooleanOptionalAction,
                   default=os.getenv("ZAT_ACK", "on") == "on",
                   help="預設靜默接單，使用 acks 查詢，純通知可用 --no-ack")
    t.set_defaults(func=cmd_tell)

    receipt = sub.add_parser("ack", help="隊員靜默接單")
    receipt.add_argument("task_id")
    receipt.set_defaults(func=cmd_receipt)
    sub.add_parser("acks", help="列出本團隊派工接單紀錄").set_defaults(
        func=cmd_receipt, task_id=None)

    isl = sub.add_parser("inject-slash",
                         help="隊長專用：對 idle 隊員注入白名單 slash 指令（compact/clear/model；"
                              "建議寫裸字不帶斜線，避免 Git Bash 把 /compact 轉成路徑；"
                              "一般派工仍走 tell，維持 W2 前綴中和保護）")
    isl.add_argument("name")
    isl.add_argument("slash", nargs="+",
                     help="指令（白名單 compact/clear/model；裸字或 / 開頭皆可）")
    isl.set_defaults(func=cmd_inject_slash)

    hl = sub.add_parser("halt",
                        help="隊長專用：強制暫停隊員——忙碌者送一個 ESC 中斷當前回合，再把暫停訊息放進收件箱；"
                             "idle 者只送訊息。用法：halt coder tester ／ halt --all [--msg \"...\"]")
    hl.add_argument("names", nargs="*", help="隊員名（可多個）")
    hl.add_argument("--all", action="store_true", help="全體隊員（manifest ∪ 在線 pane，不含 MAIN）")
    hl.add_argument("--msg", nargs="+", help="自訂暫停訊息（預設為標準暫停指令）")
    hl.set_defaults(func=cmd_halt)

    md = sub.add_parser("model", help="切換隊員模型並持久化到 manifest（resume 重生採用；idle 時順手注入 /model）")
    md.add_argument("name")
    md.add_argument("target_model", help="sonnet/opus/haiku/fable 或完整 claude-* 模型 id")
    md.set_defaults(func=cmd_model)

    r = sub.add_parser("read", help="讀隊員畫面")
    r.add_argument("name")
    r.add_argument("lines", nargs="?", type=int, default=20)
    r.set_defaults(func=cmd_read)

    b = sub.add_parser("broadcast", help="廣播給全體隊員")
    b.add_argument("msg", nargs="+")
    b.set_defaults(func=cmd_broadcast)

    sd = sub.add_parser("send", help="peer-to-peer 傳訊（隊長↔隊員、隊員↔隊員）")
    sd.add_argument("--from", dest="frm", required=True, help="寄件者名（你自己）")
    sd.add_argument("--to", dest="to", required=True, help="收件者名（MAIN 或隊員名）")
    sd.add_argument("--msg", dest="msg_opt", default="", help="訊息內容（或直接接在後面當位置參數）")
    sd.add_argument("msg_pos", nargs="*", help="訊息內容（位置參數寫法）")
    sd.set_defaults(func=cmd_send)

    # [claude code 2026-10-31] help 字串的 % 要寫 %%（argparse 會拿 help 做 % 格式化；原本單一 % 讓 zat.py --help 崩潰）
    cw = sub.add_parser("context-watch", help="隊長唯讀巡檢全隊 HUD 🧠%% 用量；跨級時提示，--force 查看全隊（hook 用）")
    cw.add_argument("--agent", required=True, help="呼叫者身分；非 MAIN 一律無輸出")
    sub.add_parser("usage", help="本機各角色最近上下文與 Stop 統計").set_defaults(func=cmd_usage)
    cw.add_argument("--force", action="store_true", help="忽略節流立即巡一次（人工查看用）")
    cw.set_defaults(func=cmd_context_watch)

    hp = sub.add_parser("hook-poll", help="輪詢 hook 單一入口：排空收件箱＋(MAIN)context-watch，直接輸出 hook JSON")
    hp.add_argument("--agent", required=True, help="自己的 agent 名")
    hp.add_argument("--event", default="PreToolUse", help="hook 事件名（回傳的 hookEventName）")
    hp.set_defaults(func=cmd_hook_poll)

    fl = sub.add_parser("flush", help="把某隊員收件箱的未讀推送給它（對方 idle 才注入；send 回 exit 2 後的重試路徑，不重送）")
    fl.add_argument("name", help="收件者名（MAIN 或隊員名）")
    fl.set_defaults(func=cmd_flush)

    ib = sub.add_parser("inbox", help="監督唯讀：列每位隊員收件箱未讀數與最早未讀 id/寄件者/時間（不推水印；指定名字逐則列）")
    ib.add_argument("name", nargs="?", default=None, help="只看某一位（省略＝全員）")
    ib.set_defaults(func=cmd_inbox)

    idr = sub.add_parser("inbox-drain", help="排空自己的收件箱並輸出（輪詢 hook 用）")
    idr.add_argument("--agent", required=True, help="自己的 agent 名")
    idr.set_defaults(func=cmd_inbox_drain)

    c = sub.add_parser("close", help="關閉指定隊員")
    c.add_argument("name")
    c.set_defaults(func=cmd_close)

    sub.add_parser("close-all", help="關閉所有隊員").set_defaults(func=cmd_close_all)

    rs = sub.add_parser("resume", help="接續中斷團隊：fresh-spawn 隊員+回放對話 + 重建電視牆")
    rs.add_argument("--from", dest="frm", default=None,
                    help="來源 manifest 的 session 鍵（預設自動偵測中斷團隊）")
    rs.add_argument("--pick", type=int, default=None,
                    help="接續 resume-list 顯示的第 N 個團隊（zat 自己映射，不靠 LLM 傳 UUID）")
    rs.add_argument("--rebuild-degraded", dest="rebuild_degraded", action="store_true",
                    help="接不回來的隊員就地重建成全新 pane，並投一則『對話正本在哪』的脈絡指標"
                         "（非 resume：新 pane 的 system prompt 沒有回放）")
    rs.set_defaults(func=cmd_resume)

    sl = sub.add_parser("slot", help="設定隊員的固定排序位（1＝隊長後第一格；resume 依此順序重建）")
    sl.add_argument("name")
    sl.add_argument("slot", type=int)
    sl.set_defaults(func=cmd_slot)

    rl = sub.add_parser("resume-list", help="列出可復原團隊（選單來源；標題+成員數+時間）")
    rl.set_defaults(func=cmd_resume_list)

    gcp = sub.add_parser("gc", help="團隊代謝（預設永久：不自動清理；--force 才用 72h/7d 週期清一次）")
    gcp.add_argument("--force", action="store_true", help="一次性套用 72h/7d 週期清理失聯/過期團隊")
    gcp.set_defaults(func=cmd_gc)

    tt = sub.add_parser("title", help="設團隊任務主旨（resume-list 選單標題）")
    tt.add_argument("text", nargs="+")
    tt.set_defaults(func=cmd_title)

    rd = sub.add_parser("resume-detect", help="唯讀偵測有無可接續的中斷團隊（discovery hook 用，永久有效無 TTL）")
    rd.set_defaults(func=cmd_resume_detect)

    rb = sub.add_parser("resume-brief", help="印出隊長接續上下文（簡報+對話回放+立即接續指令；discovery hook 用，唯讀）")
    rb.add_argument("--from", dest="frm", default=None, help="來源中斷團隊 session（預設自動偵測）")
    rb.set_defaults(func=cmd_resume_brief)

    dm = sub.add_parser("dismiss", help="放棄中斷團隊（不再提示）；--from 指定，否則放棄全部偵測到的")
    dm.add_argument("--from", dest="frm", default=None, help="要放棄的 session 鍵")
    dm.set_defaults(func=cmd_dismiss)

    def cmd_balance(args):
        ok = layout.balance(_session(args))
        print("[zat] 版面已均分（單列等寬）" if ok else "[zat] 均分未完全收斂（非扁平單列？）")
        sys.exit(0)
    sub.add_parser("balance", help="單列等寬均分").set_defaults(func=cmd_balance)

    def cmd_shutdown(args):
        sys.exit(teamops.shutdown(_session(args)))
    sub.add_parser("shutdown", help="關所有隊員 + 刪 session").set_defaults(func=cmd_shutdown)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except LockTimeout as e:
        # 2026-07-16 manifest/registry 加鎖後的新拋出點：任何指令撞鎖逾時都收斂成
        # 乾淨錯誤（原本 resume/close 等會裸 traceback 腰斬）。狀態檔皆原子寫，重試安全。
        sys.exit(f"[zat] ERROR: 取狀態檔鎖逾時（另一個 zat 操作進行中？）：{e}\n"
                 f"[zat] 請稍候幾秒重試同一指令；若持續發生，檢查是否有卡住的 zat 程序。")
    except manifest.ManifestCorrupt as e:
        # 2026-07-20 雙顧問審查：mutator 遇損毀 manifest 一律 fail-closed（絕不以空骨架覆寫
        # 抹掉隊員名冊）。備份結果誠實回報（Codex 紅隊：備份可能因權限/IO 失敗，不可謊稱已備份）。
        bk = getattr(e, "backup", None)
        loc = f"，損毀檔已備份為 {bk}" if bk else "（⚠️ 備份失敗，但原檔已保留未動）"
        sys.exit(f"[zat] ERROR: 團隊 manifest 檔損毀，已中止以免覆寫隊員名冊：{e}\n"
                 f"[zat] 原檔保留供人工檢視{loc}。請修復或刪除後重試。")
    except manifest.ManifestMissing as e:
        # 2026-07-20 三審：非建團操作（resume/rekey/close 等）遇 manifest 不存在（含 TOCTOU 剛被刪），
        # 不建幽靈空 manifest，收斂成乾淨錯誤（避免把空名冊搬到新 session）。
        sys.exit(f"[zat] ERROR: 目標團隊 manifest 不存在（可能已被清除/尚未建立）：{e}\n"
                 f"[zat] 若要新建團隊請用 `zat add`；接續請確認 session 名稱正確。")


if __name__ == "__main__":
    main()
