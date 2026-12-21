import json, os, re, subprocess, sys
from pathlib import Path


def match(text, phrase):
    value=re.sub(r"\s+", "", text).rstrip("。！!")
    if value in ("CPLD自動模式","進入CPLD自動模式","進入自動模式"):
        return "on"
    if value.replace("+","＋") in ("進入CPLD自動模式＋隊長強制裁決","進入自動模式＋隊長強制裁決"):
        return "on-delegate"
    if value in ("退出CPLD自動模式","關閉CPLD自動模式","退出自動模式","關閉自動模式"):
        return "off"
    if value in ("隊長強制裁決","進入隊長強制裁決","進入隊長強制裁決模式"):
        return "delegate"
    if value in ("解除隊長強制裁決","退出隊長強制裁決","關閉隊長強制裁決","退出隊長強制裁決模式"):
        return "normal"
    for word,action in [("進入","on"),("退出","off"),("關閉","off")]:
        if any(value == word+l+phrase+r for l,r in [("",""),('"','"'),("「","」"),("“","”")]):
            return action


def resume_question(session, cwd, epoch):
    states=[]
    for p in (Path.home()/".claude/zat-auto").glob("*/profile.json"):
        try:
            cfg=json.loads(p.read_text(encoding="utf-8-sig"))
            if not cwd or Path(cfg["cwd"])!=Path(cwd):
                continue
            s=json.loads(p.with_name("state.json").read_text(encoding="utf8"))
            current=s.get("enabled") and s.get("team")==[session,epoch]
            states.append(p.parent.name+"="+("自動＋隊長強制裁決" if s.get("delegated") else "一般自動")
                          if current else p.parent.name+"=本次未啟用")
        except (OSError,KeyError,ValueError):
            continue
    status="、".join(states) or "此專案尚未完成設定，啟用前需先設定"
    return (f"[ZAT Resume] {status}。隊長請在恢復後第一則回覆主動問一次：本次要使用哪種模式？"
            "① 關閉 CPLD 自動模式（手動） ② 進入 CPLD 自動模式（自動接單交付，新問題可詢問）"
            " ③ 進入 CPLD 自動模式＋隊長強制裁決（只在環境故障確實無法測試時詢問）。"
            "請列出口令，未答維持現況。已開自動可單說「隊長強制裁決」或「解除隊長強制裁決」。")


def main():
    data=json.loads(sys.stdin.buffer.read())
    text=data.get("prompt","")
    if data.get("hook_event_name")!="UserPromptSubmit" or len(text)>80 or not any(k in text for k in ("自動模式","強制裁決")):
        return
    sess=os.getenv("ZELLIJ_SESSION_NAME") or os.getenv("ZAT_SESSION")
    if sess and os.getenv("CLAUDE_ZAT_AGENT")!="MAIN":
        return
    hits=[]
    local=[]
    for p in (Path.home()/".claude/zat-auto").glob("*/profile.json"):
        cfg=json.loads(p.read_text(encoding="utf-8-sig"))
        action=match(text,cfg.get("phrase","CPLD自動模式"))
        if action in ("delegate","normal"):
            state=p.with_name("state.json")
            if not state.exists() or not json.loads(state.read_text(encoding="utf8")).get("enabled"):
                continue
        if action and Path(data.get("cwd",""))==Path(cfg["cwd"]):
            local.append((p.parent.name,action))
        if action and not sess:
            hits.append((p.parent.name,action))
    fallback=Path(data.get("cwd",""))==Path.home() and ("CPLD" in text or "自動模式" not in text)
    hits=local or (hits if fallback else [])
    if len(hits)!=1:
        return
    name,action=hits[0]
    args=[sys.executable,"-X","utf8",str(Path(__file__).with_name("zat.py"))]
    if sess:
        args.extend(["--session",sess])
    r=subprocess.run(args+["auto",name,action],capture_output=True,timeout=23)
    info=f"ZAT auto {name} {action} exit={r.returncode}。請用 auto {name} status 核對，不要再次啟動。"
    print(json.dumps({"hookSpecificOutput":{"hookEventName":"UserPromptSubmit","additionalContext":info}}))


if __name__=="__main__":
    main()
