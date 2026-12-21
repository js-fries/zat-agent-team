"""durable team manifest —— 中斷→重啟→接續的持久化地基（階段 1）。

與 registry.py 的差異：
  registry = 易失的 pane cache（pane_id/status/last_seen），team 關掉就 clear。
  manifest = 「重建團隊所需的最小充分條件」，**隊員關機後仍要留存**，供未來
             `zat resume`（階段 2）讀回重建。故 close-all 只標 status=closed 不刪檔。

鍵：zellij session 名（zat 的天然鍵）。檔案 ~/.claude/.zat_team_{session}.json。
schema 見下方 _skeleton；每隊員存「預生成 sessionId（--session-id 帶入，故建立當下即確定，
無需隊員回報，破解 chicken-and-egg）」+ 重建上下文（model/cwd/rolefile/mcp）。

atomic write：temp → flush+fsync → os.replace（與 registry.py 同模式）。
"""
from __future__ import annotations

import os
import re
import json
import time
import tempfile

from lock import file_lock

SCHEMA_VERSION = 1
_BASE = os.path.join(os.path.expanduser("~"), ".claude")

# 全域 manifest 鎖（2026-07-16）：所有 mutate 走同一把，序列化「load→改→save」防
# 並發 lost update（rekey 跨兩個 session 檔，per-session 鎖罩不住，故用全域）。
# 獨立鎖檔，勿與 teamops .zat_lock_* / registry .zat_reglock_* 同檔（防同程序重入死鎖）。
_MLOCK = os.path.join(_BASE, ".zat_manifest.lock")


def _mlock():
    return file_lock(_MLOCK, timeout=10.0)


def _safe(session: str) -> str:
    # 白名單 sanitize（2026-07-16）：Windows 檔名禁 : * ? " < > | 等，僅留安全字元。
    return re.sub(r"[^A-Za-z0-9._-]", "_", session)


def path(session: str) -> str:
    return os.path.join(_BASE, f".zat_team_{_safe(session)}.json")


def _skeleton(session: str) -> dict:
    return {
        "schema": SCHEMA_VERSION,
        "session": session,
        "status": "active",          # active | closed（階段 2 增 restoring）
        "epoch": int(time.time()),   # 本代團隊的世代 id，防跨代訊息/resume 混淆
        "created_at": int(time.time()),
        "updated_at": int(time.time()),
        "lead_session_id": None,     # MAIN 的 claude sessionId（wrapper 設 env 時填，階段 3 用）
        "title": None,               # 團隊任務主旨（resume-list 選單標題；None 則由 convo 萃取 fallback）
        "cwd": None,
        "bus_dir": None,
        # backend（B4）：團隊建立時用的 runtime backend（zellij|window）。get_backend 會讀此值
        # 決定後續 zat 操作該用哪個 backend；跨 backend 復原（zellij 壞→window 接手）時，
        # original_backend 保留最初值、backend 更新為本次 resume 採用者、backend_reason 記原因。
        "backend": None,
        "original_backend": None,    # 團隊最初建立的 backend（跨 backend resume 後仍保留，供追溯/回切判斷）
        "backend_reason": None,      # normal | fallback | forced_override
        "teammates": {},             # name -> {session_id, model, cwd, rolefile, mcp, created_at, pane_id}
    }


