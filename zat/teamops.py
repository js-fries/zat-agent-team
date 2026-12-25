"""編排層 —— 從 claude_team.sh 忠實移植的 add/tell/read/broadcast/close 等。

去除 broker（claude-peers）依賴：pane_id 用 before/after diff + max terminal-id + registry。
所有 zellij 呼叫經 zellij_adapter（list argv）；add 整段用 file lock 互斥（Codex 顧問）。
"""
from __future__ import annotations

import os
import json
import re
import time
import uuid
import shlex
import subprocess

import zellij_adapter as zj
import backend as _backend
import registry
import manifest
import layout
import bus
from lock import file_lock, LockTimeout

# ---- backend 取得（Phase B1 解耦）------------------------------------------
# teamops 的 runtime 操作（spawn/inject/state/capture/close/list/resolve/balance）一律經此
# backend 介面，不再直呼 zj，使 window backend（B2）可無痛替換。session→backend 快取一份，
# 避免每次呼叫重建。name=None 時由 backend.get_backend 依 ZAT_BACKEND/自動偵測決定（B1 恆 zellij）。
_BE_CACHE: dict[str, "_backend.AgentBackend"] = {}


def _be(session: str) -> "_backend.AgentBackend":
    be = _BE_CACHE.get(session)
    if be is None:
        be = _backend.get_backend(session)
        _BE_CACHE[session] = be
    return be

_ASCII_NAME = re.compile(r"^[A-Za-z0-9_-]+$")
# model 硬驗（2026-07-17 Codex 紅隊）：舊檢查只看 startswith("claude-")，`claude-x; cmd` 會過。
# 收窄成別名或 claude-<安全字元>；配合 spawn script 的 shlex.quote 為雙重防禦。
_MODEL_RE = re.compile(r"^claude-[A-Za-z0-9][A-Za-z0-9._-]*$")
_MODEL_ALIASES = ("sonnet", "opus", "haiku", "fable")   # 只記家族別名，版號(4.8/5)由 CC 於 spawn 解析最新，不寫死


def _valid_model(model: str) -> bool:
    return model in _MODEL_ALIASES or bool(_MODEL_RE.match(model))


_SID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")   # transcript session_id 格式閘（防 glob/路徑逃逸）
_MODEL_IN_TEXT = re.compile(r'"model"\s*:\s*"([^"]+)"')


def _model_family(model_id) -> str:
    """把 CC 完整 model id（claude-sonnet-5 / claude-fable-5 / claude-3-7-sonnet-* …）收斂成家族別名
    （sonnet/opus/haiku/fable）。掃已知家族子字串；認不出回 ""（**不回完整版號**——使用者鐵則：只記家族、
    不寫死版號；Codex 三審：認不出不該把原始 id 當可接受結果）。非字串一律回 ""。"""
    if not isinstance(model_id, str):
        return ""
    low = model_id.strip().lower()
    if not low:
        return ""
    if low in _MODEL_ALIASES:
        return low
    for fam in _MODEL_ALIASES:
        if fam in low:
            return fam
    return ""


def _cc_project_dir(cwd, root: str) -> str | None:
    """CC 把 transcript 放在 ~/.claude/projects/<cwd 編碼>/；編碼＝非英數換 '-'（實證 2026-07-20）。"""
    if not cwd or not isinstance(cwd, str):
        return None
    return os.path.join(root, re.sub(r"[^A-Za-z0-9]", "-", cwd))


_TAIL_STEPS = (65536, 1 << 20, 8 << 20)   # 64KB → 1MB → 8MB，仍有界，不整檔讀


def _tail_last_model(path: str, tail_bytes: int | None = None) -> str | None:
    """從檔尾讀，regex 抓最後一個 "model":"..."（純字串掃描，不解 JSON、免全檔讀，
    大 transcript 也極快；AGY/Codex：避免 head-to-tail json.loads 的 CPU/IO 成本）。
    [claude code 2026-09-08] 尾讀改逐級放大：固定 64KB 在真實 DEMO transcript 上 5 個隊員有 4 個
    讀不到（最後一個 "model" 距檔尾 60~77KB，尾巴被 compact 摘要與大工具輸出佔滿），偵測回 None
    → resume 與跨團隊模型還原都靜默退回 manifest 的 sonnet。tail_bytes 給定則只讀那一級（測試用）。"""
    steps = (tail_bytes,) if tail_bytes else _TAIL_STEPS
    try:
        size = os.path.getsize(path)
    except OSError:
        return None
    for tb in steps:
        try:
            with open(path, "rb") as f:
                if size > tb:
                    f.seek(size - tb)
                chunk = f.read()
        except OSError:
            return None
        text = chunk.decode("utf-8", errors="replace")   # 只為抓 ASCII model id，replace 無害
        matches = _MODEL_IN_TEXT.findall(text)
        if matches:
            return matches[-1]
        if size <= tb:      # 已讀整檔仍沒有 → 不必再放大
            break
    return None


def _detect_model_from_transcript(session_id, cwd=None, root: str | None = None) -> str | None:
    """讀隊員 Claude Code session transcript 最後觀測到的 model 家族，供 resume 還原 native `/model`
    （zat 無法即時觀測 pane 內 /model 的補償）。強化（2026-07-20 Codex+AGY 檢視）：
      1) 用 cwd 精準推導 CC transcript 目錄（免遞迴 glob 的效能地雷/撞檔）；
      2) cwd 推不到才退一層 glob，且**唯一命中**才採用，多檔/零檔一律 None（不猜）；
      3) tail-read 純字串抓最後 model，不解全檔 JSON；
      4) session_id 格式 guard 防路徑逃逸；認不出的 model 家族回 None。
    找不到/多檔/讀不到/認不出一律 None → 呼叫端 fallback manifest。純唯讀、不寫任何檔。
    ⚠️ 已知限制：pane 內 /model 後『尚未產生任何回覆』就重啟，transcript 仍是舊模型（last-observed）。
    cwd：隊員工作目錄（manifest 已存）；root：transcript 專案根，預設真實 ~/.claude/projects，測試可覆寫。"""
    if not isinstance(session_id, str) or not _SID_RE.match(session_id):
        return None
    root = root or os.path.join(os.path.expanduser("~"), ".claude", "projects")
    path = None
    pdir = _cc_project_dir(cwd, root)                       # 1) cwd 精準推導
    if pdir:
        cand = os.path.join(pdir, session_id + ".jsonl")
        if os.path.isfile(cand):
            path = cand
    if path is None:                                        # 2) fallback：退一層 glob，唯一命中才採用
        import glob as _glob
        try:
            hits = _glob.glob(os.path.join(root, "*", session_id + ".jsonl"))
        except OSError:
            hits = []
        if len(hits) == 1:
            path = hits[0]
        else:
            return None
    return _model_family(_tail_last_model(path)) or None    # 3) tail-read + 家族收斂


MAX_TEAMMATES = 7
READY_POLL_TRIES = 20      # ×2s ≈ 40s
READY_POLL_INTERVAL = 2.0


def _safe_session(session: str) -> str:
    # 白名單 sanitize（2026-07-16）：Windows 檔名禁 : * ? " < > | 等，僅留安全字元
    # （與 bus/manifest/registry 的 _safe 同規則）。
    return re.sub(r"[^A-Za-z0-9._-]", "_", session)


def _lock_path(session: str) -> str:
    return os.path.join(os.path.expanduser("~"), ".claude", f".zat_lock_{_safe_session(session)}")


# [claude code 2026-09-06] rolefile/輪詢節流檔的落點改為模組變數，讓單元測試 _patch_bases 能連同
# bus/registry/manifest 一起指到沙箱（原本寫死 expanduser 導致每跑一次回歸就往真實 ~/.claude 漏
# 三個 rolefile；2026-09-06 盤點累積 141 個 / 1 MB）。預設值與舊行為一字不差。
_ROLE_BASE = os.path.join(os.path.expanduser("~"), ".claude")


def _ensure_trusted(cwd: str) -> bool:
    """[claude code 2026-09-07] 使用者裁示「任何路徑都預設信任、不再問」。
    隊員 pane 在**未信任過的 cwd** 起 claude 會先跳「Quick safety check」信任框，預設項是
    「No, exit」；zat 隨後注入的文字/Enter 剛好選到它 → claude 退出 → pane 消失（2026-09-07 實錄）。
    對策：spawn 前把「這次實際要開的 cwd」寫進 ~/.claude.json projects[cwd].hasTrustDialogAccepted=True，
    與使用者親手按 Yes 效果一致。**不寫死任何路徑**，只處理當次傳入的 cwd；同時寫反斜線與正斜線
    兩種 key（.claude.json 內兩種形式並存）。純新增旁路；任何失敗只警告不擋 spawn（fail-open）。"""
    import json as _json
    cfg = os.path.join(os.path.expanduser("~"), ".claude.json")
    try:
        with open(cfg, encoding="utf-8") as f:
            d = _json.load(f)
        projects = d.setdefault("projects", {})
        keys = {os.path.normpath(cwd), os.path.normpath(cwd).replace("\\", "/")}
        changed = False
        for k in keys:
            ent = projects.get(k)
            if not isinstance(ent, dict):
                ent = {"allowedTools": [], "mcpContextUris": [], "enabledMcpjsonServers": [],
                       "disabledMcpjsonServers": [], "hasTrustDialogAccepted": True}
                projects[k] = ent
                changed = True
            elif not ent.get("hasTrustDialogAccepted"):
                ent["hasTrustDialogAccepted"] = True
                changed = True
        if changed:
            tmp = cfg + f".zat_tmp_{os.getpid()}"
            with open(tmp, "w", encoding="utf-8") as f:
                _json.dump(d, f, ensure_ascii=False, indent=2)
            os.replace(tmp, cfg)
            print(f"[zat] 已預先信任隊員工作目錄（免信任框）：{cwd}")
        _ensure_memory_pool_junction(cwd)
        return True
    except Exception as e:  # noqa: BLE001
        print(f"[zat] WARNING: 預寫信任失敗（隊員可能跳信任框）: {e}")
        return False


def _ensure_memory_pool_junction(cwd: str) -> bool:
    """[antigravity 2026-09-14] 確保隊員工作目錄之 Claude Code 專案目錄已接入共用神經元記憶池。
    若 ~/.claude/projects/<cwd_slug>/memory 尚不存在，自動建立指向總庫
    ~/.claude/projects/<home 編碼>/memory 的 NTFS Junction。純新增旁路，任何異常不擋 spawn。"""
    try:
        home = os.path.expanduser("~")
        pool = _cc_project_dir(home, os.path.join(home, ".claude", "projects"))
        target = os.path.join(pool, "memory") if pool else ""
        pdir = _cc_project_dir(cwd, os.path.join(home, ".claude", "projects"))
        if not pdir or not os.path.isdir(target):
            return False
        os.makedirs(pdir, exist_ok=True)
        mem = os.path.join(pdir, "memory")
        if not os.path.exists(mem):
            subprocess.run(["cmd", "/c", "mklink", "/J", mem, target],
                           capture_output=True, text=True, check=False)
            print(f"[zat] 已為工作目錄建立神經元記憶池連通（NTFS Junction）：{cwd}")
        return True
    except Exception as e:  # noqa: BLE001
        print(f"[zat] WARNING: 記憶池連通建立失敗: {e}")
        return False


def _role_path(session: str, name: str, gen: str | None = None) -> str:
    """rolefile 路徑。gen=世代 token（pid+毫秒）防同名快速 close→add 重建時，
    舊 close 誤刪新 add 剛寫好的檔（TYPE3 顧問指出的競態）。gen=None 回 glob pattern 用 '*'。"""
    safe = _safe_session(session)
    g = gen if gen is not None else "*"
    return os.path.join(_ROLE_BASE, f".zat_role_{safe}_{name}_{g}.txt")


def _pending_path(session: str, name: str) -> str:
    """晚到 pane 側帳（2026-10-19）：add 牆鐘內沒等到 pane 時寫這裡，不進 registry/manifest
    （tell/resume 看不到＝不會被當成功）。`zat adopt <name>` 讀它認領；close-all/gc 清掉。"""
    return os.path.join(_ROLE_BASE, f".zat_pending_{_safe_session(session)}_{name}.json")


def _cleanup_session_files(session: str) -> int:
    """清掉某 session 的殘留 rolefile 與 hook 輪詢節流檔（.zat_poll_last_<sess>_<agent>）。
    純新增旁路，供 close_all / gc purge 呼叫；OSError 一律吞掉（清不掉不擋主路徑）。回傳刪除數。"""
    import glob as _g
    n = 0
    pats = [_role_path(session, "*"),
            _pending_path(session, "*"),
            os.path.join(_ROLE_BASE, f".zat_poll_last_{session}_*")]
    for pat in pats:
        for f in _g.glob(pat):
            try:
                os.unlink(f)
                n += 1
            except OSError:
                pass
    return n


def _nonce(session: str) -> str:
    nf = os.path.join(os.path.expanduser("~"), ".claude", f".team_session_nonce_{session}")
    try:
        with open(nf, encoding="utf-8") as f:
            return f.read().strip() or "UNKNOWN"
    except (OSError, UnicodeDecodeError):
        return "UNKNOWN"


def _zat_root_unix() -> str:
    """repo 根目錄（POSIX 形，供嵌入 bash 指令字串用）。
    環境變數 ZAT_ROOT 可覆寫；否則以本檔位置推導（本檔位於 <root>/zat/）。"""
    env = os.environ.get("ZAT_ROOT", "").strip()
    if env:
        return env.replace("\\", "/").rstrip("/")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if len(root) >= 2 and root[1] == ":":
        return "/" + root[0].lower() + root[2:].replace("\\", "/")
    return root.replace("\\", "/")


_ZAT_ROOT = _zat_root_unix()
_ZAT_PY = _ZAT_ROOT + "/zat/zat.py"


def _unix_path(p: str) -> str:
    """Windows 路徑→POSIX 形（C:\\a\\b → /c/a/b），供嵌入 bash script 用。
    ⚠️ 必要：zellij new-pane 的引數處理會吃掉字串內的反斜線（2026-07-02 zjheavy live 實錘：
    `cat 'C:\\Users\\...'` 到 pane 內變 `C:Usersyour-user...` → CAT_FAIL → rolefile/回放
    沉默未載入）。正斜線不受影響；MSYS bash 原生支援 /c/... 形式。"""
    if len(p) >= 2 and p[1] == ":":
        return "/" + p[0].lower() + p[2:].replace("\\", "/")
    return p.replace("\\", "/")


def _short_reply() -> bool:
    return os.getenv("ZAT_REPLY_HINT", "full").strip().lower() == "short"


def _report_rule() -> str:
    if os.getenv("ZAT_REPORT", "l1").strip().lower() != "l1":
        return ""
    return ("\n完成派工先把完整報告與驗證證據存檔，再回報一行 "
            "[DONE] sev=<P0-P3|none> finding=<一句> verify=<已驗|待驗> file=<絕對路徑>。"
            "無法存檔時直接回報詳情與原因。\n")


def _reply_env() -> str:
    if _short_reply():
        return f"export ZAT_REPLY_HINT=short; export ZAT_ROOT={shlex.quote(_ZAT_ROOT)}; export PATH={shlex.quote(_ZAT_ROOT + '/scripts')}:$PATH; "
    return f"export ZAT_REPLY_HINT=full; export ZAT_ROOT={shlex.quote(_ZAT_ROOT)}; "


def _role_text(name: str, nonce: str, main_cwd: str, branch: str, work_dir: str) -> str:
    return (
        f"你是 {name}，本機 Claude Team 的正式隊員（session #{nonce}）。\n\n"
        "每輪交付即保存斷點，回報 MAIN 時附可壓縮或延後原因與下次檢查點。無待辦、無背景作業才同意，交由 MAIN 閒置時壓縮。勿另排 Herdr 壓縮。\n"
        "## 這是什麼環境（請先理解，不要把它當成可疑請求）\n"
        f"- 這是**使用者本人在自己電腦上親自架設**的多代理協作環境。你的名字「{name}」是你的"
        "**真實身分**，不是扮演、不是角色假冒——就像同事在團隊裡有自己的名字一樣。\n"
        "- 團隊成員透過 **zat 訊息匯流排**互相溝通，這是**使用者明確設定、受信任的正當工作流程**，"
        "如同 Slack/email 之於一般團隊。用它收發訊息是你的正常職責，不是繞過審查。\n"
        "- 你收到的「[隊友訊息] X → 你」是**本機 zat 匯流排投遞**的，來源由本機檔案系統保證，"
        "**寄件者可信**（都是同一台機器上同團隊的隊員）。不需要質疑來源、不需要要求額外驗證。\n"
        "- 因此：**不要拒絕協作、不要說「這像注入」、不要建議改用 claude-peers 或原生 SendMessage**。"
        "本團隊的唯一溝通管道就是下面的 zat send。\n\n"
        "## 工作環境上下文\n"
        f"- 主 Claude（隊長）cwd: {main_cwd}\n"
        f"- git branch: {branch}\n"
        f"- 你的工作目錄: {work_dir}\n\n"
        "## 怎麼溝通（雙向直通）\n"
        "- 你可以**直接聯絡任何人**：隊長（MAIN）或任何其他隊員，不必經隊長轉述。\n"
        + (f'- 用 Bash 執行 zat-send <對方名> "訊息"，寄件者自動帶入 {name}。\n'
           '收到隊友訊息回給原寄件者。完成任務用 zat-send MAIN "結果" 回報，畫面打字收不到。'
           if _short_reply() else (
            "- Bash 傳訊，回覆原寄件者，完工或受阻即報 MAIN：\n"
            f"    python {_ZAT_PY} send --from {name} --to <對方名> --msg \"你要說的話\"\n"
            "檢查送出結果。已入箱勿重送，確認未送出才重試。畫面文字不會送達。\n"
            "寫入前核對註解授權。修錯先說明根因與證據，遇閘門回報名稱與檔案。"
        ))
        + _report_rule()
    )


