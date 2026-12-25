"""Dispatch receipts. No inbox writes or wakeups."""
import json
import os
from pathlib import Path
import re
import shlex
import time
import uuid

import bus
from lock import file_lock


def _root(session):
    return Path(bus._dir(session)) / "receipts"


def _store(path, row):
    tmp = path.with_suffix(".tmp")
    try:
        with tmp.open("w", encoding="utf-8") as out:
            json.dump(row, out, ensure_ascii=False)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _zat_py_unix() -> str:
    """zat.py 的 POSIX 形路徑（供接單提示字串用）。
    環境變數 ZAT_ROOT 可覆寫；否則以本檔位置推導（本檔與 zat.py 同目錄）。"""
    env = os.environ.get("ZAT_ROOT", "").strip()
    if env:
        return env.replace("\\", "/").rstrip("/") + "/zat/zat.py"
    p = str(Path(__file__).resolve().with_name("zat.py"))
    if len(p) >= 2 and p[1] == ":":
        return "/" + p[0].lower() + p[2:].replace("\\", "/")
    return p.replace("\\", "/")


def dispatch(session, agent, message, deliver):
    root = _root(session)
    root.mkdir(parents=True, exist_ok=True)
    key = uuid.uuid4().hex
    path = root / (key + ".json")
    row = dict(task_id=key, agent=agent, created=time.time(), state="pending")
    _store(path, row)
    print(f"[zat] task_id={key}")
    prompt = (f"[接單請先執行 python {shlex.quote(_zat_py_unix())} ack {key}"
              "，成功後勿另發接單訊息，完成仍須回報] ")
    rc = deliver(session, agent, prompt + message)
    if rc:
        with file_lock(str(path.with_suffix(".lock")), timeout=5):
            if json.loads(path.read_text(encoding="utf-8"))["state"] == "pending":
                _store(path, dict(row, state="failed"))
    return rc


def accept(session, key, agent):
    if not agent or not re.fullmatch("[0-9a-f]{32}", key):
        raise ValueError("需要隊員身分與有效的 task_id")
    path = _root(session) / (key + ".json")
    with file_lock(str(path.with_suffix(".lock")), timeout=5):
        row = json.loads(path.read_text(encoding="utf-8"))
        if row["agent"] != agent or row["state"] not in ("pending", "accepted"):
            raise ValueError("接單身分或派工狀態不符")
        if row["state"] == "pending":
            row.update(state="accepted", accepted=time.time())
            _store(path, row)
        return row


def status(session):
    rows = [json.loads(p.read_text(encoding="utf-8")) for p in _root(session).glob("*.json")]
    return sorted(rows, key=lambda r: r["created"])