def _parse_manifest(p: str) -> dict:
    """讀+解析+schema 驗證 manifest。錯誤分類（供 load / _load_for_write 分流，2026-07-20 雙顧問）：
      - FileNotFoundError（含 TOCTOU 剛被刪）→ 呼叫端當『新團隊』；
      - ValueError（含 json.JSONDecodeError / UnicodeDecodeError / 下方 schema 錯）→ 真『損毀』；
      - 其他 OSError（權限被防毒鎖、磁碟 IO）→ 原樣往外拋，屬系統異常非損毀（AGY 紅隊：
        不可誤判成損毀去報警+備份，備份大機率撞同一把鎖也失敗）。"""
    with open(p, encoding="utf-8") as f:
        data = json.load(f)                        # JSONDecodeError⊂ValueError；UnicodeDecodeError⊂ValueError
    if not isinstance(data, dict):                 # Codex 紅隊：合法 JSON 但頂層 null/list/str
        raise ValueError("manifest 頂層非 JSON object")
    if "teammates" not in data:
        data["teammates"] = {}                     # 欄位缺失＝舊 schema/新骨架 → 補空 dict（安全）
    elif not isinstance(data["teammates"], dict):  # present 卻是 null/list/str：無法排除是真名冊被損毀
        raise ValueError("manifest teammates 欄位非 object")  # → 一律 fail-closed，不冒 wipe 風險
    elif any(not isinstance(v, dict) for v in data["teammates"].values()):
        # Codex 三審：teammates 是 dict 不代表內容安全，{"alice": null} 會讓 record_teammate 的
        # tm.setdefault/update 裸崩 → 隊員 value 非 dict 亦視為損毀，fail-closed。
        raise ValueError("manifest 有隊員 value 非 object")
    return data


def load(session: str) -> dict:
    """唯讀寬容載入：檔不存在或損毀（JSON/編碼/schema）都回骨架，供 .get(...) 型唯讀端降級不崩。
    ⚠️ 會 save() 回去的『load→改→save』變異路徑**不可用本函式**（損毀檔回骨架→save 抹掉名冊），
    必須改用 _load_for_write()。權限/IO 類 OSError 不吞（讓真系統問題浮現，不假裝成空團隊）。"""
    p = path(session)
    try:
        return _parse_manifest(p)
    except FileNotFoundError:
        return _skeleton(session)
    except ValueError:
        return _skeleton(session)                  # JSON/編碼/schema 損毀 → 唯讀降級回骨架


class ManifestCorrupt(Exception):
    """manifest 檔存在但無法解析（JSON/編碼/schema 損毀）。mutator 遇此 fail-closed，
    絕不以空骨架覆寫（否則抹掉整個隊員名冊）。attr backup=損毀檔備份路徑（None=備份失敗）。"""
    def __init__(self, msg: str, backup: str | None = None):
        super().__init__(msg)
        self.backup = backup


def _backup_corrupt(p: str) -> str | None:
    """複製損毀 manifest 到唯一副本（保留原檔、不 rename 原檔——避免競態下下次 load 誤認檔不存在而
    新建空 manifest）。回傳副本路徑；失敗回 None（供上層誠實回報，不謊稱已備份——Codex 紅隊）。
    檔名帶 pid+timestamp 降低併發撞名。"""
    try:
        import shutil
        base = f"{p}.corrupt.{os.getpid()}.{int(time.time())}"
        dst, n = base, 0
        while os.path.exists(dst):
            n += 1
            dst = f"{base}.{n}"
        shutil.copy2(p, dst)
        return dst
    except OSError:
        return None


class ManifestMissing(Exception):
    """非建團操作（rekey / backend 更新 / close / dismiss）遇 manifest 不存在（含 TOCTOU 剛被刪）。
    不得建立幽靈空 manifest（否則會把空名冊搬到新 session 或留下無隊員的殘檔）；呼叫端 no-op 或 fail-safe。"""


def _load_for_write(session: str, allow_create: bool = True) -> dict:
    """給『load→改→save』變異路徑用（2026-07-20 Codex+AGY 共識，三審補 allow_create）：
      JSON/編碼/schema 損毀 → 備份損毀檔後 raise ManifestCorrupt（**絕不 save 空骨架蓋掉名冊**）；
      權限/IO 類 OSError → 原樣往外拋（非損毀，重試安全）；
      檔不存在（含 TOCTOU）→ allow_create=True（建團/建員類）回骨架；allow_create=False
        （rekey/backend/close/dismiss 等非建團類）raise ManifestMissing，不建幽靈空 manifest。"""
    p = path(session)
    try:
        return _parse_manifest(p)
    except FileNotFoundError:
        if allow_create:
            return _skeleton(session)
        raise ManifestMissing(session)
    except ValueError as e:
        bk = _backup_corrupt(p)
        raise ManifestCorrupt(f"{p}: {e}", backup=bk) from e