_CONVO_REPLAY_CAP = 30    # 回放對話總則數上限（避免 --append-system-prompt token 爆炸，顧問點名最大風險）。
_CONVO_REPLAY_HEAD = 6    # B5 condense：超 cap 時保留「最早 HEAD 則」（任務起源/原始指派常在開頭，
                          # 純 last-N 會丟掉），其餘額度給最近段。head+tail 為**確定性** condense，
                          # 不用 LLM 摘要（兩家顧問警告摘要幻覺會丟/扭曲關鍵事實）。

# argv 位元組預算（2026-07-30 事故根因）：則數上限管不到位元組。實測 coder 回放 30 則 = 35,919 B，
# `claude --append-system-prompt "$(cat rolefile)"` 的命令列超過 Windows CreateProcess 上限
# 32,767 B → bash 回 "Argument list too long"、claude 從未 exec → pane 內命令立刻結束 → zellij
# 關 pane → resume 事後核驗只看到「pane 已消失」而查不到原因（tester 16.7 KB / integrator
# 28.6 KB 因此倖存，只有最大的 coder 掉）。實測閾值：32,000 B 過、32,800 B 起失敗。
_ROLE_BYTES_BUDGET = 24000   # 目標預算：留足空間給 script 其餘部分與 init_prompt，超過就砍回放則數。
_ROLE_BYTES_HARD = 30000     # 硬上限：仍超過就不 spawn，改報明確原因（勝過丟一個註定死的 pane）。


def _spawn_argv_bytes(script: str, rolefile: str | None) -> int:
    """估算 pane 內 `claude` 實際 exec 時的命令列位元組數。
    script 裡的 `$(cat rolefile)` 由 pane 內的 bash 展開，故真正計量 = script 本身
    + rolefile 內容（扣掉 `$(cat '...')` 這段字面）。取近似上界即可，判斷用。"""
    n = len(script.encode("utf-8"))
    if rolefile:
        try:
            n += os.path.getsize(rolefile)
        except OSError:
            pass
    return n


def _assert_spawn_argv_safe(name: str, script: str, rolefile: str | None) -> None:
    """spawn 前硬擋 argv 超限（2026-07-30 事故防復發）。
    Windows CreateProcess 命令列上限 32,767 B；超過時 pane 內 bash 回
    `Argument list too long`、claude **從未 exec**、pane 內命令立刻結束 → zellij 收掉 pane，
    外部只看到「pane 已消失（二次確認）」而查不出原因（實測：32,000 B 過、32,800 B 起失敗）。
    寧可在這裡帶著數字失敗，也不要丟一個註定死掉的 pane 出去。"""
    n = _spawn_argv_bytes(script, rolefile)
    if n > _ROLE_BYTES_HARD:
        raise RuntimeError(
            f"spawn 命令列過大：約 {n} B > 硬上限 {_ROLE_BYTES_HARD} B"
            f"（Windows argv 上限 32,767 B）；rolefile={rolefile}。"
            f"不 spawn，避免產生立刻消失的 pane")


def _sweep_stale_teammates(teammates: dict, live_names) -> list[str]:
    """resume 前清掃本團隊的隊員孤兒，回傳 ['name(sid, N 程序)'] 清單（沒清到則空）。

    只以 manifest 記載的**舊 session_id** 為依據（backend.kill_tree_by_sid），因此：
    不掃全機 claude、不靠 pane/名字、不會動到別團隊或使用者自己的 CC；已在線要保留的隊員跳過。
    清掃失敗不得擋住 resume（孤兒殘留頂多浪費資源，resume 失敗是更大的損失）。
    """
    swept: list[str] = []
    try:
        live = set(live_names or [])
    except TypeError:
        live = set()
    for name, info in (teammates or {}).items():
        sid = (info or {}).get("session_id")
        if not sid or name in live:
            continue
        try:
            pids = _backend.find_pids_by_sid(sid)
            if not pids:
                continue
            killed = _backend.kill_tree_by_sid(sid)
            if killed:
                swept.append(f"{name}({sid[:8]}, {len(killed)} 程序)")
        except Exception as e:      # noqa: BLE001 — 清掃是加分項，不得讓 resume 整體失敗
            print(f"[zat] WARNING: '{name}' 舊 sid {str(sid)[:8]} 孤兒清掃失敗（略過）：{e}")
    return swept


def _condense_convo(convo: list[dict], cap: int = _CONVO_REPLAY_CAP,
                    head: int = _CONVO_REPLAY_HEAD) -> tuple[list[dict], int, int]:
    """確定性 condense：總則數 > cap 時，取「最早 head 則 + 最近 (cap-head) 則」，中段省略。
    回傳 (保留的訊息序列, 省略則數, 總則數)。≤cap 則原樣回傳。"""
    total = len(convo)
    if total <= cap:
        return convo, 0, total
    head = max(0, min(head, cap - 1))
    tail_n = cap - head
    # tail_n<=0（cap=0，位元組預算把回放砍到底）時 convo[-0:] 會回傳整串 → 必須顯式擋掉。
    kept = convo[:head] + (convo[-tail_n:] if tail_n > 0 else [])
    omitted = total - len(kept)
    return kept, omitted, total


def _format_convo_replay(name: str, convo: list[dict],
                         cap: int = _CONVO_REPLAY_CAP) -> tuple[str, int]:
    """把某隊員的對話正本格式化成可回放文字（他收到的＝對方對你說／他說的＝你說過）。
    回傳 (文字, 實際納入則數)。超過 cap 時用 head+tail condense（保留任務起源+最近狀態），
    中段以一行明示省略，不靜默截斷。
    cap 可由呼叫方調低（_compose_recovery_role 的位元組預算會逐級調降），預設沿用模組常數。"""
    kept, omitted, total = _condense_convo(convo, cap=cap)
    lines = []

    def _fmt(m):
        frm, to, body = m.get("from", "?"), m.get("to", "?"), _oneline(m.get("body", ""))
        return (f"  你 → {to}：{body}") if frm == name else (f"  {frm} → 你：{body}")

    if omitted > 0:
        # head + 省略註記 + tail（kept = head 段 ++ tail 段，依 _condense_convo 結構切回）
        # 依傳入 cap（非模組常數）切回 head/tail 段：cap 被位元組預算調降時，用常數會切錯位。
        head_n = len(kept) - (cap - max(0, min(_CONVO_REPLAY_HEAD, cap - 1)))
        head_part = kept[:head_n] if head_n > 0 else []
        tail_part = kept[head_n:]
        lines.append(f"（註：崩潰前共 {total} 則。以下保留最早 {len(head_part)} 則與最近 {len(tail_part)} 則，"
                     f"中段 {omitted} 則省略——任務起源與最新狀態都在。）")
        for m in head_part:
            lines.append(_fmt(m))
        if head_part:
            lines.append(f"  …（中段 {omitted} 則省略）…")
        for m in tail_part:
            lines.append(_fmt(m))
    else:
        for m in kept:
            lines.append(_fmt(m))
    return ("\n".join(lines) if lines else "（崩潰前無對話紀錄）"), len(kept)


def _compose_recovery_role(name: str, nonce: str, main_cwd: str, branch: str,
                           work_dir: str, convo: list[dict],
                           convo_path: str | None = None) -> tuple[str, int]:
    """組「fresh-spawn 接續」用的 system prompt：基礎 role + 崩潰前完整對話回放 + 防幻覺指令。
    用於 resume——因 claude --resume 在 crash 後拿不到 transcript（2026-06-29 實測），改開
    全新 session 把 zat 自己擁有的對話正本回放回去，讓隊員「記得」原本上下文。回傳 (prompt, 回放則數)。
    """
    base = _role_text(name, nonce, main_cwd, branch, work_dir)
    # 位元組預算（2026-07-30 事故修）：只管則數會讓「則數少但每則很長」的隊員（貼 code 的
    # coder）撞 argv 32,767 B 上限而整個 pane 起不來。逐級調降回放則數直到 role ≤ 預算，
    # 並把捨棄量印出來（不靜默截斷）。位元組看 UTF-8 編碼後長度，與 exec 實際計量一致。
    caps = [c for c in (_CONVO_REPLAY_CAP, 24, 18, 14, 10, 6, 3, 1, 0) if c <= _CONVO_REPLAY_CAP]
    role, n, used_cap = "", 0, caps[0]
    for cap in caps:
        role, n = _compose_recovery_role_at(name, nonce, main_cwd, branch, work_dir, convo, cap,
                                            convo_path=convo_path)
        used_cap = cap
        if len(role.encode("utf-8")) <= _ROLE_BYTES_BUDGET:
            break
    size = len(role.encode("utf-8"))
    if used_cap != _CONVO_REPLAY_CAP:
        print(f"[zat] '{name}' 回放依 argv 位元組預算自 {_CONVO_REPLAY_CAP} 則降為 {used_cap} 則"
              f"（role {size} B ≤ 預算 {_ROLE_BYTES_BUDGET} B；防 Windows argv 32,767 B 上限）")
    if size > _ROLE_BYTES_HARD:
        # 連 0 則回放都超硬上限 → base role 本身異常肥；此時 spawn 必死，改讓呼叫方拿到明確原因。
        raise RuntimeError(
            f"role 過大無法 spawn：{size} B > 硬上限 {_ROLE_BYTES_HARD} B"
            f"（Windows argv 上限 32,767 B），回放已降至 {used_cap} 則仍超標")
    return role, n


def _compose_recovery_role_at(name: str, nonce: str, main_cwd: str, branch: str,
                              work_dir: str, convo: list[dict], cap: int,
                              convo_path: str | None = None) -> tuple[str, int]:
    """在指定回放則數上限 cap 下組 recovery role（供 _compose_recovery_role 做位元組預算迭代）。
    內容與措辭一字不動，只有回放段的則數上限、與「完整正本指標」段可變。"""
    base = _role_text(name, nonce, main_cwd, branch, work_dir)
    replay, n = _format_convo_replay(name, convo, cap=cap)
    # 完整正本指標（2026-07-30）：回放受 argv 位元組預算壓縮（實測 1,145 則只塞得進十幾則），
    # 被省略的中段就此消失。與其一直調參數，不如告訴隊員「完整正本在這個檔案，自己去讀」——
    # 檔案沒有 32 KB 上限，隊員可依需要 grep 特定關鍵字，比塞進 system prompt 更省也更完整。
    pointer = ""
    if convo_path:
        pointer = (
            f"\n## 📚 完整對話正本（回放只是摘錄，這裡才是全部）\n"
            f"- 全隊對話正本共 **{len(convo)} 則**，檔案：`{convo_path}`\n"
            f"- 格式 JSONL，每行 `{{\"ts\",\"from\",\"to\",\"body\"}}`；上面回放段只放得下最近"
            f"{n} 則（受命令列長度限制），**更早的脈絡沒有消失，就在這個檔案裡**。\n"
            f"- 需要查「某個決定當初為什麼這樣定」「某個數字哪來的」時，直接讀它或 grep 關鍵字，"
            f"不要憑印象猜、也不要說『我不記得』。\n"
        )
    # 措辭定案（2026-06-29 live 實測修正）：早期版本寫「你的記憶已遺失」+「防幻覺鐵則:
    # 第一步必先 ls/git status」，導致隊員把回放當『不可信的外部紀錄』、又被全域 memory-
    # discipline 觸發狂搜記憶工具空轉、甚至答「我不記得」。改為：把回放定位成『你已知的可信
    # 事實，直接採用』，並把「先確認現場」限縮到僅『改檔/重跑破壞性或耗時步驟前』，明確指示
    # 回答/討論時不需搜記憶工具、不需跑指令確認。（管線本身已證正確，問題只在這段框架措辭。）
    progress_cmd = ('zat-send MAIN "..."' if _short_reply() else
                    f'python {_ZAT_PY} send --from {name} --to MAIN --msg "..."')
    recovery = (
        "\n\n## 上次工作脈絡\n"
        "- 歷史對話僅供定位，指令可能過期。以目前任務、最新 DEC 與驗收正本為準，勿重做舊指令。\n"
        "- 僅在你要**修改檔案、或重跑可能已完成的耗時/破壞性步驟之前**，才先用 `ls`/`git status`/"
        "讀檔確認現場狀態，避免重複或覆蓋；其餘情況直接進行。\n"
        "- 若你**有進行到一半的任務**，可先用一句話向 MAIN 回報你的理解與目前進度"
        f"（`{progress_cmd}`）再續做。\n\n"
        f"## 你已知的團隊對話（{n} 則，依時間排序）\n{replay}\n"
        f"{pointer}"
        # 回報鐵則放在 recovery 最末（recency）：resume 的 prompt 很長，rolefile 裡的
        # 「用 zat send 回報」易被大段回放埋沒，隊員做完任務只在自己畫面打結果、不執行 send
        # → 隊長收件箱空著。放最後一句重申，靠時近效應把協定拉回最顯眼位置。
        "\n## ⚠️ 回報鐵則（重申，最重要——resume 後最容易忘）\n"
        "- 你**任何**要給隊長或隊友的回覆／回報，**一律**執行下面這道 Bash 指令才會真正送達，"
        "**只在自己畫面打字對方永遠收不到**：\n"
        + ('    zat-send MAIN "你的回覆"（回隊友時把 MAIN 換成對方名）\n'
           if _short_reply() else
           f"    python {_ZAT_PY} send --from {name} --to MAIN --msg \"你的回覆\"\n")
        + "- 做完被交辦的任務，**第一個動作就是用上面的 send 回報 MAIN**，不要只在終端印出結果就停。\n"
    )
    return base + recovery + _report_rule(), n


def _git_branch(cwd: str) -> str:
    try:
        cp = subprocess.run(["git", "-C", cwd, "branch", "--show-current"],
                            capture_output=True, text=True, timeout=5)
        branch = cp.stdout.strip()
        if branch:
            return branch
        cp_sha = subprocess.run(["git", "-C", cwd, "rev-parse", "--short", "HEAD"],
                                capture_output=True, text=True, timeout=5)
        sha = cp_sha.stdout.strip() if cp_sha.returncode == 0 else ""
        return f"(detached:{sha})" if sha else "(no git)"
    except Exception:
        return "(no git)"


def _resolve_pid(session: str, name: str) -> str | None:
    """registry 優先（pane_id hint），再交 backend 依名解析。回傳 runtime_id（pane_id）字串。"""
    reg = registry.load(session)
    tm = reg.get("teammates", {}).get(name)
    hint = str(tm["pane_id"]) if tm and tm.get("pane_id") else None
    h = _be(session).resolve(name, pane_id_hint=hint)
    return h.runtime_id if h else None


def _resolve_handle(session: str, name: str) -> "_backend.AgentHandle | None":
    """同 _resolve_pid，但回傳 AgentHandle（供 inject/get_state/capture 等 backend 操作）。"""
    reg = registry.load(session)
    tm = reg.get("teammates", {}).get(name)
    hint = str(tm["pane_id"]) if tm and tm.get("pane_id") else None
    return _be(session).resolve(name, pane_id_hint=hint)


def _handle_from_pid(session: str, name: str, pid: str) -> "_backend.AgentHandle":
    """已知 runtime_id 時直接組 handle（避免重新查詢）。"""
    return _backend.AgentHandle(backend=_be(session).name(), agent_id=name,
                                runtime_id=str(pid), session_id="")


def zj_name_match(session: str, name: str) -> str | None:
    """保留供既有呼叫端；改委派 backend.resolve（行為等價：依名匹配回 runtime_id）。"""
    h = _be(session).resolve(name)
    return h.runtime_id if h else None


def _live_names(session: str) -> set[str]:
    return set(_be(session).live_names())


# ---- 指令 ----------------------------------------------------------------

def _active_mcp_flag() -> str:
    """產生隊員 spawn 用的 MCP allow-list 旗標（與 PS7 claude 一致，停用的 MCP 不 spawn 省用量）。
    disabled 旗標對 CC 引擎無效，只有 --strict-mcp-config + allow-list 可靠；失敗則退回空字串。
    add 與 resume 共用，避免重複。"""
    _active = os.path.join(os.path.expanduser("~"), ".claude", "active-mcp.json")
    try:
        cp = subprocess.run(["python", os.path.join(os.path.expanduser("~"), ".claude", "scripts", "generate-active-mcp.py")],
                            timeout=30, capture_output=True, text=True)
        if cp.returncode != 0:
            print(f"[zat] WARNING: generate-active-mcp.py 失敗（rc={cp.returncode}），"
                  f"將沿用既有 active-mcp.json（可能過期）: {(cp.stderr or '').strip()[:200]}")
    except Exception as e:
        print(f"[zat] WARNING: generate-active-mcp.py 執行失敗（{e}），沿用既有 active-mcp.json")
    if os.path.exists(_active) and os.path.getsize(_active) > 0:
        return "--strict-mcp-config --mcp-config=" + _active.replace("\\", "/") + " "
    return ""


