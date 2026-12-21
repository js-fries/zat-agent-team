import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

import bus
import manifest
import teamops as t
from lock import file_lock


def stats_path(session, agent):
    return Path(t._ctxwatch_path(session)).with_suffix(f".{t._safe_session(agent)}.usage.json")


def record_stop(session, agent, payload, delivered):
    # Bounded local snapshot. Never persist conversation text or transcript paths.
    path = stats_path(session, agent)
    count = 0
    boundary = None
    tp = Path(payload.get("transcript_path") or "")
    if tp.stem == payload.get("session_id") and tp.is_file():
        with tp.open("rb") as f:
            f.seek(max(0, f.seek(0, 2) - 400000))
            for line in reversed(f.readlines()):
                if b'compact_boundary' not in line and b'"usage"' not in line:
                    continue
                try:
                    row = json.loads(line)
                    if row.get("type") == "system" and row.get("subtype") == "compact_boundary":
                        boundary = row.get("uuid") or row.get("timestamp")
                        break
                    if not count and row.get("type") == "assistant" and row["message"].get("model") != "<synthetic>":
                        u = row["message"]["usage"]
                        count = sum(u.get(k) or 0 for k in ("cache_read_input_tokens", "cache_creation_input_tokens", "input_tokens"))
                except (ValueError, KeyError, TypeError, AttributeError):
                    continue
    with file_lock(str(path) + ".lock", timeout=0.1):
        st = read(path)
        if boundary and boundary != st.get("boundary"):
            st["boundary"] = boundary
            st["compactions_seen"] = st.get("compactions_seen", 0) + 1
        st.update(ts=time.time(), context_tokens=count, stops=st.get("stops", 0) + 1,
                  inbox_continuations=st.get("inbox_continuations", 0) + int(delivered))
        save(path, st)


def recovery(session):
    job = read(location(session))
    if job.get("state") == "usage_dropped" and job.get("target") == identity(session):
        return job["id"]
    return None


def location(session):
    return Path(t._ctxwatch_path(session)).with_suffix(".compact.json")


def identity(session):
    if os.getenv("CLAUDE_ZAT_AGENT") != "MAIN" or os.getenv("ZELLIJ_SESSION_NAME") != session:
        raise ValueError("僅限本機 Zellij MAIN 自行排程")
    m = manifest.load(session)
    h = t._resolve_handle(session, "MAIN")
    if not h or h.backend != "zellij" or not m.get("epoch") or m.get("status") != "active":
        raise ValueError("無法核對現役 MAIN")
    return [m["epoch"], h.runtime_id]


def save(path, job):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(job, ensure_ascii=False), encoding="utf8")
    os.replace(tmp, path)


def read(path):
    return json.loads(path.read_text(encoding="utf8")) if path.exists() else {}


def receipt(session):
    path = location(session)
    if not path.exists():
        return ""
    with file_lock(str(path) + ".lock", timeout=0.2):
        job = read(path)
        if not job or job.get("reported") or job["state"] in ("scheduled", "waiting"):
            return ""
        if job["target"] != identity(session):
            return ""
        job["reported"] = True
        save(path, job)
        if job["state"] == "deferred":
            return (f"[main-compact] 已結束，未壓縮，原因 {job.get('reason','unknown')}。"
                    "不會自行重試。工作結束且斷點更新後重新排程，勿等待舊排程。")
        return (f"[main-compact] {job['state']} HUD {job.get('before','?')}→{job.get('after','?')}%。"
                f"前次斷點僅供核對，以最新指示為準：{job['step']}")


def schedule(session, step):
    path = location(session)
    with file_lock(str(path) + ".lock"):
        job = read(path)
        if step is None:
            print(json.dumps(job, ensure_ascii=False))
            return 0
        if not step.strip() or len(step) > 300 or not step.isprintable():
            raise ValueError("請提供 1–300 字單行斷點")
        target = identity(session)
        if job.get("target") == target and time.time() - job["ts"] < 600:
            raise ValueError("十分鐘內已有排程，請用 main-compact --status 核對")
        job = dict(id=uuid.uuid4().hex, target=target, ts=time.time(), step=step,
                   state="scheduled", traffic=traffic(session))
        save(path, job)
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        def launch(options):
            subprocess.Popen([sys.executable, str(Path(__file__).resolve()), session, job["id"]],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=options, start_new_session=os.name != "nt", close_fds=True)
        try:
            launch(flags | 0x01000000 if os.name == "nt" else flags)
        except PermissionError:
            launch(flags)
        print("已排程", job["id"], "請立即結束回合。用 main-compact --status 查證。")
        return 0


def traffic(session):
    path = Path(bus.convo_path(session))
    return path.stat().st_mtime_ns if path.exists() else 0


def attempt(session, job):
    be = t._be(session)
    stable = 0
    for _ in range(30):
        time.sleep(3)
        if time.time() - job["ts"] > 120 or identity(session) != job["target"]:
            return "expired"
        h = t._resolve_handle(session, "MAIN")
        if not h or h.runtime_id != job["target"][1]:
            job["reason"] = "pane_changed"
            return "deferred"
        if bus.unread_count(session, "MAIN"):
            job["reason"] = "unread"
            return "deferred"
        if traffic(session) != job["traffic"]:
            job["reason"] = "new_traffic"
            return "deferred"
        if be.get_state(h) != "idle":
            if stable:
                job["reason"] = "busy_again"
                return "deferred"
            continue
        screen = be.capture_output(h, n=12) or ""
        box, _ = be._find_box(screen)
        pct = t.parse_ctx_pct(screen)
        if box is None or box.strip() or pct is None or pct < 5:
            job["reason"] = ("no_prompt" if box is None else "input_pending" if box.strip()
                             else "no_hud" if pct is None else "low_usage")
            return "deferred"
        stable += 1
        if stable == 2:
            break
    else:
        return "timeout"
    if be.get_state(h) != "idle" or identity(session) != job["target"] or bus.unread_count(session, "MAIN") or traffic(session) != job["traffic"]:
        job["reason"] = "final_state_changed"
        return "deferred"
    box, _ = be._find_box(be.capture_output(h, n=12) or "")
    if box is None or box.strip():
        job["reason"] = "final_prompt_unsafe"
        return "deferred"
    if not be.inject(h, "/compact"):
        return "delivery_failed"
    job["before"] = pct
    for _ in range(60):
        time.sleep(5)
        if identity(session) != job["target"]:
            return "unconfirmed"
        after = t.parse_ctx_pct(be.capture_output(h, n=12))
        if after is not None and pct - after >= 5 and be.get_state(h) == "idle":
            job["after"] = after
            return "usage_dropped"
    return "unconfirmed"


def worker(session, token):
    path = location(session)
    with file_lock(str(path) + ".lock"):
        job = read(path)
        if job.get("id") != token or job.get("state") != "scheduled":
            return
        job["state"] = "waiting"
        save(path, job)
    try:
        job["state"] = attempt(session, job)
    except Exception as exc:
        job["state"] = "error:" + type(exc).__name__
    with file_lock(str(path) + ".lock"):
        if read(path).get("id") == token:
            save(path, job)


if __name__ == "__main__":
    worker(*sys.argv[1:])