def save(session: str, data: dict) -> None:
    data["updated_at"] = int(time.time())
    p = path(session)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p), prefix=".zat_team_", suffix=".tmp")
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


def set_title(session: str, title: str) -> bool:
    """設/改團隊任務主旨（resume-list 選單標題）。團隊不存在則先建。
    2026-07-09 修：set_title 是 metadata 操作，不該當「新一代團隊」→ 對 closed manifest
    只復活成 active、**保留隊員**，不再走 ensure_team 清空 teammates（曾導致隊員蒸發、
    resume 團隊消失；auto-title 也走此路，一併修好）。"""
    with _mlock():
        data = _load_for_write(session)
        if data.get("status") == "closed":
            data["status"] = "active"   # 復活但保留既有 teammates（不清空）
        data["title"] = title
        save(session, data)
        return True


def ensure_team(session: str, *, cwd: str | None = None, bus_dir: str | None = None,
                lead_session_id: str | None = None, title: str | None = None,
                backend: str | None = None) -> dict:
    """團隊層欄位首建/補填。已 closed 的 manifest 在此重新轉回 active（視為新一代）。

    回傳更新後的 data。重新 active 時遞增 epoch（舊隊員殘留先清，避免跨代混入）。
    backend：團隊 runtime backend（zellij|window）；首次設定時同步寫 original_backend。
    """
    with _mlock():
        return _ensure_team_unlocked(session, cwd=cwd, bus_dir=bus_dir,
                                     lead_session_id=lead_session_id, title=title,
                                     backend=backend)


def _ensure_team_unlocked(session: str, *, cwd: str | None = None, bus_dir: str | None = None,
                          lead_session_id: str | None = None, title: str | None = None,
                          backend: str | None = None) -> dict:
    data = _load_for_write(session)
    if data.get("status") == "closed":
        # 上一代已收尾，這是新一代團隊：起新 epoch、清空舊隊員名單
        data["status"] = "active"
        data["epoch"] = int(time.time())
        data["created_at"] = int(time.time())
        data["teammates"] = {}
    if cwd is not None:
        data["cwd"] = cwd
    if bus_dir is not None:
        data["bus_dir"] = bus_dir
    if lead_session_id is not None:
        data["lead_session_id"] = lead_session_id
    if title is not None:
        data["title"] = title
    if backend is not None:
        data["backend"] = backend
        if not data.get("original_backend"):     # 只在首次記 original（跨 backend resume 後不覆蓋）
            data["original_backend"] = backend
            data["backend_reason"] = "normal"
    save(session, data)
    return data


def set_resume_backend(session: str, resume_backend: str, reason: str = "fallback") -> dict:
    """跨 backend 復原時更新：backend→本次採用者、backend_reason→原因；original_backend 不動。
    供 teamops.resume 在 original≠current 時呼叫，保留『原本是哪個 backend、為何切換』。"""
    with _mlock():
        data = _load_for_write(session, allow_create=False)   # 非建團：缺檔不建幽靈 manifest（Codex 三審）
        data["backend"] = resume_backend
        data["backend_reason"] = reason
        save(session, data)
        return data


def _backfill_slots_unlocked(data: dict) -> None:
    """為沒有 slot 的既有隊員按目前 dict 序回填 slot（一次性遷移，不改變當下觀感順序）。"""
    tms = data.get("teammates") or {}
    used = {t.get("slot") for t in tms.values() if isinstance(t.get("slot"), int)}
    nxt = (max(used) + 1) if used else 1
    for tm in tms.values():
        if not isinstance(tm.get("slot"), int):
            tm["slot"] = nxt
            nxt += 1