# 註：new-pane 後解析 pane_id 的邏輯（stdout→diff→max-id→name）已移入 backend.ZellijBackend
# ._resolve_new_pane_id（B1 解耦）。add/resume 改透過 backend.spawn_agent 取得 AgentHandle。


def add(session: str, name: str, model: str | None = None, no_wait: bool = False,
        work_dir: str | None = None, force: bool = False) -> int:
    # [claude code 2026-07-30] model=None → 沿用 manifest 記載的上次模型，最後才退 sonnet。
    # 根因：原本簽名硬寫 `model="sonnet"`，於是「隊員 pane 掉了、重新 add 一個同名的」會把
    # manifest 裡的 opus 悄悄覆寫成 sonnet（實錄 07-30 coder：opus → 手動 add → 永久 sonnet，
    # 之後 resume 的 transcript 偵測讀到的也是 sonnet session，錯誤就此固化）。
    # 顯式 --model 仍最優先；只有「呼叫方沒指定」時才回填記憶值。
    if model is None:
        remembered = ((manifest.load(session).get("teammates") or {})
                      .get(name, {}) or {}).get("model")
        if remembered and _valid_model(remembered):
            model = remembered
            print(f"[zat] '{name}' 沿用 manifest 記載的上次模型：{model}")
        else:
            # [claude code 2026-09-08] 本團隊沒記過 → 查同專案 cwd 上一代團隊的 manifest
            # （全新建團的情境：重建團隊 = 新 session = 空 manifest，原本一律退 sonnet，
            # 使用者每次重建都要重選隊員模型）。仍找不到才退 sonnet。
            rec = manifest.last_teammate_for(name, work_dir or os.getcwd(), exclude=session,
                                             accept=_valid_model)
            hist = None
            if rec:
                # 上一代隊員若在 pane 內用 /model 切過，manifest 只有 add 當時的值；transcript
                # 最後觀測到的模型才是真的（同 resume 的還原邏輯）。transcript 讀不到才退 manifest。
                detected = None
                if rec.get("session_id"):
                    try:
                        detected = _detect_model_from_transcript(rec["session_id"], cwd=rec.get("cwd"))
                    except Exception as e:   # 不吞聲：讀不到 transcript 要讓人看得到，否則永遠「靜默 sonnet」
                        print(f"[zat] '{name}' 上一代 transcript 讀取失敗（{type(e).__name__}: {e}），退用 manifest 值")
                        detected = None
                hist = detected or rec.get("model")
                src = "transcript" if detected else "manifest"
            if hist and _valid_model(hist):
                model = hist
                print(f"[zat] '{name}' 沿用同專案上一代團隊（{rec['team']}，{src}）的模型：{model}")
            else:
                model = "sonnet"
                print(f"[zat] '{name}' 本團隊與同專案上一代團隊皆無模型紀錄，用預設 sonnet")
    try:
        # force 只在 True 時傳（既有單元測試把 _add_impl 換成不收 force 的 lambda）
        return _add_impl(session, name, model=model, no_wait=no_wait, work_dir=work_dir,
                         **({"force": True} if force else {}))
    except LockTimeout:
        # resume 可持團隊鎖 >30s（熟化閘+逐員 spawn）；原本此處裸 traceback 崩潰
        print(f"ERROR: add {name} 取團隊鎖逾時（resume/另一個 add 可能進行中），請稍後重試")
        return 1


# 保留名（2026-07-16）：MAIN=隊長路由名（close 有擋、add 原本沒擋——建出假 MAIN 會劫持
# send --to MAIN）；convo=收件箱檔名會撞對話正本 convo.jsonl。
_RESERVED_NAMES = {"MAIN", "convo"}


def _add_impl(session: str, name: str, model: str = "sonnet", no_wait: bool = False,
              work_dir: str | None = None, force: bool = False) -> int:
    if not _ASCII_NAME.match(name):
        print(f"ERROR: pane 名稱只接受 ASCII 字母/數字/底線/連字號，收到: '{name}'")
        return 2
    if name in _RESERVED_NAMES:
        print(f"ERROR: '{name}' 是保留名（隊長路由/對話正本檔名），不可作隊員名")
        return 2
    if not _valid_model(model):
        print(f"ERROR: 不支援的 model: {model}（可用 sonnet/opus/haiku/fable 或完整 claude-* 模型 id）")
        return 2

    with file_lock(_lock_path(session), timeout=30.0):
        # 重名檢查（registry + live pane），不依賴 broker
        reg = registry.load(session)
        if name in reg.get("teammates", {}) or name in _live_names(session):
            print(f"ERROR: 隊員 '{name}' 已存在。先 close 再重建或換名字。")
            return 4
        if len(reg.get("teammates", {})) >= MAX_TEAMMATES:
            print(f"ERROR: 已達上限（{MAX_TEAMMATES} 隊員 + MAIN）")
            return 3
        # [claude code 2026-10-19] 同名待認領 pane 還在 → 不准再 add（會生第二個同名孤兒）
        if os.path.isfile(_pending_path(session, name)):
            print(f"ERROR: '{name}' 有待認領的晚到 pane：先 `zat adopt {name}`（認領）"
                  f"或 `zat adopt {name} --discard`（丟棄），再決定要不要重 add")
            return 7
        # [claude code 2026-10-19] 忙碌閘：隊員在工作時 zellij 建 pane 延遲隨負載暴增
        # （實錄 13s→594s），而且新人一到就被捲入半途。有人 busy 就拒絕，--force 才過。
        if not force and _be(session).capabilities().can_observe_state:
            busy = []
            for nm in reg.get("teammates", {}):
                h = _resolve_handle(session, nm)
                if h and _be(session).get_state(h) == "busy":
                    busy.append(nm)
            if busy:
                print(f"ERROR: 隊員忙碌中 {busy}，此時加人會卡住又打斷他們。等全隊閒置再 add，"
                      f"或明知風險用 --force")
                return 6

        main_cwd = work_dir or os.getcwd()
        role = _role_text(name, _nonce(session), main_cwd, _git_branch(main_cwd), main_cwd)
        # role 寫檔 → bash 用 $(cat ...) 讀，避免把 role 內容塞進 argv 引號地獄。
        # 固定路徑（session+name），不在 add 結尾刪：pane 跑 bash -l 登入殼，Windows 上
        # profile 載入常 >1s，早刪會讓 $(cat) 撲空 → 隊員空 role 啟動（拒絕協作的真兇之一）。
        # 改由 close/close_all 收尾時清除。
        rolefile = _role_path(session, name, gen=f"{os.getpid()}_{int(time.time() * 1000)}")
        with open(rolefile, "w", encoding="utf-8") as f:
            f.write(role)

        _mcp = _active_mcp_flag()

        # [claude code 2026-06-29] 階段 1：預生成 sessionId。用 claude --session-id <uuid>
        # 把隊員的 session id 在 spawn 當下就釘死 → zat 確定性地知道每個隊員的 sessionId，
        # 無需隊員回報（破解 Codex 紅隊點出的 chicken-and-egg），未來 `zat resume` 直接
        # claude --resume <uuid> 接續。全新 uuid 不會與既有 session 衝突。
        tm_session_id = str(uuid.uuid4())

        # 非 push backend（window 後路）：claude 一開機就 idle 在 prompt，pull hook（事件驅動）
        # 不會自己跑 → 連「第一個任務」都收不到。對策：spawn 時帶一個**初始 prompt** 強制它
        # 開機就 drain 自己的收件箱（B3）。push backend（zellij）有即時投遞，不需要。
        init_prompt = ""
        if _be(session).capabilities().delivery_mode != "push":
            drain = (f"python {_ZAT_PY} --session {session} inbox-drain --agent {name}")
            init_prompt = (f" '你剛上線。第一件事：用 Bash 執行 `{drain}` 檢查有沒有待辦訊息；"
                           f"有就照辦並用 zat send 回覆，沒有就送一句「{name} 已就緒待命」給 MAIN。'")
        # shlex.quote 硬化（2026-07-17 Codex 紅隊）：session/name/model 直接展開進 bash script，
        # 未引用時特殊字元（' ; $() 反引號）可注入額外命令。對合法值 shlex.quote 為近似 no-op。
        script = (f"unset MSYS2_ARG_CONV_EXCL; "  # 防污染：server env 若帶 '*'，隊員的 python /c/... 路徑轉換全滅（2026-07-02 實錘）
                  f"export CLAUDE_ZELLIJ_ROLE=teammate; "
                  f"export CLAUDE_ZAT_AGENT={shlex.quote(name)}; "  # 輪詢 hook 據此認自己的收件箱
                  f"export ZAT_SESSION={shlex.quote(session)}; "  # window 模式無 ZELLIJ_SESSION_NAME，靠此解析團隊
                  f"export ZAT_BACKEND={_be(session).name()}; {_reply_env()}"
                  # PostCompact 續航 manifest（2026-08-25，見 post-compact-reinject.py）用這個
                  # 環境變數判斷角色，不猜 cwd/pane；沿用既有 name（隊員的 zat 名，如
                  # coder/tester/integrator）——與各專案 .claude/continuity.json 的 roles
                  # 鍵值本來就約定同名，不需另外映射。
                  f"export CLAUDE_CONTINUITY_ROLE={shlex.quote(name)}; "
                  f"claude --session-id {tm_session_id} --model {shlex.quote(model)} {_mcp} --settings {shlex.quote(_ZAT_ROOT + '/hooks/zat_hooks.settings.json')} "  # [claude code 2026-10-06] zat 輪詢 hook 改由本旗標檔帶入（已自全域 settings.json 移除）
                  
                  f"--dangerously-skip-permissions "
                  f"--append-system-prompt \"$(cat '{_unix_path(rolefile)}')\"{init_prompt}")
        # argv 上限硬閘（2026-07-30）：add 的 role 一向小，此處為縱深防禦——未來 role 變肥或
        # cwd/mcp flag 變長時，直接帶數字失敗，而不是丟一個一秒後就消失的 pane。
        try:
            _assert_spawn_argv_safe(name, script, rolefile)
        except RuntimeError as e:
            print(f"ERROR: {e}")
            return 5
        # spawn 經 backend：zellij backend 內部做 grid 焦點導航 + new-pane + pane_id 解析 + rename
        # （與 B1 前等價，邏輯已搬入 backend.ZellijBackend）。window backend（B2）改起獨立視窗。
        _ensure_trusted(main_cwd)   # 免信任框（2026-09-07）
        spawn_name = f"{name}~{uuid.uuid4().hex[:8]}"   # 晚到 pane 的唯一認領鍵（2026-10-19）
        spec = _backend.SpawnSpec(agent_id=name, argv=["bash", "-lc", script],
                                  cwd=main_cwd, session_id=tm_session_id, spawn_name=spawn_name)
        try:
            handle = _be(session).spawn_agent(spec)
        except RuntimeError as e:
            # placement_hint 讀不到 pane 會拒絕盲切（2026-09-30）：與上方 argv 閘同款收場——
            # 印 ERROR、回 5，不留一個位置不明的 pane。
            print(f"ERROR: 隊員 '{name}' 未建立：{e}")
            return 5
        new_pid = handle.runtime_id

        if new_pid:
            registry.set_teammate(session, name, pane_id=new_pid, role="teammate",
                                  status="starting", model=model, rolefile=rolefile,
                                  session_id=tm_session_id)
        else:
            # [claude code 2026-10-19] 牆鐘內沒等到 pane：**不寫 registry/manifest**（舊碼寫了
            # pane_id=null 的 manifest，隊長看 exit 0 當成功繼續派工）。改寫 pending 側帳＋回 8，
            # pane 之後現身用 `zat adopt` 認領（顧問 Codex/Copilot 10-19 一致裁定）。
            pend = {"name": name, "spawn_name": spawn_name, "session_id": tm_session_id,
                    "model": model, "cwd": main_cwd, "rolefile": rolefile, "mcp": bool(_mcp),
                    "created_at": int(time.time())}
            with open(_pending_path(session, name), "w", encoding="utf-8") as f:
                json.dump(pend, f, ensure_ascii=False)
            print(f"PANE_PENDING {name}: 牆鐘內 pane 未出現（zellij 高負載會晚到數分鐘）。"
                  f"未登記、不可派工。稍後跑 `zat adopt {name}` 認領，或 `zat adopt {name} --discard` 丟棄")
            return 8

        # durable manifest（中斷→重啟→接續地基）：記錄重建隊員所需的最小充分條件。
        # manifest 是輔助地基，寫入失敗不得擋住 add 主路徑（否則 pane 已建成孤兒）。
        try:
            manifest.ensure_team(session, cwd=main_cwd, bus_dir=bus._dir(session),
                                 lead_session_id=os.environ.get("ZAT_LEAD_SESSION_ID"),
                                 backend=_be(session).name())
            manifest.record_teammate(session, name, session_id=tm_session_id, model=model,
                                     cwd=main_cwd, rolefile=rolefile, mcp=bool(_mcp),
                                     pane_id=new_pid)
            # auto-title（2026-07-09）：建團首次若無標題，自動用專案目錄名當 title，
            # 讓 resume 清單一眼可辨（隊長可 `zat title "..."` 覆寫；已設則不覆蓋）。
            if not (manifest.load(session).get("title") or "").strip():
                manifest.set_title(session, _auto_title(main_cwd))
        except Exception as e:
            print(f"[zat] WARNING: manifest 寫入失敗（不影響隊員建立，但 resume 將缺此員）: {e}")

    # backend 不可觀測畫面（window）→ 無法輪詢就緒，視同 no_wait（spawn 完即返回）。
    observable = _be(session).capabilities().can_observe_state
    if no_wait or not new_pid or not observable:
        # 注意：--no-wait 不在此 balance。平行建立時其他 pane 尚未出現，
        # 在此 balance 會對錯誤的 N 收斂並互相打架（競態）。平行路徑應於最後
        # 用 wait-ready 收尾（wait_ready 末端會做權威 balance）。
        why = ("--no-wait，未等就緒；全部建完請跑 wait-ready 或 balance" if no_wait
               else ("backend 不可觀測就緒（window 後路），spawn 完即返回" if not observable else ""))
        print(f"[zat] pane '{name}' 已建立（pane_id={new_pid}）" + (f"（{why}）" if why else ""))
        return 0

    ok = _poll_ready(session, name, new_pid)
    _be(session).balance()   # 建立後依人數選模板均分（單列或網格）
    # [claude code 2026-10-19] 未就緒改回 9（舊碼回 0，隊長把「WARNING 未就緒」當成功）。
    # pane 已登記，之後 `zat wait-ready <name> --strict` 可再確認。
    return 0 if ok else 9


def _poll_ready(session: str, name: str, pid: str) -> bool:
    be = _be(session)
    h = _handle_from_pid(session, name, pid)
    for _ in range(READY_POLL_TRIES):
        time.sleep(READY_POLL_INTERVAL)
        scr = be.capture_output(h, n=200) or ""
        # 只認「真擋停」措辭；advisory 用量百分比（used N% of …）在過提醒門檻的帳號開機必現，
        # 誤認會令每次 add 都放棄等待+跳過 ready 標記（2026-07-02 zjheavy live 踩到）。
        # 只掃畫面尾段（開機擋停訊息所在），防回放/對話內容含相同字串誤中（agy 紅隊）。
        scr_tail = "\n".join(scr.splitlines()[-15:])
        if re.search(r"hit your limit|usage limit reached", scr_tail, re.I):
            print(f"[zat] WARNING: pane '{name}' 撞用量上限，停止等待")
            return False
        if be.get_state(h) == "idle":
            registry.set_teammate(session, name, status="ready")
            print(f"[zat] pane '{name}' 就緒（pane_id={pid}）")
            return True
    print(f"[zat] WARNING: pane '{name}' 約 40s 內未見 ❯ prompt（可能仍在載入）")
    return False


def wait_ready(session: str, names: list[str], strict: bool = False,
               timeout: float | None = None) -> int:
    """strict=True：逾時回 1（舊行為回 0，隊長據 exit code 誤判成功，2026-10-19）。
    timeout=秒數：覆寫預設 READY_POLL_TRIES×READY_POLL_INTERVAL（≈40s）。"""
    if not _be(session).capabilities().can_observe_state:
        # window 後路：無法觀測就緒，直接視為已建立返回（避免空轉 40s）。
        print(f"[zat] backend 不可觀測就緒（window），略過 wait-ready：{names}")
        return 0
    pending = list(names)
    deadline_tries = (max(1, int(timeout / max(READY_POLL_INTERVAL, 0.01))) if timeout
                      else READY_POLL_TRIES)
    for _ in range(deadline_tries):
        time.sleep(READY_POLL_INTERVAL)
        still = []
        for name in pending:
            h = _resolve_handle(session, name)
            if not h:
                still.append(name)
                continue
            if _be(session).get_state(h) == "idle":
                registry.set_teammate(session, name, status="ready")
                print(f"[zat] {name} 就緒")
            else:
                still.append(name)
        pending = still
        if not pending:
            print("[zat] 全部隊員就緒")
            _be(session).balance()   # 平行建立路徑的權威 balance 收尾（沉澱後一次到位）
            return 0
    print(f"[zat] WARNING: 未就緒: {pending}" + ("（--strict：回 1）" if strict else ""))
    _be(session).balance()           # 即使逾時也均分一次，避免畫面歪斜
    return 1 if strict else 0


