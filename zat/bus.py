"""訊息匯流排 —— 逐隊員 append-only JSONL 收件箱（C+ 架構通訊層）。

設計理由（兩輪 TYPE3 顧問 + 紅隊）：
- **append-only JSONL，每個 agent 一個檔**：避開 SQLite 在 Windows 多程序的 `database is
  locked`，也避開「讀-改-寫」整檔 JSON 的並發損毀（呼應 .claude.json 反覆損毀的同源風險）。
- **單行單訊息、單次 write+flush**：低並發下 OS 對小量 append 近似原子，不需檔鎖。
- **水印（已讀行數）獨立檔**：讀取方推進，發送方永不碰，天然無寫競爭。

每則訊息：{"id": <inbox 內遞增序號>, "from": str, "to": str, "body": str, "ts": float}
"""
from __future__ import annotations

import os
import json
import re
import time

from lock import file_lock, LockTimeout

# 控制字元過濾（2026-07-16）：曾實錄隊員訊息夾帶 \x07 BEL（疑終端注入/貼上污染），
# 落進 convo 正本後 resume 回放會原樣帶回。只濾 C0 控制字元＋DEL，保留 \t \n
# （隊員多行回報是常態，濾掉換行會壓壞正常訊息）；\r 一併移除（\r\n 正規化成 \n）。
_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _sanitize_body(body: str) -> str:
    return _CTRL_RE.sub("", body)

_BASE = os.path.join(os.path.expanduser("~"), ".claude")


def _safe(session: str) -> str:
    # 白名單 sanitize（2026-07-16）：Windows 檔名禁 : * ? " < > | 等，僅留安全字元。
    return re.sub(r"[^A-Za-z0-9._-]", "_", session)


def _dir(session: str) -> str:
    return os.path.join(_BASE, f".zat_bus_{_safe(session)}")


def _safe_agent(agent: str) -> str:
    # 防路徑穿越（2026-07-17 Codex 紅隊）：agent 名直接拼進收件箱/水印/鎖檔名，未消毒時
    # `send --to ..\victim` 可讓檔案落到 .zat_bus_* 外。套與 session 同款白名單；所有合法隊員名
    # （_ASCII_NAME=[A-Za-z0-9_-]+）與 MAIN/convo 皆在白名單內 → 對正常輸入為 no-op，只中和惡意名。
    return re.sub(r"[^A-Za-z0-9._-]", "_", agent)


def inbox_path(session: str, agent: str) -> str:
    return os.path.join(_dir(session), f"{_safe_agent(agent)}.jsonl")


def _seen_path(session: str, agent: str) -> str:
    return os.path.join(_dir(session), f".seen_{_safe_agent(agent)}")


def _lock_path(session: str, agent: str) -> str:
    # 每收件箱一把鎖（TYPE3 顧問裁決）：append/投遞只序列化「同一收件者」，
    # 避免單一全域鎖造成跨收件者線頭阻塞（A 投遞慢卡住所有人寫 B）。
    return os.path.join(_dir(session), f".bus_{_safe_agent(agent)}.lock")


def _nl_prefix(path: str) -> str:
    """半行損毀防護（2026-07-17 Codex+AGY 紅隊）：若上一次 append 在寫入途中 crash，檔尾會留下
    沒有 `\\n` 收尾的殘缺 JSON 行；下次 append 直接接上去會把兩行黏成一行，讓後續整段永久無法解析。
    寫入前若檔尾非換行，先補一個 `\\n`——殘缺行仍是壞行（讀取端本就跳過），但新記錄獨立成行不被毒化。"""
    try:
        if os.path.getsize(path) > 0:
            with open(path, "rb") as bf:
                bf.seek(-1, os.SEEK_END)
                if bf.read(1) != b"\n":
                    return "\n"
    except OSError:
        pass
    return ""


