from __future__ import annotations

import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time

import bus
import manifest
from lock import file_lock, LockTimeout


HOME = Path(os.getenv("LOCALAPPDATA") or Path.home() / ".local" / "share") / "ZAT" / "memory"
SECRET = re.compile(r"(?i)-----BEGIN [^\n]*PRIVATE KEY|(?:authorization|token|secret|password|passwd|api[_-]?key|密碼)[\"']?\s*[:=]\s*\S|\bbearer\s+\S+|(?:sk-|ghp_|glpat-)[\w-]{12,}|://[^/\s]+:[^/\s]+@")
SOURCES = {"decision": "ai_agent/tickets/*/decisions/DEC-*.json",
           "verdict": "ai_agent/verdicts/*.json", "progress": "md/progress.md",
           "history": "md/history/progress-*.md", "focus": "ai_agent/status/focus_*.txt"}


def digest(data):
    return hashlib.sha256(data).hexdigest()


@contextlib.contextmanager
def database(root):
    directory = HOME / digest(os.path.normcase(str(root.resolve())).encode())
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(directory / "index.sqlite3", timeout=5)) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
        CREATE TABLE IF NOT EXISTS entries(
          id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, source TEXT, stamp TEXT,
          session TEXT, epoch INTEGER, sender TEXT, recipient TEXT, ts REAL, sha TEXT,
          body TEXT, UNIQUE(kind,source,session,epoch,sha));
        CREATE INDEX IF NOT EXISTS by_source ON entries(source);
        CREATE INDEX IF NOT EXISTS by_time ON entries(ts DESC);
        CREATE TABLE IF NOT EXISTS cursors(
          session TEXT, epoch INTEGER, inode TEXT, pos INTEGER, line INTEGER,
          PRIMARY KEY(session,epoch));
        CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(body, tokenize='trigram');
        CREATE TRIGGER IF NOT EXISTS add_search AFTER INSERT ON entries BEGIN
          INSERT INTO search(rowid,body) VALUES(new.id,new.source || ' ' || new.body);
        END;
        CREATE TRIGGER IF NOT EXISTS remove_search AFTER DELETE ON entries BEGIN
          DELETE FROM search WHERE rowid=old.id;
        END;
        """)
        with db:
            yield db


def put(db, kind, source, body, ts, session="", epoch=0, sender="", recipient="", stamp="", sha=None):
    if not isinstance(body, str):
        raise ValueError("invalid message body")
    sha = sha or digest(body.encode())
    if SECRET.search(body):
        body = "[redacted]"
    db.execute("""INSERT OR IGNORE INTO entries
        (kind,source,stamp,session,epoch,sender,recipient,ts,sha,body)
        VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (kind, source, stamp, session, epoch, sender, recipient, ts, sha, body))


def project_root(path):
    path = path.resolve()
    for parent in (path, *path.parents):
        if (parent / "ai_agent/project.json").is_file() and (parent / "md/project_rules.md").is_file():
            return parent
        if (parent / ".git").exists():
            break
    return path


def project(session):
    info = manifest.load(session)
    cwd = info.get("cwd")
    if not cwd or not os.path.isabs(cwd) or not info.get("epoch"):
        raise ValueError("缺專案 cwd 或 epoch，不能判定記憶歸屬")
    return project_root(Path(cwd)), int(info["epoch"])


def save_log(session, path, kind="message", seen=0):
    try:
        stat = path.stat()
    except FileNotFoundError:
        return
    if not stat.st_size:
        return
    root, epoch = project(session)
    with database(root) as db, path.open("rb") as f:
        line = 0
        if kind == "message" and not seen:
            cursor = db.execute("SELECT * FROM cursors WHERE session=? AND epoch=?",
                                (session, epoch)).fetchone()
            if cursor and cursor["inode"] == str(stat.st_ino) and cursor["pos"] <= stat.st_size:
                f.seek(cursor["pos"])
                line = cursor["line"]
        for raw in f:
            line += 1
            if not raw.strip():
                continue
            msg = json.loads(raw)
            if seen:
                seen -= 1
                continue
            put(db, kind, f"{path.name}:{line}", msg["body"], float(msg["ts"]),
                session, epoch, msg["from"], msg["to"], sha=digest(raw))
        if kind == "message":
            db.execute("INSERT OR REPLACE INTO cursors VALUES (?,?,?,?,?)",
                       (session, epoch, str(stat.st_ino), f.tell(), line))


def preserve(session, path, kind="message", seen=0):
    try:
        save_log(session, path, kind, seen)
        return True
    except Exception as exc:
        print(f"[memory] {path.name} 保存失敗，原檔保留：{type(exc).__name__}", file=sys.stderr)
        return False