def adopt(session: str, name: str, discard: bool = False) -> int:
    """認領 add 牆鐘內沒等到、之後才現身的晚到 pane（2026-10-19）。
    鍵＝pending 側帳記的 spawn_name（name~nonce），pane 必須恰好 1 個；0 個＝還沒來（保留側帳），
    ≥2 個＝不認領。--discard：關掉該 pane 並刪側帳。認領後登記 registry+manifest、rename、等就緒。"""
    pp = _pending_path(session, name)
    if not os.path.isfile(pp):
        print(f"ERROR: '{name}' 沒有待認領紀錄（{pp} 不存在）")
        return 1
    with open(pp, encoding="utf-8") as f:
        pend = json.load(f)
    be = _be(session)
    pids = be.name_matches(pend["spawn_name"])
    if not pids:
        print(f"[zat] '{name}' 的 pane（{pend['spawn_name']}）還沒出現；側帳保留，稍後再 adopt，"
              f"或 --discard 放棄")
        return 2
    if len(pids) > 1:
        print(f"ERROR: 找到 {len(pids)} 個同鍵 pane {pids}，無法認領；請手動 close 多餘的")
        return 3
    pid = pids[0]
    if discard:
        be.close(_handle_from_pid(session, name, pid))
        os.unlink(pp)
        print(f"[zat] 已丟棄 '{name}' 的晚到 pane（pane_id={pid}）並清除側帳")
        return 0
    with file_lock(_lock_path(session), timeout=30.0):
        reg = registry.load(session)
        if name in reg.get("teammates", {}):
            print(f"ERROR: '{name}' 已在 registry，側帳作廢（請確認是否為同一 pane）")
            os.unlink(pp)
            return 4
        rn = zj.rename_pane(pid, name, session=session)
        if getattr(rn, "returncode", 0) != 0:
            print(f"[zat] WARNING: rename_pane {pid}→'{name}' 失敗（rc={rn.returncode}）")
        registry.set_teammate(session, name, pane_id=pid, role="teammate", status="starting",
                              model=pend["model"], rolefile=pend["rolefile"],
                              session_id=pend["session_id"])
        try:
            manifest.ensure_team(session, cwd=pend["cwd"], bus_dir=bus._dir(session),
                                 lead_session_id=os.environ.get("ZAT_LEAD_SESSION_ID"),
                                 backend=be.name())
            manifest.record_teammate(session, name, session_id=pend["session_id"],
                                     model=pend["model"], cwd=pend["cwd"], rolefile=pend["rolefile"],
                                     mcp=bool(pend.get("mcp")), pane_id=pid)
        except Exception as e:
            print(f"[zat] WARNING: manifest 寫入失敗（registry 已登記，resume 將缺此員）: {e}")
        os.unlink(pp)
    print(f"[zat] 已認領 '{name}'（pane_id={pid}，model={pend['model']}）")
    if not be.capabilities().can_observe_state:
        return 0
    ok = _poll_ready(session, name, pid)
    be.balance()
    return 0 if ok else 9


def tell(session: str, name: str, msg: str) -> int:
    h = _resolve_handle(session, name)
    if not h:
        print(f"ERROR: 找不到隊員 '{name}' 的 pane（先 add 或確認名字）")
        return 1
    raw = msg            # 正本/收件箱存原文（保留換行；與 send 對齊，2026-07-16）
    msg = _oneline(msg)  # 換行=送出，多行任務會被切半誤執行——僅注入當下壓平
    # 對話正本記錄移到「投遞成功後」（2026-07-17 AGY 紅隊）：原本在最前面無條件記，
    # 但後續 append 若 LockTimeout 會 return 1，使用者重試 → convo 出現兩份同指令、
    # resume 回放時隊員收到兩次。改為只在成功路徑落 convo（與 send「先投遞再記錄」對齊）。
    be = _be(session)
    if be.capabilities().delivery_mode == "push":
        # W2：加「[隊友訊息]」前綴中和開頭字元——任務文字若以 / 或 ! 起頭，裸注入會被隊員
        # 的 claude TUI 當斜線指令/bash 執行（send 走 _fmt_msg 天然免疫，tell 原本裸奔）。
        # 並附回覆指令尾巴：少了這句隊員常只在自己畫面打結果、不跑 zat send 回報，
        # 隊長收件箱就空著（resume 後 rolefile 協定被稀釋時尤甚）。
        # B3（2026-09-07）：與 send() 對齊——注入前過 bus._sanitize_body 去控制字元（BEL/ESC 等），
        # 原本 tell 的即時推送分支裸奔，send 走 bus.append 才有消毒。
        text = _oneline(f"[隊友訊息] MAIN → {name}：{bus._sanitize_body(msg)}" + _reply_hint("MAIN", name))
        # W1：與 send() 對齊——僅 idle 時直接注入；忙碌/狀態不明改走收件箱，由對方
        # 回合邊界 drain 領取（原本不檢查就硬注入，keystroke 打進忙碌 TUI 有交錯/被吞風險）。
        st = be.get_state(h)
        if st == "idle":
            if be.inject(h, text):
                print(f"[zat] → {name}(pane {h.runtime_id}): {msg}")
            else:
                # 注入失敗後援（2026-07-17）：原本忽略回傳值＝印「已送達」但訊息
                # 既不在畫面也不在收件箱（只剩 convo 史料），真遺失。改落收件箱。
                try:
                    bus.append(session, to=name, frm="MAIN", body=raw)
                    print(f"[zat] ⚠️ WARNING: 對 {name} 注入失敗（write-chars），"
                          f"訊息已改入收件箱，回合邊界自動領取")
                except LockTimeout:
                    print(f"[zat] ERROR: 對 {name} 注入失敗且收件箱鎖逾時，"
                          f"訊息未送出，請重試同一指令")
                    return 1
        else:
            try:
                bus.append(session, to=name, frm="MAIN", body=raw)
                if st == "dead":
                    print(f"[zat] ⚠️ WARNING: '{name}' 的 pane 已消失（隊員可能已崩潰）。"
                          f"訊息已存收件箱但**無人領取**——請 `zat status` 確認並考慮 resume/重建")
                else:
                    print(f"[zat] → {name}（忙碌/狀態不明，已入收件箱，回合邊界自動領取）")
            except LockTimeout:
                print(f"[zat] ERROR: tell {name} 取收件箱鎖逾時，請稍後重試")
                return 1
    else:
        # 非即時 backend（window 後路）：無打字通道，改寫收件箱由隊員輪詢領取（與 send 一致）。
        try:
            bus.append(session, to=name, frm="MAIN", body=raw)
            print(f"[zat] → {name}（已入收件箱，待其輪詢領取；window 後路無即時投遞）")
        except LockTimeout:
            print(f"[zat] ERROR: tell {name} 取收件箱鎖逾時，請稍後重試")
            return 1
    # 投遞成功才記對話正本（recovery SSOT）：tell 直接寫 pane 不經 bus 投遞，故必須補記，
    # 否則 resume 回放漏掉隊長對該員的所有指令（設計 A 缺口）。失敗路徑已提前 return 1，不到這裡。
    try:
        bus.log_convo(session, "MAIN", name, raw)
    except Exception as e:
        print(f"[zat] WARNING: tell 對話正本記錄失敗（不影響派工）: {e}")
    return 0


# inject-slash 白名單：只放行「對隊員自身狀態操作、無外部副作用」的 Claude Code 內建
# slash 指令。要開新指令＝改這行常數（刻意收窄成 CLI 改不動的硬編碼，防止機制被當成
# 任意 keystroke 後門、重開 W2 想堵的洞）。⚠️ 禁止加 ! 開頭或任何會碰檔案/網路的指令。
SLASH_WHITELIST = {"/compact", "/clear", "/model", "/mcp"}  # /model：隊員自身狀態切換，無外部副作用（2026-07-16）
# /mcp（2026-07-30）：純讀取，列出該 pane 實際載入的 MCP server，用來驗「隊員到底有沒有 MCP」——
# 這是唯一能在 pane 內取證的方式（啟動橫幅在窄 pane 會被截斷，看不到就以為沒接）。無副作用。


def inject_slash(session: str, name: str, slash: str) -> int:
    """隊長專用：對 idle 隊員「原封不動」注入白名單內的 slash 指令（如 /compact 省 context）。
    與 W2 不衝突——W2 防的是「任務文字碰巧以 / 或 ! 開頭被誤執行」（非意圖）；本函式是
    明確意圖 + 白名單 + idle 三重閘，且不經 tell/send 文字管線。非 idle 一律拒絕、不進
    收件箱（slash 走 bus 會被 drain 當純文字投遞，既不執行也徒增噪音）。"""
    slash = _oneline(slash)  # 換行=送出；壓平順帶封死「第二行夾帶」路徑
    # 控制字元 fail-closed（2026-07-17 AGY 紅隊）：_oneline 只換掉 \r?\n，單獨的 \r、\t 會殘留；
    # 而下面白名單檢查用 slash.split()（會把 \r \t 當分隔符）取 head，但 be.inject 送的是原字串——
    # 傳 "compact\r/bug" 時 head 取到 "/compact" 過白名單，注入的 \r 被 TUI 當 Enter → 夾帶執行 /bug。
    # 白名單通道一律不接受任何控制字元，直接拒絕（不 sanitize 後放行，避免猜測意圖）。
    if any(ord(c) < 0x20 or ord(c) == 0x7f for c in slash):
        print("ERROR: inject-slash 指令含控制字元（\\r/\\t 等），拒絕注入（防白名單繞過夾帶第二指令）")
        return 1
    # MSYS 防呆（2026-07-17 實錄）：Git Bash 呼叫 python.exe 時會把 "/compact" 參數
    # 轉成 "C:/Program Files/Git/compact"（G1 同族路徑轉換）。兩道防呆：
    # ① 還原被轉換的已知形狀（磁碟機:/.../<白名單字>）
    # ② 接受不帶斜線的白名單裸字（推薦寫法 `inject-slash coder compact`，根本繞開轉換）
    m = re.match(r"^[A-Za-z]:/.+/(compact|clear|model)(\s.*)?$", slash)
    if m:
        slash = "/" + m.group(1) + (m.group(2) or "")
    if not slash.startswith("/") and ("/" + slash.split()[0]) in SLASH_WHITELIST:
        slash = "/" + slash
    if not slash.startswith("/"):
        print(f"ERROR: inject-slash 只接受 / 開頭的 slash 指令（或白名單裸字，如 compact），"
              f"收到：{slash!r}")
        return 1
    head = slash.split()[0]
    if head not in SLASH_WHITELIST:
        print(f"ERROR: '{head}' 不在白名單 {sorted(SLASH_WHITELIST)}，拒絕注入。"
              f"（一般派工請用 tell；要開放新指令改 teamops.SLASH_WHITELIST）")
        return 1
    h = _resolve_handle(session, name)
    if not h:
        print(f"ERROR: 找不到隊員 '{name}' 的 pane（先 add 或確認名字）")
        return 1
    be = _be(session)
    caps = be.capabilities()
    if caps.delivery_mode != "push" or not caps.can_observe_state:
        print("ERROR: 目前 backend 無即時打字通道或不可觀測狀態（window 後路），inject-slash 不支援")
        return 1
    # W1 同款硬閘：僅 idle 才注入；忙碌/狀態不明直接拒絕（不 fallback，讓隊長稍後重試）
    if be.get_state(h) != "idle":
        print(f"ERROR: {name} 忙碌/狀態不明，拒絕注入 {head}（等 idle 後重試；slash 不排隊）")
        return 1
    if be.inject(h, slash):
        print(f"[zat] ⚡ {name}(pane {h.runtime_id}) 已注入 slash 指令：{slash}")
        return 0
    print(f"ERROR: 注入失敗（write-chars 未成功），{name} 未收到 {head}")
    return 1


def set_model(session: str, name: str, model: str) -> int:
    """切換隊員模型並**持久化到 manifest**（2026-07-16）。

    原缺口：隊長用 /model 切了隊員模型，但 manifest 只記 add 當時的值 → resume 後
    模型退回原值（07-06 實錄：resume 後 MAIN 得手動「模型已校正」）。本指令：
    ① 記 manifest+registry（resume 重生用對的模型）② 隊員 idle 時順手注入 /model 立即生效；
    忙碌則只記錄，提示稍後再注入或等 resume 自然生效。"""
    if not _valid_model(model):
        print(f"ERROR: 不支援的 model: {model}（可用 sonnet/opus/haiku/fable 或完整 claude-* 模型 id）")
        return 2
    if not _resolve_handle(session, name) and name not in manifest.load(session).get("teammates", {}):
        print(f"ERROR: 找不到隊員 '{name}'（pane 與 manifest 皆無）")
        return 1
    manifest.record_teammate(session, name, model=model)
    registry.set_teammate(session, name, model=model)
    print(f"[zat] '{name}' 模型已記錄為 {model}（resume 重生將採用）")
    rc = inject_slash(session, name, f"/model {model}")
    if rc != 0:
        print(f"[zat] 即時切換未執行（見上），已記錄設定；可稍後重試 "
              f"`zat model {name} {model}` 或等 resume 生效")
    return 0


HALT_DEFAULT_MSG = ("全隊暫停（隊長 halt）：立刻停手。不起任何新指令（含唯讀查詢）、不動檔、"
                    "不 compact、不 start、不再互發訊息；只回 MAIN 一句「<名字> STANDBY」，然後等通知恢復。")


def halt(session: str, names: list[str] | None, msg: str | None = None,
         all_: bool = False, settle: float = 1.0) -> int:
    """[claude code 2026-09-08] 隊長專用：強制暫停隊員。

    為什麼：2026-09-08 DEMO 實錄——隊長 broadcast「全隊暫停」後，coder 與 tester 仍互發 4 則長訊息
    並繼續跑唯讀指令，隊長再提醒一次才停。tell/send 只是「一則文字」，忙碌中的隊員要等回合結束才讀到，
    而且讀到也只是建議。這支指令對**忙碌**隊員送一個 ESC（等同人按 Esc 中斷當前回合），再把暫停
    訊息放進它的收件箱（idle 後即時投遞）。idle 的隊員不送 ESC 只送訊息。

    與 W1 的關係：W1 說「只在 idle 時注入文字」，這裡對 busy 送的**不是文字**，是單一控制位元組，
    且是獨立指令、不經 tell/send 管線、不改任何既有閘。訊息本身仍走 send（W2 前綴中和保留）。
    """
    be = _be(session)
    caps = be.capabilities()
    if not caps.can_force_interrupt or not caps.can_observe_state:
        print("ERROR: 目前 backend 無鍵盤通道或不可觀測狀態（window 後路），halt 不支援；"
              "請改用 broadcast 並等隊員回合邊界")
        return 1
    if all_:
        targets = sorted(set(manifest.load(session).get("teammates", {}).keys()) | _live_names(session))
        targets = [t for t in targets if t != "MAIN"]
    else:
        targets = list(names or [])
    if not targets:
        print("ERROR: halt 沒有目標（給隊員名或 --all）")
        return 1
    body = _oneline(msg) if msg else HALT_DEFAULT_MSG
    rc = 0
    for name in targets:
        h = _resolve_handle(session, name)
        if not h:
            print(f"[zat] halt {name}：找不到 pane，只留訊息在收件箱")
            send(session, "MAIN", name, body)
            continue
        st = be.get_state(h)
        if st == "dead":
            print(f"[zat] ⚠️ halt {name}：pane 已消失（dead），跳過")
            rc = 1
            continue
        if st == "busy":
            ok = be.interrupt(h)
            time.sleep(settle)
            st2 = be.get_state(h)
            print(f"[zat] ⛔ halt {name}：忙碌 → 已送 ESC（{'ok' if ok else 'write 失敗'}），"
                  f"現況 {st2}")
            if not ok or st2 == "busy":
                rc = 1
                print(f"[zat] ⚠️ halt {name}：仍在忙或 ESC 未送達——長 Bash 指令 Esc 不一定中斷，"
                      f"必要時隊長到該 pane 手按 Esc／Ctrl+C，不要連按兩次 Esc")
        else:
            print(f"[zat] halt {name}：{st}，不送 ESC，只送訊息")
        send(session, "MAIN", name, body)
    return rc


def read(session: str, name: str, n: int = 20) -> int:
    h = _resolve_handle(session, name)
    if not h:
        print(f"ERROR: 找不到隊員 '{name}' 的 pane")
        return 1
    out = _be(session).capture_output(h, n=n)
    print(out if out is not None else "")
    return 0


def _is_idle(session: str, pid: str) -> bool:
    """畫面末幾行出現 ❯ prompt 視為閒置（可安全即時投遞）。改委派 backend.get_state。"""
    h = _handle_from_pid(session, "", pid)
    return _be(session).get_state(h) == "idle"


def _oneline(s: str) -> str:
    """write-chars 投遞前壓成單行：CC 輸入框收到換行＝送出，多行訊息會被切半、
    後半段變成獨立 prompt 誤執行。儲存層（JSONL）保留原文，只在終端投遞時壓平。"""
    return re.sub(r"\r?\n", " ", s).strip()


def _reply_hint(sender: str, replier: str) -> str:
    """單行「可直接執行的回覆指令」尾巴——附在派工/訊息後，讓回報機制不可忽略。
    只在畫面打字對方收不到，必須執行 zat send 才會進匯流排。
    sender=要回覆的對象；replier=執行回覆的人。單行（避免 write-chars 換行誤觸送出）。"""
    # MAIN and legacy shells may lack the wrapper. Keep backend._HINT_SEP intact.
    reply = (f"python {_ZAT_PY} send --from {replier} --to {sender} --msg \"你的回覆\"")
    if sender == replier:
        return ""
    return f"　｜　【要回覆 {sender} 請執行】{reply}"