def ordered_teammates(data: dict) -> list[tuple[str, dict]]:
    """回傳依 slot 排序的 (name, info)；缺 slot 者排在後面並保持原相對序（穩定排序）。
    resume 的 spawn 順序、roster 顯示都該走這裡，別直接吃 dict 序（見 record_teammate 註解）。"""
    items = list((data.get("teammates") or {}).items())
    return sorted(items, key=lambda kv: (kv[1].get("slot")
                                         if isinstance(kv[1].get("slot"), int) else 10**6))


def set_slot(session: str, name: str, slot: int) -> dict:
    """手動指定某隊員的排序位（1＝隊長後第一格）。撞號者往後推，維持相對序。"""
    with _mlock():
        data = _load_for_write(session)
        _backfill_slots_unlocked(data)
        tms = data.get("teammates") or {}
        if name not in tms:
            return data
        slot = max(1, int(slot))
        others = [(n, t) for n, t in ordered_teammates(data) if n != name]
        tms[name]["slot"] = slot
        nxt = slot + 1
        for n, t in others:
            if t.get("slot") == slot or t.get("slot") is None:
                t["slot"] = nxt
                nxt += 1
            elif t.get("slot") > slot:
                t["slot"] = max(t["slot"], nxt)
                nxt = t["slot"] + 1
        save(session, data)
        return data


def record_teammate(session: str, name: str, **fields) -> dict:
    with _mlock():
        data = _load_for_write(session)
        if data.get("status") == "closed":   # 防呆：已收尾就先當新一代開
            data = _ensure_team_unlocked(session)
        tm = data["teammates"].get(name, {})
        tm.setdefault("created_at", int(time.time()))
        # [claude code 2026-07-30] slot＝隊員的固定排序位（隊長後第 1、2、3…）。
        # 根因：resume 的 spawn 順序＝manifest dict 的插入序，而「同名隊員被移除後重新 add」
        # 會把它挪到 dict 尾端 → 下次 resume 起，coder 就永久跑到最後一格（實錄 07-30：
        # 原序 coder/tester/integrator 變成 tester/integrator/coder）。改用顯式 slot 排序，
        # 順序就不再受 dict 插入序影響；既有 manifest 無 slot 者按目前 dict 序回填一次。
        _backfill_slots_unlocked(data)
        if "slot" not in tm:
            remembered = (data.get("slot_memory") or {}).get(name)
            if isinstance(remembered, int):
                tm["slot"] = remembered      # 同名重建 → 回到原本那一格
            else:
                used = [t.get("slot") for t in data["teammates"].values()
                        if isinstance(t.get("slot"), int)]
                tm["slot"] = (max(used) + 1) if used else 1
        tm.update({k: v for k, v in fields.items() if k != "slot"})
        data["teammates"][name] = tm
        save(session, data)
        return data


def remove_teammate(session: str, name: str) -> None:
    with _mlock():
        data = _load_for_write(session)
        tm = data["teammates"].pop(name, None)
        if tm is not None:
            # [claude code 2026-07-30] 記住這個名字的排序位：隊員 pane 掉了/被 close 後重新
            # 建同名的，應該回到**原來那一格**，而不是被接到最後（實錄 07-30 coder 掉到尾端）。
            if isinstance(tm.get("slot"), int):
                data.setdefault("slot_memory", {})[name] = tm["slot"]
            save(session, data)


def mark_closed(session: str, checked=None) -> None:
    """整組收尾：標 status=closed 但**保留檔案**（可追溯 + 階段 2 判斷用）。"""
    with _mlock():
        _mark_closed_unlocked(session, checked)