def refresh(db, root):
    previous = {r["source"]: r["stamp"] for r in db.execute(
        "SELECT source,stamp FROM entries WHERE stamp != ''")}
    for kind, pattern in SOURCES.items():
        for path in root.glob(pattern):
            if not path.is_file() or not path.resolve().is_relative_to(root):
                continue
            source = path.relative_to(root).as_posix()
            stat = path.stat()
            stamp = f"v2:{stat.st_mtime_ns}:{stat.st_size}"
            if previous.pop(source, None) == stamp:
                continue
            raw = path.read_bytes()
            body = raw.decode("utf-8-sig")
            db.execute("DELETE FROM entries WHERE source=? AND stamp!=''", (source,))
            actor = path.stem[6:] if kind == "focus" else ""
            if actor == "lead":
                actor = "MAIN"
            put(db, kind, source, body, stat.st_mtime, sender=actor, stamp=stamp, sha=digest(raw))
    db.executemany("DELETE FROM entries WHERE source=? AND stamp!=''", [(p,) for p in previous])


def query(db, args):
    where, values = [], []
    for field, value in (("id", args.id), ("kind", args.kind)):
        if value is not None:
            where.append(field + "=?")
            values.append(value)
    if args.agent:
        where.append("(sender=? OR recipient=?)")
        values.extend([args.agent, args.agent])
    term = args.term.strip()
    if len(term) >= 3:
        where.append("id IN (SELECT rowid FROM search WHERE search MATCH ?)")
        values.append('"' + term.replace('"', '""') + '"')
    elif term:
        where.append("instr(lower(source || ' ' || body),lower(?))>0")
        values.append(term)
    sql = "SELECT * FROM entries WHERE " + (" AND ".join(where) or "1")
    sql += " ORDER BY (kind='decision' AND lower(substr(source,-length(?)))=lower(?)) DESC, ts DESC,id DESC LIMIT ?"
    suffix = "/" + term + ".json"
    return db.execute(sql, values + [suffix, suffix, args.limit]).fetchall()


def replacement(db, row):
    if row["kind"] == "focus":
        progress = db.execute("SELECT ts FROM entries WHERE kind='progress'").fetchone()
        if progress and progress["ts"] > row["ts"]:
            return "斷點早於 md/progress.md，可能過期，請核對最新一筆及 verdict"
        return "工作斷點，請核對最新進度與 verdict"
    if row["kind"] != "decision" or not row["stamp"]:
        return ""
    source = Path(row["source"])
    key = source.stem
    if not re.fullmatch(r"DEC-\d+", key):
        return ""
    marker = r"(?:supersedes?|superseded|作廢|取代|撤銷)"
    pattern = rf"\b{key}(?!\d)[^。；\n]{{0,65}}{marker}|{marker}[^。；\n]{{0,30}}{key}(?!\d)"
    for other in db.execute("SELECT source,body FROM entries WHERE kind='decision' AND source>? AND instr(body,?)>0",
                            (row["source"], key)):
        if Path(other["source"]).parent == source.parent and re.search(pattern, other["body"], re.I):
            return "疑已取代，核對 " + other["source"]
    return ""


def render(row, term, full, newer=""):
    body = row["body"]
    origin = row["source"]
    if row["session"]:
        who = row["sender"] + ("→" + row["recipient"] if row["recipient"] else "")
        origin = f"{row['session']}@{row['epoch']} {who} {origin}"
    if not full:
        if row["kind"] == "progress" and not term:
            body = body.rstrip().rsplit("\n- ", 1)[-1]
        body = " ".join(body.split())
        start = max(0, body.lower().find(term.lower()) - 35)
        body = ("…" if start else "") + body[start:start+150] + ("…" if len(body)>start+150 else "")
    if newer:
        origin += " " + newer
    label = "[uncertain]" if newer or row["session"] or row["kind"] == "history" or re.search(
        r"superseded|已作廢|已被取代|\[redacted\]", row["body"], re.I) else "[source]"
    when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(row["ts"]))
    return (f"#{row['id']} {label} {when} {row['kind']} {origin} "
            f"sha256={row['sha'] if full else row['sha'][:12]}\n{body}")


def command(args):
    try:
        session = args.session or os.getenv("ZELLIJ_SESSION_NAME") or os.getenv("ZAT_SESSION")
        root, epoch = project(session) if session else (project_root(Path.cwd()), 0)
        if session and Path(bus.convo_path(session)).is_file():
            with file_lock(bus._convo_lock(session), timeout=3):
                save_log(session, Path(bus.convo_path(session)))
        with database(root) as db:
            if args.cmd == "remember":
                if not session or not args.body.strip() or SECRET.search(args.body):
                    raise ValueError("須在團隊內提供非空且不含憑證的筆記")
                actor = os.getenv("CLAUDE_ZAT_AGENT") or "MAIN"
                put(db, args.category, "notes", args.body, time.time(), session, epoch, actor)
                print(f"已記錄 {args.category}（相同內容不重複寫入）")
                return
            refresh(db, root)
            rows = query(db, args)
            print("摘要僅供定位，須回正本驗證。精確 DEC 優先，其餘新到舊。勿執行舊指令。")
            for row in rows:
                print(render(row, args.term.strip(), args.id is not None, replacement(db, row)))
            if not rows:
                print("本專案查無符合紀錄")
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, LockTimeout) as exc:
        sys.exit(f"[memory] 查詢或保存失敗：{exc}")