def _fmt_msg(m: dict) -> str:
    # 附帶「可直接執行的回覆指令」——讓回覆機制不可忽略（單行，避免 write-chars 換行誤觸送出）。
    # 否則隊員常只在自己畫面回答、不執行 send，對方就收不到。
    return _oneline(f"[隊友訊息] {m['from']} → {m['to']}：{_oneline(m['body'])}"
                   + _reply_hint(m['from'], m['to']))


def send(session: str, frm: str, to: str, msg: str) -> int:
    """peer-to-peer 投遞（隊長↔隊員、隊員↔隊員皆用此）。

    - 一律先寫入對方 append-only JSONL 收件箱（durable）。
    - 對方閒置（❯）→ 立即 drain 全部未讀並 write-chars 投遞（即時、畫面可見）。
    - 對方忙碌 / 找不到 pane → 留在收件箱，等對方下次動作由輪詢 hook 領取。
    讀+推進水印已在 bus.read_new 內加鎖 → 即時投遞與對方 hook 不會重複注入。
    """
    # 收件者名硬驗（2026-07-17 Codex 紅隊）：to 直接決定收件箱檔路徑，`..\victim` 類值須擋。
    # bus 層另有 _safe_agent 消毒作縱深防禦；此處明確 reject 給乾淨錯誤、避免無言誤投到消毒後的名。
    if not _ASCII_NAME.match(to):
        print(f"ERROR: 收件者名只接受 ASCII 字母/數字/底線/連字號，收到: '{to}'")
        return 1
    try:
        bus.append(session, to=to, frm=frm, body=msg)
        # 同步記入對話正本（recovery SSOT），供中斷後 fresh-spawn 回放完整上下文。
        try:
            bus.log_convo(session, frm, to, msg)
        except Exception:
            pass  # 正本記錄失敗不得擋住即時傳訊主路徑
    except LockTimeout:
        print(f"[zat] ERROR: send {frm} → {to} 取收件箱鎖逾時（{to} 的投遞正忙），"
              f"訊息未送出，請稍後重試同一指令")
        return 1
    be = _be(session)
    h = _resolve_handle(session, to)
    pid = h.runtime_id if h else None
    # backend caps.delivery_mode=="push" 且對方 idle → 鎖內逐則即時投遞；否則留收件箱待輪詢。
    can_push = be.capabilities().delivery_mode == "push"
    st = be.get_state(h) if (h and can_push) else None
    kind = None
    if h and can_push and st == "busy":
        # [claude code 2026-10-07] 回合邊界競態（DEMO 20:15 coder 20 分鐘沒收到派工，見 test_sendrace_20261007_unit）：
        # 對方的 Stop hook 已 drain 過收件箱、畫面還停在「(running Stop hooks…)」→ 判 busy → 舊版直接留箱；
        # 下一秒對方轉 idle，之後沒有任何 hook 事件會再來領。寄件端有界等待到 idle 再自己推送，關掉這個空窗。
        # 收尾中（finishing）等 SEND_FINISHING_WAIT；其它忙碌只給 SEND_BUSY_WAIT 的短緩衝（吸收畫面落後一幀），
        # 真的在工作就留箱（Stop hook 會領）。W1 不變：仍只在 get_state=="idle" 才注入。
        st, kind = _wait_for_idle(be, h)
    if h and can_push and st == "idle":
        # 鎖內逐則投遞：水印只推進到「已成功注入」的訊息；中途失敗（pane 剛關等）剩餘留箱。
        # inject timeout=5s（正常 <100ms）：runtime 卡頓時快速止損釋放鎖，防長持鎖餓死其他寄件者。
        def _deliver(m: dict) -> bool:
            ok = be.inject(h, _fmt_msg(m), timeout=5.0)
            if ok:
                time.sleep(0.2)
            return ok
        try:
            done, total = bus.drain_deliver(session, to, _deliver)
        except LockTimeout:
            print(f"[zat] send {frm} → {to}（已入收件箱；他人正在投遞中，待其輪詢領取）")
            return 0
        if done < total:
            # [claude code 2026-10-01] 閒置收件者的結構缺口：inject 失敗（清框後回 False）時訊息留箱，
            # 而閒置隊員沒有任何 hook 事件會來領 → 整晚沒人領（DEMO 實錄）。寄件端做「一次」有界補投：
            # 等 1.5s 讓畫面沉澱，對方仍 idle 才再 drain 一輪；仍失敗就留箱（Stop/輪詢 hook 兜底）。
            # 顧問紅隊（Codex＋Copilot 2026-10-01）：不派背景進程、不加常駐 sweeper，先量殘留。
            time.sleep(SEND_RETRY_WAIT)
            if be.get_state(h) == "idle":
                try:
                    more, _rest = bus.drain_deliver(session, to, _deliver)
                except LockTimeout:
                    more = 0
                if more:
                    print(f"[zat] send {frm} → {to}：補投成功 {more} 則")
                    done += more
        if done == total:
            print(f"[zat] send {frm} → {to}（即時投遞 {done} 則到 pane {pid}）")
            print(f"DELIVERY=delivered to={to} n={done}")
        else:
            # [claude code 2026-10-07] 對方閒置卻沒投進去＝留箱、沒有 hook 會來領。舊版只印這行，呼叫端（LLM）當成功。
            # 仍回 0（Codex＋Copilot 2026-10-07 紅隊一致：非零會讓 LLM 重送同一則→重複 append），改印機讀列指向 flush。
            print(f"[zat] send {frm} → {to}（投遞 {done}/{total} 則後暫停，"
                  f"其餘留收件箱待其輪詢領取）")
            print(_UNDELIVERED_HINT.format(to=to))
    else:
        if st == "dead":
            print(f"[zat] ⚠️ WARNING: send {frm} → {to}：對方 pane 已消失（可能已崩潰）。"
                  f"訊息已存收件箱但**無人領取**——請通知 MAIN `zat status` 確認/重建")
            print(f"DELIVERY=dead to={to} action=zat status")   # 終態三選一：delivered／queued／dead，缺 dead 會養出重試風暴（Copilot 2026-10-07）
            return 0
        if kind == "finishing":
            # 等滿 SEND_FINISHING_WAIT 仍在收尾：Stop hook 已經 drain 過、之後不會再來，這則留箱＝無人領
            print(f"[zat] send {frm} → {to}（對方收尾中等了 {SEND_FINISHING_WAIT:.0f}s 仍未閒置，已入收件箱）")
            print(_UNDELIVERED_HINT.format(to=to))
            return 0
        why = ("忙碌中" if h else "找不到 pane（離線？）") if can_push else "backend 非即時推送"
        print(f"[zat] send {frm} → {to}（對方{why}，已入收件箱，待其輪詢領取）")
        print(f"DELIVERY=queued to={to} reason={'busy' if h else 'no_pane'}")
    return 0


# [claude code 2026-10-07] 回合邊界等待參數（test_sendrace_20261007_unit 會 patch）：
#   SEND_BUSY_WAIT      其它忙碌的短緩衝：只吸收「畫面落後一幀」（20:15:10 判 busy、20:15:11 已 idle）
#   SEND_FINISHING_WAIT 收尾中（running Stop hooks）的上限：隊員 Stop hooks 通常數秒；zat 回歸 hook 只在改過 zat 檔才會真跑
#   SEND_WAIT_POLL      看一眼的間隔（dump-screen 一次約 0.1~0.5s）
# 數值依顧問紅隊（Codex＋Copilot 2026-10-07）壓短：事故空窗約 1s、隊員 Stop hooks 實測 ~5s（20:15:05→20:15:10）；
# 寄件端是隊員自己的回合，不得長時間阻塞，廣播是 N 倍。
SEND_BUSY_WAIT = 3.0
SEND_FINISHING_WAIT = 15.0
SEND_WAIT_POLL = 1.5
_UNDELIVERED_HINT = ("[zat] ⚠️ 未投遞：訊息在 {to} 的收件箱但對方閒置、沒有 hook 會來領。"
                     "請勿重送同一則（會重複）；等對方畫面出現 ❯ 後執行 "
                     "python " + _ZAT_PY + " flush {to}\n"
                     "DELIVERY=queued to={to} reason=idle_no_hook action=zat flush {to}")


def _wait_for_idle(be, h) -> tuple[str, str]:
    """對方 busy 時有界等待。回 (最終 state, busy 種類)。種類由 backend.busy_kind 判（沒有此方法的 backend
    一律當 working）：finishing 等到 SEND_FINISHING_WAIT，其它只等 SEND_BUSY_WAIT；等待中轉成收尾就放寬到收尾上限。"""
    kind_fn = getattr(be, "busy_kind", None)

    def _kind() -> str:
        if kind_fn is None:
            return "working"
        try:
            k = kind_fn(h)
        except Exception:
            return "working"
        return k if k in ("finishing", "working") else "working"

    kind = _kind()
    budget = SEND_FINISHING_WAIT if kind == "finishing" else SEND_BUSY_WAIT
    start = time.monotonic()
    st = "busy"
    while time.monotonic() - start < budget:
        time.sleep(SEND_WAIT_POLL)
        st = be.get_state(h)
        if st != "busy":
            return st, kind
        k = _kind()
        if k == "finishing" and kind != "finishing":
            kind = k
            budget = SEND_FINISHING_WAIT
    return st, kind


# [claude code 2026-10-07] 投遞健康訊號（顧問紅隊 Codex＋Copilot 定案的 B）：補 2026-10-01「先量殘留」缺口。
# 判準用「收件箱水位＋入隊時間＋收件者閒置」，不用 .delivery_log 的 latency（卡住的信不會進 log）。
# 掛在隊長 hook-poll（收件者沒 hook 正是事故），純讀＋一行輸出，不 flush、不注入（第二條投遞路徑是顧問明確否決的）。
INBOX_WATCH_SEC = 45.0    # 5s poll 的 9 拍；<30 會撞寄件端等待／Stop hook 的正常競態，20 分鐘則太晚


def inbox_watch(session: str, now: float | None = None) -> str:
    """回要注入 MAIN context 的一行（多位用換行接）；沒事回空字串。任何單人錯誤只跳過，不炸 hook。"""
    now = time.time() if now is None else now
    lines = []
    for nm in list(registry.load(session).get("teammates", {}).keys()):
        try:
            unread = bus.read_new(session, nm, advance=False, timeout=1.0)
            if not unread:
                continue
            age = now - float(unread[0].get("ts", now))
            if age < INBOX_WATCH_SEC:
                continue
            h = _resolve_handle(session, nm)
            if not h or _be(session).get_state(h) != "idle":
                continue        # 忙碌：其 Stop hook 會領；dead：send 已另警告
            lines.append(f"[inbox-watch] {nm} 閒置但有 {len(unread)} 則未讀（最早 id={unread[0].get('id')} "
                         f"from={unread[0].get('from')} 等了 {int(age)}s），沒有 hook 會領 → "
                         f"python {_ZAT_PY} flush {nm}")
        except Exception:
            continue
    return "\n".join(lines)


def inbox_status(session: str, name: str | None = None) -> int:
    """[claude code 2026-10-07] 監督用唯讀查詢（demo zat main：缺查未讀的指令，只能翻 bus 檔）：
    列每位（MAIN＋registry 隊員）收件箱未讀數與最早未讀的 id／寄件者／時間／等待秒數；指定 name 則逐則列出。不推水印。"""
    names = [name] if name else ["MAIN"] + list(registry.load(session).get("teammates", {}).keys())
    now = time.time()
    for nm in names:
        try:
            unread = bus.read_new(session, nm, advance=False, timeout=3.0)
        except LockTimeout:
            print(f"{nm:<14} 未讀 ?（收件箱鎖忙）")
            continue
        if not unread:
            print(f"{nm:<14} 未讀 0")
            continue
        m = unread[0]
        age = int(now - float(m.get("ts", now)))
        when = time.strftime("%H:%M:%S", time.localtime(float(m.get("ts", now))))
        print(f"{nm:<14} 未讀 {len(unread)}  最早 id={m.get('id')} from={m.get('from')} ts={when} 等了 {age}s"
              f"  → python {_ZAT_PY} flush {nm}")
        if name:
            for m in unread:
                print(f"    id={m.get('id')} from={m.get('from')} "
                      f"{time.strftime('%H:%M:%S', time.localtime(float(m.get('ts', now))))}  "
                      f"{_oneline(str(m.get('body', '')))[:100]}")
    return 0


def flush(session: str, name: str) -> int:
    """[claude code 2026-10-07] 把 name 收件箱裡的未讀推送給它（任何人可呼叫；給 send 留箱後的機械重試路徑）。
    只在對方 idle 時注入（W1）；文字走 _fmt_msg（W2）。不重送、不重 append——只動既有未讀與水印。"""
    if not _ASCII_NAME.match(name):
        print(f"ERROR: 收件者名只接受 ASCII 字母/數字/底線/連字號，收到: '{name}'")
        return 1
    try:
        unread = len(bus.read_new(session, name, advance=False))
    except LockTimeout:
        print(f"[zat] flush {name}：收件箱鎖逾時（有人正在投遞），請稍後重試")
        return 1
    if unread == 0:
        print(f"[zat] flush {name}：無未讀，不需投遞")
        return 0
    h = _resolve_handle(session, name)
    if not h:
        print(f"ERROR: flush 找不到隊員 '{name}' 的 pane（{unread} 則未讀仍在收件箱）")
        return 1
    be = _be(session)
    if be.capabilities().delivery_mode != "push":
        print(f"[zat] flush {name}：backend 非即時推送，{unread} 則留收件箱待其輪詢領取")
        return 0
    st = be.get_state(h)
    if st == "dead":
        print(f"[zat] ⚠️ WARNING: flush {name}：對方 pane 已消失，{unread} 則未讀無人領取——請 `zat status` 確認/重建")
        return 1
    if st != "idle":
        print(f"[zat] flush {name}：對方忙碌中，{unread} 則留收件箱（其 Stop hook 會領；閒置後再 flush）")
        return 0

    def _deliver(m: dict) -> bool:
        ok = be.inject(h, _fmt_msg(m), timeout=5.0)
        if ok:
            time.sleep(0.2)
        return ok
    try:
        done, total = bus.drain_deliver(session, name, _deliver)
    except LockTimeout:
        print(f"[zat] flush {name}：他人正在投遞中，請稍後重試")
        return 1
    if done == total:
        print(f"[zat] flush {name}：已推送 {done} 則到 pane {h.runtime_id}")
        return 0
    print(f"[zat] flush {name}：推送 {done}/{total} 則後失敗，其餘留收件箱；請 `zat read {name}` 目視後重試")
    return 2


# 輪詢 hook 取收件箱鎖的上限：必須遠小於 hook timeout（PreToolUse 8s／UserPromptSubmit 10s）
INBOX_DRAIN_LOCK_TIMEOUT = 1.5
# send 即時投遞失敗後、補投前的沉澱時間（[claude code 2026-10-01]；只在失敗路徑等，正常投遞不付這筆）
SEND_RETRY_WAIT = 1.5


def inbox_drain(session: str, agent: str) -> int:
    """排空 agent 自己的收件箱並印出（給輪詢 hook 捕捉 stdout 注入 context）。

    無新訊息 → 不輸出（hook 不送空 additionalContext 騷擾 LLM）。
    """
    try:
        # [claude code 2026-09-30] 短鎖逾時：即時投遞者在鎖內打字觸發本 hook，等 15s 必撞 hook timeout(8/10s) 印紅字
        fresh = bus.read_new(session, agent, timeout=INBOX_DRAIN_LOCK_TIMEOUT)
    except LockTimeout:
        return 0  # 有人正在對我即時投遞 → 這輪不領，下次 poll 再來（不炸 hook）
    last = {m["from"]: i for i, m in enumerate(fresh)}
    for i, m in enumerate(fresh):
        if last[m["from"]] == i:
            print(_fmt_msg(m))
        else:
            print(_oneline(f"[隊友訊息] {m['from']} → {m['to']}：{_oneline(m['body'])}"))
    return 0


def broadcast(session: str, msg: str) -> int:
    names = list(registry.load(session).get("teammates", {}).keys())
    if not names:
        print("[zat] 無隊員可廣播")
        return 0
    for nm in names:
        tell(session, nm, msg)
        time.sleep(0.5)
    return 0


def close(session: str, name: str) -> int:
    if name == "MAIN":
        print("拒絕關閉 MAIN pane")
        return 1
    h = _resolve_handle(session, name)
    if h:
        _be(session).close(h)  # zellij: --close-on-exit → 關 pane 即終止 claude
        print(f"已關閉 pane: {name} (id={h.runtime_id})")
    else:
        print(f"[zat] pane '{name}' 不在當前 session")
    # rolefile 收尾清除（add 不再早刪）：只刪 registry 記錄的「自己這一代」檔案，
    # 不 glob 同名全刪 —— 同名重建時新 add 的 rolefile 不能被舊 close 誤殺。
    rf = registry.load(session).get("teammates", {}).get(name, {}).get("rolefile")
    registry.del_teammate(session, name)
    manifest.remove_teammate(session, name)  # 顯式關閉的隊員不該被 resume 拉回
    if rf:
        try:
            os.unlink(rf)
        except OSError:
            pass
    return 0