def _mark_closed_unlocked(session: str, checked=None) -> None:
    # 缺檔 no-op（收尾一個不存在的團隊＝已無事）；改用 allow_create=False + 捕捉，取代 exists 前檢，
    # 消除「exists→被刪→_load_for_write 回骨架→save 幽靈 closed 檔」的 TOCTOU（Codex 三審）。
    try:
        data = _load_for_write(session, allow_create=False)
    except ManifestMissing:
        return
    data["status"] = "closed"
    data["last_close_docs"] = {True: "verified", False: "pending", None: "unchecked"}[checked]
    save(session, data)


# ── 階段 2：resume 用的純邏輯（與 zellij 解耦，方便單元測試）──────────────

import glob as _glob


def _all_team_files() -> list[str]:
    return _glob.glob(os.path.join(_BASE, ".zat_team_*.json"))


def _session_of(p: str) -> str:
    base = os.path.basename(p)
    return base[len(".zat_team_"):-len(".json")] if base.endswith(".json") else base


def find_interrupted(live_sessions, exclude: str | None = None,
                     max_age_hours: float | None = None, is_live_fn=None) -> list[dict]:
    """掃描所有 team manifest，回傳「中斷團隊」清單（status=active、有隊員、但 runtime 已不存在）。
    reboot 不會跑 close-all → 中斷團隊 status 仍 active，runtime 消失 = 可靠中斷訊號。

    回傳 [{session, epoch, teammates(int), updated_at, path, backend}]，按 updated_at 新→舊。
    live_sessions：存活的 zellij session 名集合（zellij 團隊用）。
    is_live_fn(session, data)->bool：backend-aware 存活判斷（B4）。window 團隊不是 zellij session，
      需用「隊員程序是否存活」判斷，由呼叫端（teamops）傳入；未傳則退回純 zellij session 判斷。
    """
    live = set(live_sessions or [])
    cutoff = (int(time.time()) - int(max_age_hours * 3600)) if max_age_hours else None
    out = []
    for p in _all_team_files():
        sess = _session_of(p)
        if exclude and sess == exclude:
            continue
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            continue  # 損毀/編碼壞/IO 錯的候選跳過，不讓一份壞 manifest 拖垮整份中斷清單
        if not isinstance(d, dict):       # 合法 JSON 但頂層非 object（Codex 紅隊）→ 跳過，避免 .get 裸崩
            continue
        if d.get("status") != "active":   # closed/dismissed 皆排除
            continue
        tms = d.get("teammates") or {}
        if not tms:
            continue
        # 存活判斷：有 is_live_fn 用 backend-aware（zellij→session 在；window→隊員程序在）；
        # 否則退回純 zellij session 判斷（向後相容）。
        alive = is_live_fn(sess, d) if is_live_fn else (sess in live)
        if alive:                 # runtime 還活著 = 沒中斷，略過
            continue
        if cutoff and d.get("updated_at", 0) < cutoff:   # 太舊 → 不再自動提示（仍可 --from 手動 resume）
            continue
        out.append({"session": sess, "epoch": d.get("epoch"),
                    "teammates": len(tms), "updated_at": d.get("updated_at", 0),
                    "path": p, "backend": d.get("backend")})
    out.sort(key=lambda x: x["updated_at"], reverse=True)
    return out


def find_live_background(live_sessions, exclude: str | None = None, is_live_fn=None) -> list[dict]:
    """[claude code 2026-09-23] 純新增：掃描「還活著、但不是目前 session」的團隊（status=active、有隊員、
    runtime 仍存活）。使用者誤開新 zellij session 後，舊團隊其實還在背景工作卻沒顯示在前台，
    find_interrupted 會因「活著＝沒中斷」略過它；本函式把這類團隊撈出來給 resume-list 當「存活・背景」列。
    回傳格式與 find_interrupted 相同，另帶 status='live'。不動 find_interrupted。
    """
    live = set(live_sessions or [])
    out = []
    for p in _all_team_files():
        sess = _session_of(p)
        if exclude and sess == exclude:
            continue
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            continue
        if not isinstance(d, dict) or d.get("status") != "active":
            continue
        tms = d.get("teammates") or {}
        if not tms:
            continue
        alive = is_live_fn(sess, d) if is_live_fn else (sess in live)
        if not alive:
            continue
        out.append({"session": sess, "epoch": d.get("epoch"),
                    "teammates": len(tms), "updated_at": d.get("updated_at", 0),
                    "path": p, "backend": d.get("backend"), "status": "live"})
    out.sort(key=lambda x: x["updated_at"], reverse=True)
    return out


