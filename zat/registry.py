"""pane/session 狀態 cache —— 只當 cache，每次操作前仍向 zellij 查證（Codex 顧問）。

atomic write：寫 temp file 再 rename，避免半寫壞檔。
鍵：name → {pane_id, role, created_at, status, last_seen}。
"""
from __future__ import annotations

import os
import re
import json
import tempfile

from lock import file_lock

_BASE = os.path.join(os.path.expanduser("~"), ".claude")


def _safe(session: str) -> str:
    # 白名單 sanitize（2026-07-16）：Windows 檔名禁 : * ? " < > | 等，僅留安全字元。
    return re.sub(r"[^A-Za-z0-9._-]", "_", session)


def _path(session: str) -> str:
    return os.path.join(_BASE, f".zat_registry_{_safe(session)}.json")


def _lock(session: str) -> str:
    # 獨立鎖檔（勿與 teamops 的 .zat_lock_* 同檔）：teamops 持團隊鎖時仍會呼叫本模組，
    # 同檔＝同程序重入死鎖；不同檔＝固定「團隊鎖→registry 鎖」順序，無環。
    return os.path.join(_BASE, f".zat_reglock_{_safe(session)}")


def load(session: str) -> dict:
    # registry 是可重建的 pane 快取（非權威狀態，不像 manifest 需 fail-closed）：任何讀取問題
    # ——不存在/TOCTOU 剛被刪(FileNotFoundError)、JSON/編碼損毀、頂層非 dict(Codex 紅隊)、
    # 權限/IO(OSError)——一律安全降級回空骨架。不用 os.path.exists 前檢（避免 TOCTOU）。
    p = _path(session)
    empty = {"session": session, "teammates": {}}
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return empty
        tm = data.get("teammates", {})
        # teammates 欄位/成員 value 型別驗證（Codex 四審，同 manifest）：present 卻非 dict、或某成員
        # value 非 dict，會讓 set_teammate 的 data["teammates"].get(name,{}) / .update 裸崩。
        # registry 是可重建快取 → 任何 schema 異常安全回空骨架（不像 manifest 需 fail-closed）。
        if not isinstance(tm, dict) or any(not isinstance(v, dict) for v in tm.values()):
            return empty
        data["teammates"] = tm
        return data
    except (ValueError, OSError):   # ValueError 涵蓋 JSONDecodeError + UnicodeDecodeError
        return empty


def save(session: str, data: dict) -> None:
    """atomic：temp → flush+fsync → os.replace。"""
    p = _path(session)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p), prefix=".zat_reg_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, p)  # atomic rename
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def set_teammate(session: str, name: str, **fields) -> dict:
    # 鎖住整段 load→改→save（2026-07-16）：並發呼叫（如兩個 add --no-wait 各自 _poll_ready）
    # 會互以舊快照覆蓋、遺失對方剛寫入的隊員（lost update）。
    with file_lock(_lock(session), timeout=10.0):
        data = load(session)
        tm = data["teammates"].get(name, {})
        tm.update(fields)
        data["teammates"][name] = tm
        save(session, data)
        return data


def del_teammate(session: str, name: str) -> None:
    with file_lock(_lock(session), timeout=10.0):
        data = load(session)
        data["teammates"].pop(name, None)
        save(session, data)


def clear(session: str) -> None:
    # 加鎖（2026-07-17 Codex 紅隊）：set_teammate/del_teammate 有鎖但 clear 沒有——並發 add/resume
    # 正在 load→改→save 時 clear() 可刪掉剛寫好的 registry，或與 atomic replace 交錯。與 set/del 同鎖序列化。
    with file_lock(_lock(session), timeout=10.0):
        p = _path(session)
        try:
            os.unlink(p)
        except OSError:
            pass