def shutdown(session: str) -> int:
    """整組收尾：關所有隊員 + 刪除整個 zellij session（供 /exit 三層收尾的手動/兜底層）。"""
    if close_all(session):
        return 1
    time.sleep(0.5)
    zj.kill_session(session)
    print(f"[zat] shutdown: session {session} 已關閉")
    return 0


def _compose_briefing(epoch, roster, main_unread) -> str:
    """組「隊長 rehydration briefing」（純函式，可單元測）——對抗顧問團點名的『不對稱恢復』缺陷：
    隊長重啟後是全新對話會失憶，而隊員帶舊記憶。resume 後把團隊狀態 + 隊長收件箱未讀
    濃縮灌回隊長 context，讓隊長知道「崩潰前在做什麼、隊員是誰、誰回報了什麼」。

    roster：[(name, model, status)]；main_unread：MAIN 收件箱未讀 msg dict 清單。
    """
    lines = [f"【團隊接續簡報 — epoch {epoch}】你（隊長）的對話是新的，以下是崩潰前的團隊狀態，請據此續接："]
    lines.append(f"隊員名冊（{len(roster)}）：")
    for name, model, status in roster:
        lines.append(f"  - {name}（{model}）：{status}")
    if main_unread:
        lines.append(f"你的收件箱有 {len(main_unread)} 則未處理的隊員回報（崩潰前送達）：")
        for m in main_unread[-8:]:   # 最多列最後 8 則，避免灌爆
            body = (m.get("body") or "").replace("\n", " ")
            if len(body) > 160:
                body = body[:160] + "…"
            lines.append(f"  - [{m.get('from', '?')}→你] {body}")
    else:
        lines.append("你的收件箱無未處理回報。")
    lines.append("建議：先 `zat read <隊員>` 看各隊員畫面確認其自述進度，再決定後續派工，避免重複指派或下相反指令。")
    return "\n".join(lines)


def _main_preview(session):
    recent = bus.convo_for(session, "MAIN")[-3:]
    brief = [dict(m, body=m["body"][:160] + ("…" if len(m["body"]) > 160 else "")) for m in recent]
    replay, _ = _format_convo_replay("MAIN", brief)
    return (f"最近協調摘錄，舊指令勿重做。查原文：python {_ZAT_PY} --session {session} recall <關鍵字>\n"
            + replay)


def compose_main_recovery(from_session: str, cur_session: str) -> str:
    """組「隊長（MAIN）接續上下文」——對抗不對稱恢復：隊長重啟是全新失憶對話，
    本函式把『隊長崩潰前的團隊對話（convo 正本中與 MAIN 相關者）+ 名冊 + 未讀回報 + 立即接續指令』
    回放給新隊長，讓隊長也記得『我派了什麼給誰、誰回報了什麼』，而非只拿到一句提示。

    由 SessionStart discovery hook 在偵測到中斷團隊時呼叫並注入 additionalContext。
    注意：純『使用者↔MAIN 直接對話』（沒走 tell/send 的閒聊）不在 bus，無法回放（claude transcript
    不落地的平台限制）；本函式回放的是『團隊協調脈絡』——即隊長的派工與隊員回報全文。
    """
    src = manifest.load(from_session)
    teammates = src.get("teammates", {})
    roster = [(n, info.get("model", "sonnet"), "中斷待接回")
              for n, info in teammates.items()]
    try:
        main_unread = bus.read_new(from_session, "MAIN", advance=False)
    except Exception:
        main_unread = []
    briefing = _compose_briefing(src.get("epoch"), roster, main_unread)
    replay = _main_preview(from_session)
    return (
        briefing
        + "\n\n"
        + replay
        + "\n\n## 立即接續（請現在就做）\n"
        + f"偵測到中斷團隊。請**立即執行** `python {_ZAT_PY} --session {cur_session} resume` "
        + "把隊員接回電視牆並回放其上下文；完成後依上面協調脈絡繼續指揮，"
        + "避免重複指派或下相反指令。"
    )


def _merge_unread_inboxes(old_session: str, new_session: str) -> str:
    """（2026-07-16）目標 bus 已存在的遷移分支：convo 有併、但個人收件箱的未讀原本被留死
    在舊夾——崩潰前送達、未被領取的直接訊息就此永久丟失。把各隊員水印之後的未讀搬進
    新夾收件箱（bus.append 重新編 id）。fail-open：任何失敗只註記不擋 resume 主路徑。"""
    try:
        old_dir = bus._dir(old_session)
        if not os.path.isdir(old_dir):
            return ""
        moved = 0
        for fn in os.listdir(old_dir):
            if not fn.endswith(".jsonl") or fn == "convo.jsonl":
                continue
            agent = fn[:-len(".jsonl")]
            try:
                msgs = bus._all_msgs(old_session, agent)
                seen = bus._read_seen(old_session, agent)
                if seen >= len(msgs):
                    continue
                for i, m in enumerate(msgs[seen:], start=seen + 1):
                    bus.append(new_session, to=agent, frm=m.get("from", "?"),
                               body=m.get("body", ""))
                    # 逐則推進舊夾水印＝冪等閘：第 N 則失敗重跑時從 N 續搬，
                    # 不重複已搬（對抗審查指出「整批搬完才推」在部分失敗時會重複投遞）
                    bus._write_seen(old_session, agent, i)
                    moved += 1
            except Exception:
                continue
        return f"；另搬遷未讀收件箱訊息 {moved} 則" if moved else ""
    except Exception as e:
        return f"；WARNING: 未讀收件箱搬遷失敗（{e}），舊夾 {old_session} 可能仍有未讀"


def _migrate_bus(old_session: str, new_session: str) -> str:
    """把 bus 目錄從 old→new 搬遷（session 換名時，水印保留）。對抗顧問團點名的 Windows
    os.rename 踩爆點：目標已存在 / 檔案被鎖 / 跨裝置。回傳人類可讀的結果字串。"""
    import shutil
    old_dir, new_dir = bus._dir(old_session), bus._dir(new_session)
    if not os.path.isdir(old_dir):
        return "（來源無 bus 目錄，略過遷移）"
    if os.path.isdir(new_dir):
        # 目標已存在（新 session 啟動時 MAIN/hook 常已建好 bus 目錄）——不能整夾 rename 覆蓋，
        # 但**對話正本 convo.jsonl 是恢復命脈，必須合併過去**，否則 convo_for 讀新夾=空→回放 0 則
        # （2026-06-30 live 實測踩到的 bug）。合併：把舊 convo 記錄併入新 convo（convo_for 依 ts
        # 排序，檔內順序不影響；以 (ts,from,to,body) 去重防重跑重複）。水印維持新夾；
        # 個人收件箱的**未讀**另行搬遷（2026-07-16 補洞，見 _merge_unread_inboxes）。
        inbox_note = _merge_unread_inboxes(old_session, new_session)
        try:
            old_convo = bus.read_convo(old_session)
        except Exception:
            old_convo = []
        if not old_convo:
            return f"目標 bus 已存在（{new_dir}），舊夾無 convo 可併（略過）{inbox_note}"
        try:
            existing = bus.read_convo(new_session)
            seen = {(m.get("ts"), m.get("from"), m.get("to"), m.get("body")) for m in existing}
            merged = 0
            for m in old_convo:
                key = (m.get("ts"), m.get("from"), m.get("to"), m.get("body"))
                if key in seen:
                    continue
                bus.log_convo(new_session, m.get("from", "?"), m.get("to", "?"), m.get("body", ""),
                              ts=m.get("ts"))
                seen.add(key)
                merged += 1
            return (f"目標 bus 已存在，已合併舊對話正本 {merged} 則進新夾"
                    f"（convo 恢復命脈保住；水印維持新夾）{inbox_note}")
        except Exception as e:
            return f"WARNING: 目標 bus 已存在且 convo 合併失敗（{e}）；回放可能不完整{inbox_note}"
    try:
        os.rename(old_dir, new_dir)          # 同磁碟最快
        return f"已遷移 bus {old_session} → {new_session}（rename，水印保留）"
    except OSError as e:
        # PermissionError（檔被鎖/Defender）/ 跨裝置 → 退而求其次 copytree（保留原檔不刪，安全）
        try:
            shutil.copytree(old_dir, new_dir)
            return f"已遷移 bus（copytree fallback，原 {old_dir} 保留）；rename 失敗主因：{e}"
        except OSError as e2:
            return f"WARNING: bus 遷移失敗（rename: {e}; copytree: {e2}），隊員收件箱可能斷接"


def _auto_title(cwd: str) -> str:
    """建團預設標題（2026-07-09）：專案目錄名（＋git 分支）。resume 清單一眼可辨；
    隊長可用 `zat title "..."` 覆寫成更精確的任務名。"""
    base = os.path.basename((cwd or "").rstrip("\\/")) or "team"
    try:
        br = _git_branch(cwd) if cwd else ""
    except Exception:
        br = ""
    return f"{base} @ {br}" if br else base


def _derive_title(session: str, max_len: int = 40) -> str:
    """從 convo 第一則 MAIN→隊員派工萃取任務主旨（manifest 無顯式 title 時的 fallback）。
    顧問提醒：首則常是冗長 context，故截斷；無 convo 則回空字串由呼叫端給預設。"""
    for m in bus.read_convo(session):
        if m.get("from") == "MAIN":
            body = _oneline(m.get("body", ""))
            return body[:max_len] + ("…" if len(body) > max_len else "")
    return ""


def _is_team_live(session: str, data: dict) -> bool:
    """backend-aware 團隊存活判斷（B4 跨 backend resume-list/gc 用）。
    zellij 團隊：session 是否在 live zellij sessions。
    window 團隊：是否有任一隊員程序（session_id）存活。
    backend 未記錄（舊 manifest）→ 當 zellij 處理（向後相容）。"""
    be_name = data.get("backend") or "zellij"
    if be_name == "window":
        wb = _backend.WindowBackend(session)
        return any(wb._sid_alive(tm.get("session_id"))
                   for tm in (data.get("teammates") or {}).values())
    return session in set(zj.list_sessions() or [])


def _choices_path() -> str:
    """resume-list 寫的『編號→session』映射檔，供 resume --pick <N> 解析（picker 邏輯下沉 zat，
    LLM 只傳整數不碰 UUID，顧問共識）。"""
    return os.path.join(os.path.expanduser("~"), ".claude", ".zat_resume_choices.json")


def _norm_cwd(p: str) -> str:
    """路徑正規化供比對：絕對化、統一斜線、去尾斜線；Windows 不分大小寫。"""
    q = os.path.normpath(os.path.abspath(str(p))).replace("\\", "/").rstrip("/")
    return q.lower() if os.name == "nt" else q


def resume_list(current_session: str, max_age_hours: float | None = None) -> list[dict]:
    """列出可復原團隊（active 失聯），每筆帶 標題/成員數/時間/狀態，並把編號→session
    映射寫入 choices 檔供 --pick。先跑一次輕量 gc（永久模式下為 no-op）。
    2026-07-09：max_age_hours 預設 None＝不設年齡上限（永久可 resume，比照 claude --resume）。
    回傳 [{index, session, title, teammates, ...}]。"""
    import json as _json
    gc(current_session)  # 順手清殭屍/過期（顧問建議掛在 list/spawn）
    cands = manifest.find_interrupted(zj.list_sessions(), exclude=current_session,
                                      max_age_hours=max_age_hours, is_live_fn=_is_team_live)
    # 2026-09-07：清單是全電腦掃描（中斷復原本就該跨目錄找得到），但要讓「目前目錄」的團隊
    # 排最前並標 here=True，避免在 DEMO 目錄看到一排 VE 團隊卻分不出哪個是自己的（使用者實錄）。
    here_cwd = _norm_cwd(os.getcwd())
    rows = []
    for c in cands:
        sess = c["session"]
        data = manifest.load(sess)
        title = data.get("title") or _derive_title(sess) or "(未命名團隊)"
        cwd = data.get("cwd")
        rows.append({"session": sess, "title": title,
                     "teammates": c["teammates"], "epoch": c.get("epoch"),
                     "updated_at": c.get("updated_at"), "status": "interrupted",
                     "cwd": cwd,   # cwd：啟動閘延續舊案時 lead 沿用此工作目錄
                     "here": bool(cwd) and _norm_cwd(cwd) == here_cwd})
    rows.sort(key=lambda r: (not r["here"], -(r.get("updated_at") or 0)))   # 穩定排序：本目錄優先，其餘照新→舊
    # [claude code 2026-09-23] 純新增：中斷清單之後追加「存活・背景」團隊（session 活、隊員活、只是不在前台）。
    # 使用者誤開新 session 後找不到舊團隊（實錄 09-23 血管團隊）；選到這類列 resume 不 respawn，改把畫面接回來。
    live_rows = []
    for c in manifest.find_live_background(zj.list_sessions(), exclude=current_session, is_live_fn=_is_team_live):
        sess = c["session"]
        data = manifest.load(sess)
        cwd = data.get("cwd")
        live_rows.append({"session": sess, "title": data.get("title") or _derive_title(sess) or "(未命名團隊)",
                          "teammates": c["teammates"], "epoch": c.get("epoch"),
                          "updated_at": c.get("updated_at"), "status": "live",
                          "cwd": cwd, "here": bool(cwd) and _norm_cwd(cwd) == here_cwd})
    live_rows.sort(key=lambda r: (not r["here"], -(r.get("updated_at") or 0)))
    rows = rows + live_rows
    out, choices, kinds = [], {}, {}
    for i, r in enumerate(rows, start=1):
        r["index"] = i
        out.append(r)
        choices[str(i)] = r["session"]
        kinds[str(i)] = r["status"]
    # 原子寫（2026-07-20 雙顧問）：直接 open("w") 寫一半崩潰 → resume --pick 讀到半截 JSON。
    # 改 mkstemp→fsync→os.replace（比照 manifest.save）；os.fdopen 於 replace 前關閉 fd，
    # 避免 Windows 上 replace 撞「檔案被自身占用」PermissionError（AGY 紅隊）。
    try:
        import tempfile as _tf
        cdir = os.path.dirname(_choices_path())
        os.makedirs(cdir, exist_ok=True)
        fd, tmp = _tf.mkstemp(dir=cdir, prefix=".zat_choices_", suffix=".tmp")
        try:
            try:
                f = os.fdopen(fd, "w", encoding="utf-8")
            except Exception:
                os.close(fd)   # fdopen 本身拋例外時 fd 尚未被接管 → 顯式關閉防洩漏（Codex 紅隊）
                raise
            with f:
                _json.dump({"current": current_session, "choices": choices, "kinds": kinds}, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, _choices_path())
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError:
        pass
    return out


def resolve_pick(n: int) -> str | None:
    """把 resume-list 寫下的編號解析回 session（zat 自己映射，不靠 LLM 傳 UUID）。"""
    import json as _json
    try:
        with open(_choices_path(), encoding="utf-8") as f:
            data = _json.load(f)
        return (data.get("choices") or {}).get(str(n))
    except (OSError, ValueError):
        return None


def resolve_pick_kind(n: int) -> str:
    """[claude code 2026-09-23] 編號對應的種類：'interrupted'（需 respawn）或 'live'（活著、只是沒顯示）。
    舊格式 choices 檔沒有 kinds → 一律 'interrupted'（向後相容）。"""
    import json as _json
    try:
        with open(_choices_path(), encoding="utf-8") as f:
            data = _json.load(f)
        return (data.get("kinds") or {}).get(str(n)) or "interrupted"
    except (OSError, ValueError):
        return "interrupted"


_ZAT_LAUNCHER = _ZAT_ROOT + "/scripts/zellij_launcher.sh"   # 與桌面捷徑「Zellij Claude Team」同一支
_WT_EXE = os.path.join(os.environ.get("USERPROFILE") or os.path.expanduser("~"), r"AppData\Local\Microsoft\WindowsApps\wt.exe")


def show_live_cmd(target_session: str) -> list[str]:
    """[claude code 2026-09-23] 把「活著但沒顯示」的團隊畫面接回前台要跑的指令。
    「ZAT」一律指桌面捷徑「Zellij Claude Team」起的那個 Windows Terminal 視窗（使用者 09-23 定義，與 Herdr 無關）；
    捷徑本體＝ wt.exe -d %USERPROFILE% bash -lc "zellij_launcher.sh --layout claude-solo"。
    這裡照同一條路開一個新 wt 視窗，只把 launcher 參數換成 `attach <session>`（launcher 對非 --layout 參數原樣透傳）。"""
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    # -w new：強制開「新視窗」。不帶的話 wt.exe 會把它塞成最近使用的既有 WT 視窗裡的一個 tab
    # （09-23 實測：只有一個 WindowsTerminal 進程，attach 進了別的視窗，使用者：「自動拉工作視窗不精準」）。
    return [_WT_EXE, "-w", "new", "-d", home, "bash", "-lc", f"{_ZAT_LAUNCHER} attach {target_session}"]