def dismiss(session: str) -> bool:
    """放棄某中斷團隊：標 status=dismissed（非 active → find_interrupted 不再提示）。保留檔可追溯。"""
    with _mlock():
        try:
            data = _load_for_write(session, allow_create=False)  # 非建團：缺檔（含 TOCTOU）不建幽靈檔
        except ManifestMissing:
            return False
        data["status"] = "dismissed"
        save(session, data)
        return True


def _same_cwd(a, b) -> bool:
    if not a or not b:
        return False
    n = lambda x: os.path.normcase(os.path.abspath(str(x)))   # abspath 含 normpath，並吃掉相對路徑
    return n(a) == n(b)


def last_teammate_for(name: str, cwd: str | None, exclude: str | None = None,
                      accept=None) -> dict | None:
    """[claude code 2026-09-08] 跨團隊模型記憶：同一專案 cwd 下、最近一個記過 `name` 的團隊
    manifest（不論 active/closed），回該隊員的紀錄 {model, session_id, cwd, team}。用途：全新建團
    （新 session、空 manifest）時 `add` 沒帶 --model 也能沿用上一代團隊的隊員模型，不再每次重建都
    退回 sonnet。回 session_id 是給呼叫方讀該隊員 transcript 取「最後觀測到的模型」——pane 內
    `/model` 切的模型 manifest 看不到，只有 transcript 有。只讀不寫；cwd 不明或查無 → None。
    accept(model)->bool：呼叫方的模型驗證；最新一代的值不合格就退到更舊的合格候選（Codex 審查點）。"""
    if not cwd:
        return None
    cands = []
    for p in _all_team_files():
        sess = _session_of(p)
        if exclude and sess == exclude:
            continue
        try:
            d = _parse_manifest(p)
        except Exception:
            continue
        if not _same_cwd(d.get("cwd"), cwd):
            continue
        tm = (d.get("teammates") or {}).get(name) or {}
        m = tm.get("model")
        if isinstance(m, str) and m and (accept is None or accept(m)):
            try:
                ts = int(d.get("updated_at") or 0)
            except (TypeError, ValueError):   # 壞 updated_at 不該讓 add 整個炸掉
                ts = 0
            cands.append((ts, sess,
                          {"model": m, "session_id": tm.get("session_id"),
                           "cwd": tm.get("cwd") or d.get("cwd"), "team": sess}))
    if not cands:
        return None
    cands.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return cands[0][2]


def last_model_for(name: str, cwd: str | None, exclude: str | None = None, accept=None) -> str | None:
    rec = last_teammate_for(name, cwd, exclude=exclude, accept=accept)
    return rec["model"] if rec else None


def rekey(old_session: str, new_session: str) -> dict:
    """把 old_session 的 manifest 搬到 new_session 鍵下（重開機後 zellij session 換名用）。

    更新 session 欄位、寫到新鍵檔；舊鍵檔標 closed（留存可追溯，不刪）。
    回傳搬遷後（new_session）的 data。bus 目錄遷移由呼叫端（teamops）負責，本函式不碰 bus。
    """
    with _mlock():
        # 非建團：old manifest 必須存在才能搬遷；缺檔（含 resume 途中 old 剛被刪的 TOCTOU）
        # raise ManifestMissing，不建立無隊員的幽靈 new manifest（Codex 三審）。
        data = _load_for_write(old_session, allow_create=False)
        data["session"] = new_session
        data["status"] = "active"
        save(new_session, data)
        if old_session != new_session:
            _mark_closed_unlocked(old_session)
        return data