def append(session: str, to: str, frm: str, body: str) -> int:
    """投遞一則訊息到 `to` 的收件箱（append-only）。回傳該訊息 id（行序號，從 1 起）。

    用 file_lock 序列化「數行→寫入」整段：Windows 下多程序對同檔 append 並非原子
    （實測會互相覆蓋遺失），鎖住才保證不丟訊息、id 不撞（agy 紅隊警告的競態）。
    """
    body = _sanitize_body(body)
    os.makedirs(_dir(session), exist_ok=True)
    path = inbox_path(session, to)
    with file_lock(_lock_path(session, to), timeout=15.0):
        existing = 0
        # binary 計行（2026-07-20）：只為算下一個 id，用不著解碼；非 UTF-8 收件箱在 text 模式
        # 會於 append 主路徑 UnicodeDecodeError 裸崩。用 try/except FileNotFoundError 取代
        # os.path.exists 前檢（AGY 紅隊）：避免 exists→open 之間檔案被 clear/手刪的 TOCTOU 裸崩。
        try:
            with open(path, "rb") as f:
                existing = sum(1 for _ in f)
        except FileNotFoundError:
            existing = 0
        msg = {"id": existing + 1, "from": frm, "to": to, "body": body, "ts": time.time()}
        prefix = _nl_prefix(path)
        with open(path, "a", encoding="utf-8") as f:
            f.write(prefix + json.dumps(msg, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
    return msg["id"]


# ── 對話正本（recovery SSOT）────────────────────────────────────────────────
# convo.jsonl：全隊 append-only 對話正本，記錄每一則 tell/send/broadcast 全文。
# 與「逐隊員收件箱 + 水印投遞」解耦——本檔純記錄、永不被消費/推水印，只供 resume 回放。
# 為什麼需要：claude 互動式 transcript 不落地（2026-06-29 實測），claude --resume 在
# crash/reboot 後拿不到對話 → zat 必須自己擁有完整對話，才能「fresh spawn + 回放」恢復
# 完整上下文（使用者硬需求：團隊要記得原本上下文）。convo.jsonl 隨 bus 目錄遷移/清除。

def convo_path(session: str) -> str:
    return os.path.join(_dir(session), "convo.jsonl")


def _convo_lock(session: str) -> str:
    return os.path.join(_dir(session), ".convo.lock")


def log_convo(session: str, frm: str, to: str, body: str, ts: float | None = None) -> None:
    """記一則對話到全隊正本（append-only, fsync）。失敗不得拋給呼叫端的主路徑
    （派工/傳訊不能因記錄失敗而中斷）——呼叫端應包 try。
    ts=None 用現在時間；遷移合併舊對話時傳入原 ts 以保留時序（convo_for 依 ts 排序）。"""
    os.makedirs(_dir(session), exist_ok=True)
    rec = {"ts": time.time() if ts is None else ts, "from": frm, "to": to,
           "body": _sanitize_body(body)}
    with file_lock(_convo_lock(session), timeout=15.0):
        cp = convo_path(session)
        prefix = _nl_prefix(cp)
        with open(cp, "a", encoding="utf-8") as f:
            f.write(prefix + json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())


def read_convo(session: str) -> list[dict]:
    """讀全隊對話正本（容忍單行損毀）。"""
    out: list[dict] = []
    # binary 逐行 + 單行 strict decode（2026-07-20 雙顧問）：壞編碼行跳過，不讓整箱後續訊息
    # 因迭代時 UnicodeDecodeError 而全失（text 模式壞 byte 會在 for-line 迭代處炸，逃出下方 try）。
    # try/except FileNotFoundError 取代 exists 前檢（AGY 紅隊）：避免 TOCTOU 被刪後 open 裸崩。
    try:
        with open(convo_path(session), "rb") as f:
            for raw in f:
                try:
                    line = raw.decode("utf-8").strip()
                except UnicodeDecodeError:
                    continue
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except FileNotFoundError:
        return []
    return out


def convo_for(session: str, name: str) -> list[dict]:
    """擷取某隊員視角的完整對話：所有 to==name（他收到的）或 from==name（他說的），
    按時間排序。供 resume 回放重建該員上下文。"""
    msgs = [m for m in read_convo(session)
            if m.get("to") == name or m.get("from") == name]
    msgs.sort(key=lambda m: m.get("ts", 0))
    return msgs


def _read_seen(session: str, agent: str) -> int:
    try:
        with open(_seen_path(session, agent), encoding="utf-8") as f:
            return int(f.read().strip() or "0")
    except (OSError, ValueError):
        return 0


def _write_seen(session: str, agent: str, n: int) -> None:
    # 原子寫（2026-07-16）：原本 "w" 直寫＝開檔即截斷，程序在此中被砍會留空檔→
    # 水印歸零→整箱全量重播。改 temp→fsync→os.replace（與 manifest/registry 同慣例）。
    import tempfile
    d = _dir(session)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=f".seen_{agent}_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(str(n))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, _seen_path(session, agent))
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _all_msgs(session: str, agent: str) -> list[dict]:
    out: list[dict] = []
    # binary 逐行 + 單行 strict decode（2026-07-20 雙顧問）：壞編碼行跳過（不讓整箱後續訊息
    # 因迭代 UnicodeDecodeError 而全失），JSON 壞行亦跳過——容忍單行損毀，不讓整箱失效。
    # try/except FileNotFoundError 取代 exists 前檢（AGY 紅隊）：避免 TOCTOU 被刪後 open 裸崩。
    try:
        with open(inbox_path(session, agent), "rb") as f:
            for raw in f:
                try:
                    line = raw.decode("utf-8").strip()
                except UnicodeDecodeError:
                    continue
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except FileNotFoundError:
        return []
    return out


def unread_count(session: str, agent: str) -> int:
    path = inbox_path(session, agent)
    seen = _read_seen(session, agent)
    try:
        # 快速計行（2026-09-04）：隊員 stop hook 每 5s 輪詢，未讀無變化時（total <= seen）
        # 直接返回 0，消滅長 session 下無窮重複全量 json.loads 的 O(N) 性能懸崖。
        with open(path, "rb") as f:
            total = sum(1 for raw in f if raw.strip())
        if total <= seen:
            return 0
        return max(0, len(_all_msgs(session, agent)) - seen)
    except FileNotFoundError:
        return 0


def _fresh(session, agent, seen):
    if seen:
        try:
            with open(inbox_path(session, agent), "rb") as f:
                if sum(1 for raw in f if raw.strip()) <= seen:
                    return []
        except FileNotFoundError:
            return []
    return _all_msgs(session, agent)[seen:]


def read_new(session: str, agent: str, advance: bool = True, timeout: float = 15.0) -> list[dict]:
    """回傳水印之後的新訊息；advance=True 時推進水印（hook 注入後呼叫）。

    「讀+推進」整段加鎖：發送方即時投遞（idle drain）與收件方 hook 可能同時 drain
    同一收件箱，鎖住保證 exactly-once、不重複注入。
    """
    if not advance:
        return _fresh(session, agent, _read_seen(session, agent))
    os.makedirs(_dir(session), exist_ok=True)
    with file_lock(_lock_path(session, agent), timeout=timeout):
        seen = _read_seen(session, agent)
        fresh = _fresh(session, agent, seen)
        if fresh:
            _write_seen(session, agent, seen + len(fresh))
            _log_delivery(session, agent, fresh, via="hook")
        return fresh


def delivery_log_path(session: str) -> str:
    # 不帶 .jsonl 副檔名：clear()／_merge_unread_inboxes 以 *.jsonl 列舉隊員收件箱，帶了會被當成隊員 ".delivery_log"
    return os.path.join(_dir(session), ".delivery_log")


def _log_delivery(session: str, agent: str, msgs: list, via: str) -> None:
    """[claude code 2026-10-01] 投遞延遲量尺（顧問紅隊：先量「閒置收件者」殘留再談常駐 sweeper）。
    每則訊息被領走時記一行：入箱時間→被領時間的延遲、走哪條路（push＝寄件端即時注入／hook＝收件者
    輪詢或 Stop hook）。只讀不改任何投遞語意；寫檔失敗一律吞掉（量尺不得擋住投遞）。
    看法：latency_s 大於數分鐘且 via=hook ＝ 有人閒置時訊息躺在箱裡，就是那個結構缺口的實測次數。"""
    try:
        now = time.time()
        with open(delivery_log_path(session), "a", encoding="utf-8") as f:
            for m in msgs:
                ts = m.get("ts")
                lat = round(now - ts, 1) if isinstance(ts, (int, float)) else None
                f.write(json.dumps({"t": round(now, 1), "agent": agent, "id": m.get("id"),
                                    "from": m.get("from"), "via": via, "latency_s": lat},
                                   ensure_ascii=False) + "\n")
    except Exception:
        pass


def drain_deliver(session: str, agent: str, deliver,
                  max_msgs: int = 10, max_seconds: float = 8.0) -> tuple[int, int]:
    """逐則 drain：每一則都在自己的短臨界區內「讀水印→投遞→推水印」，投遞之間釋放鎖。

    deliver 回傳 False 或丟例外 → 停止，該則與其後留箱（水印不過去），等對方輪詢 hook 領取。
    水印只在該則成功投遞後推進（durability 與舊版相同）。回傳 (成功數, 未讀總數)。

    語意=at-least-once：crash 在「已投遞、水印未寫」瞬間會重複投遞，對聊天訊息重複比遺失安全。
    B4（2026-09-07 顧問紅隊）：舊版整批持鎖可達 8s，第二個寄件者 append 等鎖 15s 逾時後訊息
    完全沒進箱。改成逐則放鎖：等鎖者最多等一則的投遞時間（含補按約 3～5s）。顧問否決「拆鎖／
    O_APPEND 無鎖」路線（TOCTOU、水印超前），故只縮短臨界區、不改資料結構。
    ⚠️ deliver callback 內禁止再呼叫本模組任何函式（同鎖重入=自鎖死等到 timeout）。
    """
    os.makedirs(_dir(session), exist_ok=True)
    start = time.monotonic()
    done = 0
    total = None
    while True:
        if done >= max_msgs or time.monotonic() - start >= max_seconds:
            break
        with file_lock(_lock_path(session, agent), timeout=15.0):
            msgs = _all_msgs(session, agent)
            seen = _read_seen(session, agent)
            fresh = msgs[seen:]
            if total is None:
                total = len(fresh)
            if not fresh:
                break
            m = fresh[0]
            try:
                ok = deliver(m) is not False
            except Exception:
                ok = False
            if not ok:
                break
            _write_seen(session, agent, seen + 1)
            _log_delivery(session, agent, [m], via="push")
            done += 1
    if total is None:
        with file_lock(_lock_path(session, agent), timeout=15.0):
            total = len(_all_msgs(session, agent)) - _read_seen(session, agent)
    return done, total


def mark_all_seen(session: str, agent: str) -> None:
    """把收件箱全部標為已讀（與 append/read_new 同鎖，防「數行↔推水印」間插入新訊息漏標）。"""
    os.makedirs(_dir(session), exist_ok=True)
    with file_lock(_lock_path(session, agent), timeout=15.0):
        _write_seen(session, agent, len(_all_msgs(session, agent)))


def clear(session: str, *, archive=False) -> bool:
    """整組收尾：刪整個 bus 目錄。

    2026-07-20 雙顧問：逐隊員收件箱先取其 per-inbox 鎖再刪（與 append/drain 同一把鎖序列化，
    避免刪到 append 正在寫的檔；PermissionError=Windows 占用則忽略，交下次 gc/rmdir）。
    採 per-inbox 鎖而非 bus 全域鎖——AGY 紅隊：全域鎖與 append/drain 的 per-inbox 鎖鎖序不一致
    易死鎖；per-inbox 逐檔則與既有寫入路徑一致、不會反向持鎖。
    ⚠️ 殘留競態（Codex 紅隊）：clear 列目錄後才發生的 append 仍可能重建檔——但 clear 只在
    close-all 收隊時呼叫，該路徑已在 teamops 團隊鎖下（add/tell 已序列化），此殘留實務可接受。"""
    d = _dir(session)
    if not os.path.isdir(d):
        return True
    if archive:
        import recall
        from pathlib import Path
    try:
        entries = os.listdir(d)
    except OSError:
        return False
    # convo.jsonl 排除在隊員名單外（Codex 三審）：否則會被當成隊員 "convo"、用錯的 .bus_convo.lock
    # 去刪 convo 正本，而真正的 .convo.lock 可能正被 log_convo 持有→resume 資料遺失。convo 只走 _convo_lock。
    convo_fn = os.path.basename(convo_path(session))
    names = [fn[:-len(".jsonl")] for fn in entries
             if fn.endswith(".jsonl") and fn != convo_fn]
    # 不做全目錄 blanket sweep（Codex 四審）：那會刪到『快照後新建的 inbox / 不在快照的 .lock /
    # 他人正在等待的 .lock』→破壞鎖語義。改為**只按確切檔名刪我方本次成功取得並釋放鎖的 owner 之
    # inbox/.seen/.lock**；取不到鎖或未列於快照者一律不動，殘留交下次 GC。rmdir 非空則保留目錄。
    for name in names:
        try:
            with file_lock(_lock_path(session, name), timeout=5.0):
                if archive and not recall.preserve(session, Path(inbox_path(session, name)),
                                                   "handoff", _read_seen(session, name)):
                    return False
                for p in (inbox_path(session, name), _seen_path(session, name)):
                    try:
                        os.unlink(p)
                    except OSError:
                        pass
            # 釋放鎖後，只刪『這一支我方 owner 的鎖檔』（確切檔名）。Windows 無法刪被開啟的檔，
            # 若有等待者持有則 unlink 失敗→保留（容忍）；不碰任何其他 .lock。
            try:
                os.unlink(_lock_path(session, name))
            except OSError:
                pass
        except (LockTimeout, OSError):
            # 取不到鎖（LockTimeout＝可能正在收發）或取鎖流程本身 OSError（makedirs/開鎖檔遇
            # 非 EACCES 的權限/IO/ACL/防毒錯，Codex 五審）：整組保留（含 .seen 水印，避免下次全量
            # 重播），交下次 GC。close-all/gc 不因單一 owner 的鎖問題裸腰斬。
            continue
    # convo 正本走自己的鎖；成功才刪 convo.jsonl 與 .convo.lock，取不到就整組保留
    try:
        with file_lock(_convo_lock(session), timeout=5.0):
            if archive and not recall.preserve(session, Path(convo_path(session))):
                return False
            try:
                os.unlink(convo_path(session))
            except OSError:
                pass
        try:
            os.unlink(_convo_lock(session))
        except OSError:
            pass
    except (LockTimeout, OSError):
        pass    # convo 鎖取不到或取鎖流程 OSError（Codex 五審）：保留 convo 正本+鎖檔，交下次 GC
    # 投遞延遲量尺（2026-10-01）：純 append 無鎖、無消費者等它，收隊時直接回收
    try:
        os.unlink(delivery_log_path(session))
    except OSError:
        pass
    # 只嘗試移除目錄：全部 owner 都成功處理則已空→刪除；仍有跳過/未知殘留則非空→留給 GC。
    try:
        os.rmdir(d)
    except OSError:
        pass
    if archive and os.path.isdir(d):
        return not any(fn.endswith(".jsonl") for fn in os.listdir(d))
    return True