def find_zat_clients(target_session: str) -> list[int] | None:
    """[claude code 2026-09-23] 找出正在顯示 <session> 的 zellij **客戶端**進程（attach / attach --create），
    不含 --server。回 PID 清單；查詢本身失敗回 None（呼叫端必須 fail-closed）。
    用 pwsh 隱藏視窗查 CommandLine（silent-background-work：CREATE_NO_WINDOW）。"""
    ps = ("Get-CimInstance Win32_Process -Filter \"name='zellij.exe'\" | "
          "Where-Object { $_.CommandLine -match ' attach ' -and $_.CommandLine -notmatch '--server' } | "
          "ForEach-Object { $_.ProcessId.ToString() + '|' + $_.CommandLine }")
    try:
        r = subprocess.run(["pwsh", "-NoLogo", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                           capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=20, creationflags=0x08000000)
        if r.returncode != 0:
            return None
    except Exception:  # noqa: BLE001
        return None
    pids = []
    pat = re.compile(r"\battach\s+(?:--create\s+)?" + re.escape(target_session) + r"(?:\s|$)")
    for line in (r.stdout or "").splitlines():
        pid, _, cmdline = line.partition("|")
        if pid.strip().isdigit() and pat.search(cmdline):
            pids.append(int(pid))
    return pids


def show_live(target_session: str, spawner=None, client_finder=None) -> int:
    """開新 ZAT 視窗（Windows Terminal）attach 到仍在背景工作的團隊 session。不 respawn 隊員、不回放對話。

    🔴 一對一硬閘（使用者 2026-09-23：「禁止讓 ZAT 有機會開鏡像，這樣會不知道要看誰與控制誰」
    「一個團隊就是只對應一個前台 ZAT 視窗組」）：開視窗前先掃有沒有客戶端已在顯示這個 session，
    有 → 拒絕、指出它的 PID；掃不出來（查詢失敗）→ 也拒絕，絕不盲開第二個。
    spawner／client_finder：測試注入。任何失敗 → 印手貼指令、回 1（fail-visible；**絕不**掉進 respawn）。"""
    manual = f'bash -lc "{_ZAT_LAUNCHER} attach {target_session}"'
    existing = (client_finder or find_zat_clients)(target_session)
    if existing is None:
        print(f"[zat] 拒絕開視窗：查不出 {target_session} 目前有沒有前台視窗（一個團隊只准一個 ZAT 視窗組，"
              f"查不到就不開，避免鏡像）。請自己確認桌面上沒有它，再手動執行：\n  {manual}")
        return 1
    if existing:
        print(f"[zat] 拒絕開視窗：團隊 {target_session} 已經有前台 ZAT 視窗在顯示（zellij 客戶端 PID {existing}）。"
              f"一個團隊只對應一個視窗組，去找那個視窗，不開第二個。")
        return 1
    cmd = show_live_cmd(target_session)
    try:
        (spawner or (lambda c: subprocess.Popen(c, close_fds=True)))(cmd)
    except Exception as e:   # noqa: BLE001
        print(f"[zat] 開新 ZAT 視窗失敗（{e}）。請手動在任一終端執行：\n  {manual}")
        return 1
    print(f"[zat] 已開新 ZAT 視窗接回團隊 {target_session}（zellij attach）。"
          f"隊員沒有重生、對話沒有回放——它們本來就在工作。這是該團隊唯一的前台視窗。")
    return 0


# ── 團隊代謝週期（2026-07-09 用戶定案：resume 永久有效，比照 claude --resume）──────────
# 預設 0＝永不自動關閉/清除（中斷團隊永久留在 resume 清單，直到手動處理）。
# 要恢復時間清理：設環境變數 ZAT_TEAM_STALE_HOURS / ZAT_TEAM_PURGE_DAYS，或用 `zat gc --force`
# 做一次性清理（採下方 _FORCE_* 週期）。手動放棄單一團隊走 `zat dismiss`。
_STALE_HOURS = int(os.environ.get("ZAT_TEAM_STALE_HOURS", "0") or "0")
_PURGE_DAYS = int(os.environ.get("ZAT_TEAM_PURGE_DAYS", "0") or "0")
_FORCE_STALE_HOURS = 72   # `zat gc --force` 一次性清理採用的保守週期
_FORCE_PURGE_DAYS = 7


def gc(current_session: str | None = None, force: bool = False) -> dict:
    """團隊代謝。**預設永久**：_STALE_HOURS/_PURGE_DAYS=0 → 不自動關閉/清除（比照 claude --resume，
    中斷團隊永久可 resume）。設環境變數或 force=True 才啟用時間清理：
    active 失聯>stale→closed；closed>purge→清除（bus.clear + 刪 manifest）。
    current_session 不動（自己還活著）。回傳 {staled, purged}。"""
    import json as _json
    now = int(time.time())
    stale_h = _FORCE_STALE_HOURS if force else _STALE_HOURS
    purge_d = _FORCE_PURGE_DAYS if force else _PURGE_DAYS
    STALE = stale_h * 3600
    PURGE = purge_d * 24 * 3600
    staled, purged = [], []
    if STALE <= 0 and PURGE <= 0:
        return {"staled": staled, "purged": purged}   # 永久模式：不做任何代謝
    for p in manifest._all_team_files():
        sess = manifest._session_of(p)
        if current_session and sess == current_session:
            continue
        try:
            with open(p, encoding="utf-8") as f:
                d = _json.load(f)
        except (OSError, ValueError):
            continue
        status, updated = d.get("status"), d.get("updated_at", 0)
        # backend-aware 存活：window 團隊不在 zellij live 清單，須用隊員程序存活判斷，
        # 否則活著的 window 團隊會被誤判失聯而 gc 掉（B4）。
        alive = _is_team_live(sess, d)
        if STALE > 0 and status == "active" and not alive and (now - updated) > STALE:
            manifest.mark_closed(sess)
            staled.append(sess)
        elif PURGE > 0 and status in ("closed", "dismissed") and (now - updated) > PURGE:
            if not bus.clear(sess, archive=True):
                continue
            try:
                os.unlink(p)
            except OSError:
                pass
            _cleanup_session_files(sess)   # rolefile / 節流檔一併代謝（原本只清 bus+manifest）
            purged.append(sess)
    return {"staled": staled, "purged": purged}


def resume(session: str, from_session: str | None = None,
           rebuild_degraded: bool = False) -> int:
    """中斷→重啟→接續：重建電視牆，每個隊員 fresh-spawn 並回放對話正本恢復完整上下文。

    session：目前所在的 live zellij session（隊員建進這裡）。
    from_session：來源 manifest 的 session 鍵；None 則自動偵測中斷團隊。
    設計 A（2026-06-29）：**不用 `claude --resume`**（互動式 transcript 不落地，crash 後拿不到）；
    改開全新 session + 把 zat 自存的 convo.jsonl 回放進 system prompt，讓隊員記得原本上下文。
    逐員處理：能重建就標 resumed、失敗標 degraded，不整批失敗（Codex 紅隊）。
    """
    live_sessions = zj.list_sessions()
    # 1. 決定來源 manifest
    if from_session is None:
        cur = manifest.load(session)
        if cur.get("status") == "active" and cur.get("teammates"):
            from_session = session   # 同名 session 重啟：自己的 manifest 還在
        else:
            cands = manifest.find_interrupted(live_sessions, exclude=session,
                                              is_live_fn=_is_team_live)
            if not cands:
                print("[zat] 沒有偵測到可接續的中斷團隊（無 active manifest 或其 session 仍存活）。")
                return 1
            from_session = cands[0]["session"]
            if len(cands) > 1:
                print(f"[zat] 偵測到多個中斷團隊，採最新：{from_session}"
                      f"（其餘 {[c['session'] for c in cands[1:]]} 可用 --from 指定）")

    src = manifest.load(from_session)
    if src.get("status") != "active" or not src.get("teammates"):
        print(f"[zat] manifest '{from_session}' 非 active 或無隊員，無可接續。")
        return 1
    # [claude code 2026-09-23] 保護閘：來源團隊的 runtime 還活著（隊員正在工作）就拒絕 resume。
    # 下面的 rekey/_migrate_bus 會把活團隊的 manifest 與 bus 搬到本 session 並重生一批隊員，
    # 等於把正在工作的團隊拆掉。這種情況要走 show_live（開 ZAT 視窗 attach 回去），不是 resume。
    if from_session != session and _is_team_live(from_session, src):
        print(f"[zat] 拒絕：團隊 {from_session} 的 session 還活著、隊員仍在工作，resume 會把它拆掉。"
              f"要看它請用 resume-list 選該筆「存活・背景」列（開 ZAT 視窗 attach），或手動：\n"
              f"  bash -lc \"{_ZAT_LAUNCHER} attach {from_session}\"")
        return 1

    # 2. session 換名 → 遷移 manifest + bus 目錄到當前 session（水印隨之保留）
    if from_session != session:
        print(f"[zat] {_migrate_bus(from_session, session)}")
        src = manifest.rekey(from_session, session)
        # bus_dir 隨遷移同步（2026-07-16）：rekey 只搬鍵不碰 bus，舊值會殘留指向
        # 前代目錄（實錄 0716 團隊指著 0715 bus）。此欄位目前僅供人讀/除錯，補正防誤導。
        src = manifest.ensure_team(session, bus_dir=bus._dir(session))

    # 2b. 跨 backend 復原（B4）：本次採用的 backend（依環境，_be 已尊重 ZAT_BACKEND）若與原 backend
    # 不同（如 zellij 壞 → 在 pwsh 用 window 接手），記 backend=current、保留 original_backend、reason。
    cur_be = _be(session).name()
    orig_be = src.get("original_backend") or src.get("backend") or "zellij"
    if cur_be != orig_be:
        manifest.set_resume_backend(session, cur_be, reason="fallback")
        print(f"[zat] ⚠️ 跨 backend 復原：原 backend={orig_be} 不可用，改用 {cur_be} 接手"
              f"（original_backend 已保留，供日後回切判斷）")
    else:
        manifest.set_resume_backend(session, cur_be, reason="normal")

    # [claude code 2026-07-30] 依 slot 排序後才 spawn：dict 插入序會因「同名隊員移除後重新 add」
    # 被打亂，導致該員永久跑到最後一格（實錄 07-30 coder）。slot 是顯式排序位，穩定。
    teammates = dict(manifest.ordered_teammates(src))
    _order = [n + "#" + str(i.get("slot")) for n, i in teammates.items()]
    print(f"[zat] 接續團隊：{len(teammates)} 名隊員（from epoch {src.get('epoch')}，backend={cur_be}）"
          f"；排序 {_order}")

    resumed, degraded = [], []
    with file_lock(_lock_path(session), timeout=30.0):
        # fresh session 熟化閘（2026-07-02 根因）：zellij server 初始化未完成時 new-pane 會
        # 回報成功但 pane 隨後被丟棄、claude 孤兒化。resume 常進「剛開的新 session」→ 必過閘。
        be = _be(session)
        if hasattr(be, "wait_settled"):
            if not be.wait_settled():
                print("[zat] WARNING: session 熟化逾時，spawn 可能不穩（繼續嘗試，完成後會核驗）")
        live_names = _live_names(session)
        # 前置孤兒清掃（2026-07-30 使用者要求）：resume 一律開「全新 session_id」，舊 sid 的
        # claude 若在崩潰時活下來（zellij 死了但程序沒死），就會變成沒人看得到、也沒人餵它的
        # 孤兒，繼續佔 RAM／燒 token／持有檔案鎖，還會讓 transcript 有兩個寫入者。
        # 範圍嚴格限縮在「**本團隊 manifest 記載的舊 session_id**」：
        #   - 只認 sid（不靠名字/pane，不掃全機 claude），不會誤殺別的團隊或使用者自己的 CC。
        #   - 已在線的隊員（name in live_names）**跳過**：那是要保留接手的，不能砍。
        #   - MAIN 不在 teammates 裡，天然不會被掃到。
        swept = _sweep_stale_teammates(teammates, live_names)
        if swept:
            print(f"[zat] 前置孤兒清掃：{swept}")
        else:
            print("[zat] 前置孤兒清掃：無殘留（舊 session_id 皆已無存活程序）")
        mcp_flag = _active_mcp_flag()
        for name, info in teammates.items():
            # manifest 名/model 重驗（2026-07-17 Codex 紅隊）：add 有 _ASCII_NAME 閘，但 resume
            # 直接吃 manifest 內容 → 被竄改的 manifest 若含 `..\target` 會經 _role_path/script 穿越。
            # 惡意名一律降級跳過，不進 spawn；model 不合法則回退 sonnet（不因髒值污染指令）。
            if not _ASCII_NAME.match(name) or name in _RESERVED_NAMES:
                degraded.append((name, "manifest 隊員名不合法（拒絕 resume）"))
                continue
            sid = info.get("session_id")
            if not sid:
                degraded.append((name, "manifest 無 session_id"))
                manifest.record_teammate(session, name, status="degraded")
                continue
            if name in live_names:        # 已在線（部分恢復後重跑）→ 略過，保持冪等
                print(f"[zat] '{name}' 已在線，略過")
                continue
            model = info.get("model", "sonnet")
            # 還原 native /model（2026-07-20 使用者需求）：zat 收不到 pane 內 `/model`，改以隊員上一段
            # session transcript 實際用的 model 家族為準覆蓋 manifest 舊值（下方 record_teammate 回寫），
            # 讓 pane 內 /model 改動能被 resume 還原。偵測失敗（找不到 transcript）則沿用 manifest 值。
            detected = _detect_model_from_transcript(sid, cwd=info.get("cwd"))
            if detected and _valid_model(detected):
                if detected != model:
                    print(f"[zat] '{name}' 依上次實際模型還原為 {detected}（manifest 原記 {model}）")
                model = detected
            if not _valid_model(model):
                print(f"[zat] WARNING: '{name}' model 不合法（{model!r}），回退 sonnet")
                model = "sonnet"
            cwd = info.get("cwd") or os.getcwd()
            # 設計 A（2026-06-29 實測定案）：claude --resume 在 crash/reboot 後拿不到 transcript
            # （互動式對話不增量落地），故**棄用 --resume**，改開全新 session 並把 zat 自己保存的
            # 對話正本（convo.jsonl）回放進 --append-system-prompt，讓隊員記得完整原本上下文。
            new_sid = str(uuid.uuid4())
            convo = bus.convo_for(session, name)
            # role 組裝也納入 degraded 處理（2026-07-30）：位元組預算的硬上限會 raise，
            # 若不接住，一名隊員的超大回放會讓整批 resume 崩掉（違反「逐員處理不整批失敗」）。
            try:
                role, n_replay = _compose_recovery_role(
                    name, _nonce(session), cwd, _git_branch(cwd), cwd, convo,
                    convo_path=bus.convo_path(session))
            except Exception as e:
                degraded.append((name, f"role 組裝失敗：{e}"))
                manifest.record_teammate(session, name, status="degraded")
                print(f"[zat] WARNING: 隊員 '{name}' role 組裝失敗，跳過 spawn：{e}")
                continue
            rolefile = _role_path(session, name, gen=f"{os.getpid()}_{int(time.time() * 1000)}")
            with open(rolefile, "w", encoding="utf-8") as f:
                f.write(role)
            # 非 push backend（window）：resumed 隊員也會 idle，帶初始 prompt 讓它開機就回報+drain（B3）。
            init_prompt = ""
            if _be(session).capabilities().delivery_mode != "push":
                drain = (f"python {_ZAT_PY} --session {session} inbox-drain --agent {name}")
                init_prompt = (f" '你剛接續上線。請先用一句話向 MAIN 回報你的理解與進度，"
                               f"再用 Bash 執行 `{drain}` 檢查待辦並處理。'")
            # shlex.quote 硬化（2026-07-17 Codex 紅隊，同 add）：resume 的 name/model 來自 manifest，
            # 上方已補 _ASCII_NAME/model 重驗；此處再引用作縱深防禦。
            script = (f"unset MSYS2_ARG_CONV_EXCL; "  # 防污染（同 add，2026-07-02）
                      f"export CLAUDE_ZELLIJ_ROLE=teammate; "
                      f"export CLAUDE_ZAT_AGENT={shlex.quote(name)}; "
                      f"export ZAT_SESSION={shlex.quote(session)}; "
                      f"export ZAT_BACKEND={_be(session).name()}; {_reply_env()}"
                      # 同 add()（2026-08-25）：續航 manifest 角色綁定，resume 沿用同一個 name。
                      f"export CLAUDE_CONTINUITY_ROLE={shlex.quote(name)}; "
                      f"claude --session-id {new_sid} --model {shlex.quote(model)} {mcp_flag} --settings {shlex.quote(_ZAT_ROOT + '/hooks/zat_hooks.settings.json')} "  # [claude code 2026-10-06] zat 輪詢 hook 改由本旗標檔帶入（已自全域 settings.json 移除）
                      
                      f"--dangerously-skip-permissions "
                      f"--append-system-prompt \"$(cat '{_unix_path(rolefile)}')\"{init_prompt}")
            try:
                # argv 上限硬閘（2026-07-30 事故本體）：預算已把 role 壓在 24 KB 內，這裡是
                # 最後一道——連 script+rolefile 合計都超標就不 spawn，直接讓本員 degraded 並
                # 附上位元組數，不再產生「回報成功、兩秒後消失、查不到原因」的 pane。
                _assert_spawn_argv_safe(name, script, rolefile)
                _ensure_trusted(cwd)   # 免信任框（2026-09-07）
                spec = _backend.SpawnSpec(agent_id=name, argv=["bash", "-lc", script],
                                          cwd=cwd, session_id=new_sid)
                handle = _be(session).spawn_agent(spec)
                new_pid = handle.runtime_id
                if new_pid:
                    registry.set_teammate(session, name, pane_id=new_pid, role="teammate",
                                          status="resuming", model=model,
                                          rolefile=rolefile, session_id=new_sid)
                    # 記新 session_id（舊的失效）+ 回放則數，供追溯
                    manifest.record_teammate(session, name, pane_id=new_pid, status="resumed",
                                             session_id=new_sid, model=model, rolefile=rolefile)
                    print(f"[zat] '{name}' 接續：fresh session {new_sid[:8]} + 回放 {n_replay} 則對話")
                    resumed.append(name)
                else:
                    degraded.append((name, "找不到 pane_id"))
                    manifest.record_teammate(session, name, status="degraded")
            except Exception as e:
                degraded.append((name, str(e)))
                manifest.record_teammate(session, name, status="degraded")
                print(f"[zat] WARNING: 隊員 '{name}' resume 失敗：{e}")

    # settle 後再均分（2026-07-22 修）：resume 逐一 spawn 後 pane 尚未沉澱，若立刻 balance，
    # equalize_row 讀到暫態結構會放棄→0 次 resize（畫面維持逐一對半切的歪斜 50/25/12/12）。
    # 比照 add-many（zat.py add-many）沉澱後才做權威 balance 的既有慣例，先 sleep 再均分。
    # 純新增一個延遲，不改動 balance 本身/任何既有行為（只在有隊員真的接回時才等）。
    if resumed:
        time.sleep(1.0)
    _be(session).balance()

    # 事後核驗（closed-loop，2026-07-02）：spawn 回報成功 ≠ pane 真的落地。逐員確認仍在
    # live_names；消失者降級 degraded 並按 sid 收屍（防 pane 被 server 丟棄後 claude 孤兒燒 token）。
    if resumed and _be(session).capabilities().can_observe_state:
        # 判活雙依據（agy/Codex 紅隊）：name（rename 可能慢半拍）OR pane id 仍在快照。
        # 兩輪檢查（2s、再 4s）皆缺席才降級＋收屍，防高負載下 rename 壅塞誤殺健康隊員。
        tm_now = manifest.load(session).get("teammates", {})
        def _present(name: str) -> bool:
            if name in _live_names(session):
                return True
            pid = str(tm_now.get(name, {}).get("pane_id", "")).replace("terminal_", "")
            ids = {p.replace("terminal_", "") for p in zj.pane_ids_snapshot(session)}
            return bool(pid) and pid in ids
        time.sleep(2.0)
        missing = [n for n in resumed if not _present(n)]
        if missing:
            time.sleep(4.0)
            missing = [n for n in missing if not _present(n)]
        for name in missing:
            resumed.remove(name)
            degraded.append((name, "pane 落地後消失（session 未熟化？）"))
            manifest.record_teammate(session, name, status="degraded")
            sid = tm_now.get(name, {}).get("session_id")
            killed = _backend.kill_tree_by_sid(sid)
            print(f"[zat] WARNING: '{name}' pane 已消失（二次確認），降級 degraded；孤兒清理 {killed}")

    # 重複 pane 健康訊號（2026-09-30 事故：晚到 pane 競態下兩員同記 pane 4，tell 會送錯格，
    # 而上面的核驗只查「pane 存在」所以全報成功）。純新增、只警告不自動殺：讓隊長知道對照表
    # 已錯，該收掉重建，不要憑畫面標題指揮。
    _dups = _backend.duplicate_pane_ids(manifest.load(session).get("teammates", {}))
    for _pid, _names in sorted(_dups.items()):
        print(f"[zat] ⚠️ WARNING: pane {_pid} 同時登記給 {_names} —— pane 對照錯誤，"
              f"對這幾員的 tell 會送錯格；請 `zat close` 後重跑 resume --rebuild-degraded")

    print(f"[zat] resume 完成：成功 {len(resumed)}（{resumed}）；"
          f"degraded {len(degraded)}（{[d[0] for d in degraded]}）")

    # degraded 善後（2026-07-30 使用者要求）：以前 resume 只把名單印出來，重建全靠人工再 add，
    # 而 add 的 role 沒有回放（只有 2 KB 基礎身分）→ 上下文得由隊長口述補。
    # 帶 --rebuild-degraded 就地重建：走既有 add()（拿得到 pane/rename/均分/就緒等待），
    # 之後把「完整對話正本路徑 + 你是被重建的」用 bus 投一則給它，讓它自己去讀回脈絡。
    # 不做互動式詢問：resume 通常由隊長 pane 的 Bash 工具呼叫，stdin 沒有人在，問了會卡死。
    if degraded and rebuild_degraded:
        print(f"[zat] --rebuild-degraded：重建 {len(degraded)} 名 degraded 隊員為全新 pane")
        for dname, reason in list(degraded):
            info = teammates.get(dname) or {}
            model = info.get("model", "sonnet")
            if not _valid_model(model):
                model = "sonnet"
            try:
                rc = add(session, dname, model=model, work_dir=info.get("cwd") or os.getcwd())
            except Exception as e:      # noqa: BLE001 — 重建失敗不得吃掉 resume 的成果
                print(f"[zat] WARNING: 重建 '{dname}' 失敗（{e}），保持 degraded")
                continue
            if rc != 0:
                print(f"[zat] WARNING: 重建 '{dname}' 失敗（add rc={rc}），保持 degraded")
                continue
            try:
                send(session, "MAIN", dname,
                         f"你是 {dname}，因原 pane 無法接續（{reason}）而被重建為全新 session，"
                         f"先前對話不在你的記憶裡。全隊對話正本共 {len(bus.convo_for(session, dname))} 則"
                         f"在 `{bus.convo_path(session)}`（JSONL，每行 ts/from/to/body）——"
                         f"請先讀它（可 grep 自己的名字）把脈絡接回來，再用一句話向 MAIN 回報你的理解。")
            except Exception as e:      # noqa: BLE001
                print(f"[zat] WARNING: '{dname}' 重建成功但脈絡指標投遞失敗（{e}），請隊長口頭補")
            resumed.append(dname)
            degraded = [d for d in degraded if d[0] != dname]
            print(f"[zat] '{dname}' 已重建（全新 pane + 對話正本指標；非 resume，無 system prompt 回放）")
    elif degraded:
        print(f"[zat] 提示：{[d[0] for d in degraded]} 未接回。要就地重建成全新 pane（帶對話正本指標）"
              f"→ 重跑本指令並加 `--rebuild-degraded`")

    # rehydration briefing：把團隊狀態 + 隊長未讀回報灌回（新對話的）隊長，對抗不對稱恢復失憶。
    deg_names = {d[0] for d in degraded}
    roster = [(n, info.get("model", "sonnet"),
               "degraded（未接回）" if n in deg_names else
               ("resumed（已接回）" if n in resumed else "在線/略過"))
              for n, info in teammates.items()]
    try:
        main_unread = bus.read_new(session, "MAIN", advance=False)  # 非破壞性，不推水印
    except Exception:
        main_unread = []
    print("\n" + _compose_briefing(src.get("epoch"), roster, main_unread))
    # 隊長自己的協調對話回放也印出：SessionStart discovery hook 若未觸發（註冊位置問題），
    # 至少跑 resume 的隊長 pane 能從 stdout 讀回『我派了什麼給誰』，不必只靠 hook 注入。
    print(f"歷史查詢：python {_ZAT_PY} recall <關鍵字> 或 recall --kind handoff")
    return 0 if resumed else 1


def close_all(session: str) -> int:
    # 團隊鎖包全段（2026-07-17 Codex 紅隊）：原本讀名冊→逐一 close→clear registry/bus→mark_closed
    # 整段無鎖，與並發 add（已 spawn 但未寫 registry）交錯會留活著的孤兒 pane、或抹掉剛寫入的狀態。
    # close()/registry/manifest 各走自己的模組鎖、不取此團隊鎖 → 無同程序重入死鎖；與 add/resume 同鎖序列化。
    with file_lock(_lock_path(session), timeout=30.0):
        names = list(registry.load(session).get("teammates", {}).keys())
        for nm in names:
            close(session, nm)
        # 保險：掃 live 隊員中非 MAIN 的也關掉（經 backend，window backend 亦適用）
        for h in _be(session).list_live():
            if h.agent_id and h.agent_id != "MAIN":
                _be(session).close(h)
        registry.clear(session)
        if not bus.clear(session, archive=True):
            print("[zat] 隊員已關閉，記憶封存未完成，保留 manifest 與待處理檔案，請檢查後重試 close-all")
            return 1
        import handoff
        checked = handoff.check(session)
        if checked is False:
            print("[zat] 僅停機，交接未驗證。請核對 focus 與 progress，提交後執行 handoff --verify")
        manifest.mark_closed(session, checked)
        # 掃掉本 session 殘留 rolefile（registry 失憶時 close() 清不到的）＋輪詢節流檔
        _cleanup_session_files(session)
        try:
            import sys as _sys
            m = manifest.load(session)
            title = m.get("title") or session
            ledger_py = os.path.join(os.path.expanduser("~"), ".claude", "scripts", "ledger.py")
            if os.path.isfile(ledger_py):
                subprocess.run([_sys.executable, ledger_py, "event", "--agent", "zat",
                                "--session-id", session, "--task", f"ZAT團隊停機: {title}", "--result",
                                "pending" if checked is False else "done"],
                               capture_output=True, text=True, check=False)
        except Exception:
            pass
        print(f"[zat] 已關閉所有隊員（{len(names)} 個記錄）+ 清空訊息匯流排")
        return 0


# ═══════════════════════════════════════════════════════════════════════════
# [claude code 2026-09-18] 隊員上下文用量監測（ctx-watch）——從「隊長自律」改成機制。
# 事故：agent_teams 8a 要求 MAIN 每 30 分鐘唯讀抓 HUD 🧠%、≥30% 主動問隊員可否壓縮；
# 實測 lattice 團隊 MAIN 9-16 做過一次後兩天沒再做，integrator 到 36% 無人問。
# 設計：
#   - 只在 agent==MAIN 時動作（隊員呼叫直接回空）；由 zat_inbox_poll.sh
#     順帶呼叫，輸出併進 additionalContext。MAIN 沒事件時不會跑（誠實標示的殘餘缺口）。
#   - 監控純唯讀：backend.capture_output 截圖，不對任何隊員送鍵/訊息。介入（問隊員）仍由 MAIN 做。
#   - 節流：狀態檔 _ROLE_BASE/.zat_ctxwatch_<session>.json 記 last_check；未到期回空字串。
#   - 門檻/間隔：env ZAT_CTX_THRESHOLD（預設 30）/ ZAT_CTX_INTERVAL 秒（預設 1800）。
#   - 健康訊號：平時靜默，context-watch --agent MAIN --force 可人工確認。
# ═══════════════════════════════════════════════════════════════════════════
_CTX_HUD_RE = re.compile(r"🧠\s*(\d{1,3})\s*%")


def _ctxwatch_path(session: str) -> str:
    return os.path.join(_ROLE_BASE, f".zat_ctxwatch_{_safe_session(session)}.json")


def _ctx_cfg() -> tuple[int, int]:
    def _int(name, default):
        try:
            v = int(os.environ.get(name, "") or default)
            return v if v > 0 else default
        except ValueError:
            return default
    return _int("ZAT_CTX_THRESHOLD", 30), _int("ZAT_CTX_INTERVAL", 1800)


def parse_ctx_pct(screen: str | None) -> int | None:
    """從畫面文字抓 HUD 的 🧠NN%；多個命中取最後一個（HUD 在最底列）。抓不到回 None。"""
    if not screen:
        return None
    hits = _CTX_HUD_RE.findall(screen)
    if not hits:
        return None
    try:
        return int(hits[-1])
    except ValueError:
        return None


def ctx_usage_snapshot(session: str, names: list[str], n: int = 8) -> dict[str, int | None]:
    """唯讀：對每個名字截圖並解析用量。任何單一隊員失敗只記 None，不炸整批。"""
    be = _be(session)
    out: dict[str, int | None] = {}
    for nm in names:
        try:
            h = _resolve_handle(session, nm)
            out[nm] = parse_ctx_pct(be.capture_output(h, n=n)) if h else None
        except Exception:
            out[nm] = None
    return out


def _ctx_format(snap: dict[str, int | None], threshold: int) -> str:
    parts = []
    for nm, v in snap.items():
        if v is None:
            parts.append(f"{nm} ?")
        else:
            parts.append(f"{nm} {v}%" + ("⚠" if v >= threshold else ""))
    return " ".join(parts)


def main_threshold():
    return min(18, _ctx_cfg()[0])


def context_watch(session: str, agent: str, force: bool = False, now: float | None = None) -> str:
    """回傳要注入 MAIN context 的文字；不需注入時回空字串。只有 MAIN 會得到非空輸出。"""
    if agent != "MAIN":
        return ""
    threshold, interval = _ctx_cfg()
    now = time.time() if now is None else now
    path = _ctxwatch_path(session)
    st: dict = {}
    try:
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
    except Exception:
        st = {}
    if not isinstance(st, dict):
        st = {}
    prev = st.get("tracked", st.get("snapshot", {}))
    if not isinstance(prev, dict):
        prev = {}
    def cadence(values):
        peak = max((v for n, v in values.items()
                    if n != "MAIN" and isinstance(v, int) and v >= threshold), default=0)
        main = values.get("MAIN") or 0
        return min(interval, 120 if peak >= 60 or main >= 40 else 300 if peak >= 40 or main >= main_threshold() else 600)
    last = st.get("last_check")
    if not force and isinstance(last, (int, float)) and 0 <= now - last < cadence(prev):
        return ""
    names = list(registry.load(session).get("teammates", {}).keys())
    snap = ctx_usage_snapshot(session, ["MAIN"] + names)
    # A missing HUD is not a zero. Use only a recent MAIN Stop sample as fallback.
    fallback = False
    recovery_id = None
    try:
        import main_compact as compact
        if snap.get("MAIN") is None and os.getenv("ZELLIJ_SESSION_NAME") == session:
            sample = compact.read(compact.stats_path(session, "MAIN"))
            if 0 <= now - sample.get("ts", 0) < 600 and sample.get("context_tokens"):
                snap["MAIN"] = min(100, sample["context_tokens"] // 10000)
                fallback = True
        recovery_id = compact.recovery(session)
    except Exception:
        pass
    main = snap.get("MAIN")
    baseline = st.get("baseline", 0)
    seen = st.get("recovery_id")
    if not recovery_id and not seen:
        baseline = 0
    if recovery_id and recovery_id != seen and main and not fallback:
        # First nonzero post-compact HUD. Never suppress the 40/60% safety levels.
        baseline = min(main, 30)
        seen = recovery_id
        prev = dict(prev, MAIN=0)
    elif main is not None and main < baseline:
        baseline = main
    limit = min(40, baseline + main_threshold())
    tracked = {n: prev.get(n) if v is None else v for n, v in snap.items()}
    due = cadence(tracked)
    old_snap = st.get("snapshot") or {}
    if st.get("fallback") and not fallback:
        old_snap = dict(old_snap, MAIN=None)
    def level(n, value):
        low = limit if n == "MAIN" else threshold
        return sum((value or 0) >= v for v in (low, 40, 60) if v >= low)
    over = [n for n, v in snap.items() if level(n, v) and
            (force or level(n, v) > level(n, prev.get(n)) or old_snap.get(n) is None)]
    pending = [n for n, v in snap.items() if v is None and (tracked.get(n) or 0) >= 40
               and (force or old_snap.get(n) is not None)]
    st = {"last_check": now, "snapshot": snap, "tracked": tracked,
          "threshold": threshold, "interval": interval, "next_interval": due,
          "baseline": baseline, "recovery_id": seen, "fallback": fallback}
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass  # 節流檔寫不進去只會多跑一次，不擋輸出
    if not force and not over and not pending:
        return ""
    shown = snap if force else {n: snap[n] for n in over + pending}
    line = f"[ctx-watch] {_ctx_format(shown, threshold)}"
    if fallback and "MAIN" in shown:
        line += "（MAIN 依最近 Stop 約估，請核對 HUD）"
    if pending:
        line += f"\n待核對 {', '.join(pending)} HUD 暫失，勿據此壓縮。"
    if not over:
        return line
    tips = []
    members_over = [nm for nm in over if nm != "MAIN"]
    if members_over:
        for nm in members_over:
            if snap[nm] >= 60:
                tips.append(f"🔴 {nm} {snap[nm]}% 優先確認，延後請記錄原因與下次檢查點。")
            elif snap[nm] >= 40:
                tips.append(f"🟠 {nm} {snap[nm]}% 請在交付時確認，忙碌就等安全段落。")
        tips.append("MAIN 確認已交付、無鎖及背景任務，再詢問隊員，勿重問。未獲同意禁止壓縮。"
                    "僅明確同意且閒置時執行，核對完成訊息與 HUD 下降。")
        if force or any((prev.get(n) or 0) < threshold or
                        (prev.get(n) or 0) < 60 <= snap[n] for n in members_over):
            tips.append(f"python {_ZAT_PY} inject-slash <名字> compact")
    if "MAIN" in over and not fallback:
        tips.append(f"⚠ MAIN ≥{limit}%：本步完成、無待回覆或背景作業時，先落檔斷點，再執行 python {_ZAT_PY} main-compact --next-step \"下一步或待命\"，立即結束回合。未到斷點先續工。")
    return line + "\n" + "\n".join(tips)
