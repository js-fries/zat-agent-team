"""Agent runtime backend 抽象（Phase B1）—— 把 teamops 與「隊員跑在哪/怎麼送達」解耦。

設計收斂自 TYPE3 顧問（Codex 主導 + agy 紅隊，2026-06-30）：
- 抽象成「agent runtime」而非「遠端終端 API」：重點是 lifecycle / delivery / state，
  不是 read_screen。tile/螢幕擷取等 UI 功能降為 optional capability。
- deliver 的本文一律在 bus；backend 只負責「把訊息注入隊員」或「喚醒隊員去 inbox-drain」。
- runtime_id 抽象（zellij=pane_id / window=window 或 launcher id），不讓 pane 概念滲進 teamops。
- window backend 定位為「bus-first, runtime-second」災難備援，不追 UI 自動化式即時 push（B2+）。

B1 範圍：只抽介面 + ZellijBackend（包現有 zj/layout，行為完全等價）。
window backend、跨 backend resume、convo condense 分別列 B2/B4/B5。
"""
from __future__ import annotations

import os
import re
import shlex
import time
import subprocess
from dataclasses import dataclass, field
from typing import Literal, Protocol, Sequence

import zellij_adapter as zj
import layout

BackendName = Literal["zellij", "window"]
DeliveryMode = Literal["push", "pull", "wake_only"]
AgentState = Literal["starting", "idle", "busy", "unknown", "dead"]

# 晚到 pane 預算（2026-09-30 事故 claude-team-0930-110442）：5 個 claude 同時開機時 zellij
# 建 pane 實測延遲 75~85s（new-pane 本身逾時 15s、stdout 空）。舊碼只輪 5×0.5s 就退回
# 「拿最大 terminal id」，把 tester 的 pane 4 記成 integrator 並改名。正常情況第 1~2 次輪詢
# 就命中，預算只在 zellij 真的慢時才會用到。
NEW_PANE_POLLS = 180          # × NEW_PANE_POLL_SEC ≈ 90s
NEW_PANE_POLL_SEC = 0.5
# [claude code 2026-10-19] 牆鐘上限：高負載下每次 list-panes 約 2.6s，180 輪＝478s 前台空等
# （claude-team-1019-163156 實錄）。超過牆鐘即放棄 → teamops 寫 pending 側帳、回非零，
# 晚到的 pane 由 `zat adopt` 認領；不再長等。
NEW_PANE_WALL_SEC = float(os.environ.get("ZAT_NEW_PANE_WALL_SEC", "120"))
PLACEMENT_HINT_RETRIES = 3    # list-panes 逾時回空時重試（MAIN 恆在，k=0 不可能是真值）


def _norm_pid(pid) -> str:
    """pane id 正規化：'terminal_4' 與 '4' 是同一格（registry 兩種寫法並存）。"""
    return str(pid or "").strip().replace("terminal_", "")


def duplicate_pane_ids(teammates: dict) -> dict[str, list[str]]:
    """找出多名隊員記在同一個 pane 的情況：{pane_id: [name, ...]}（只含 ≥2 員者）。

    事故健康訊號：晚到 pane 競態下兩員同 pane，tell 會送錯格。空 pane_id 不算。
    """
    by_pid: dict[str, list[str]] = {}
    for name, tm in (teammates or {}).items():
        pid = _norm_pid((tm or {}).get("pane_id"))
        if pid:
            by_pid.setdefault(pid, []).append(name)
    return {pid: names for pid, names in by_pid.items() if len(names) >= 2}


@dataclass
class SpawnSpec:
    """spawn 一個隊員所需的 backend-agnostic 規格。

    argv＝要在 runtime 內執行的完整命令（如 ['bash','-lc', script]）。claude 的呼叫字串
    （--session-id / --append-system-prompt 等）由 teamops 組好放進 argv —— 那是「跑什麼」，
    與 backend 無關；backend 只決定「在哪/怎麼跑」（zellij pane vs OS 視窗）。
    """
    agent_id: str               # 隊員穩定身分（= name），resume 後不變
    argv: Sequence[str]         # runtime 內要跑的命令
    cwd: str
    session_id: str             # 該隊員的 claude session id（spawn 當下釘死）
    env: dict[str, str] = field(default_factory=dict)
    # [claude code 2026-10-19] spawn 當下用的 pane 名（name~nonce）：晚到 pane 靠它唯一認領，
    # 找到後 rename 成 agent_id。None＝沿用 agent_id（舊行為）。
    spawn_name: str | None = None


@dataclass
class AgentHandle:
    """指向一個已起的隊員 runtime。runtime_id 抽象：zellij=pane_id、window=window/launcher id。"""
    backend: BackendName
    agent_id: str
    runtime_id: str | None
    session_id: str
    pid: int | None = None


@dataclass
class BackendCaps:
    delivery_mode: DeliveryMode
    can_observe_state: bool      # 能否判 idle/busy（zellij 靠 ❯ glyph；window 多半不能）
    can_capture_output: bool     # 能否讀畫面（dump-screen）
    can_force_interrupt: bool    # 能否送 Ctrl+C/ESC
    can_tile: bool               # 能否平鋪/均分版面（電視牆）


@dataclass
class DeliverResult:
    accepted: bool
    mode: DeliveryMode
    reason: str | None = None


class AgentBackend(Protocol):
    """teamops 只依賴此介面。zellij/window 各自實作。

    所有方法以「當前團隊 session」為隱含脈絡（建構時綁定），故簽名不重複帶 session。
    """
    def name(self) -> BackendName: ...
    def capabilities(self) -> BackendCaps: ...
    def spawn_agent(self, spec: SpawnSpec) -> AgentHandle: ...
    def resolve(self, agent_id: str, pane_id_hint: str | None = None) -> AgentHandle | None: ...
    def get_state(self, handle: AgentHandle) -> AgentState: ...
    def inject(self, handle: AgentHandle, text: str, timeout: float = 15.0) -> bool: ...
    def interrupt(self, handle: AgentHandle, timeout: float = 15.0) -> bool: ...
    def capture_output(self, handle: AgentHandle, n: int = 20) -> str | None: ...
    def close(self, handle: AgentHandle) -> bool: ...
    def live_names(self) -> set[str]: ...
    def list_live(self) -> Sequence[AgentHandle]: ...
    # ---- optional UI ops（caps.can_tile 為真才該被呼叫）----
    def balance(self) -> None: ...
    def placement_hint(self) -> str | None:
        """spawn 前的版面落點提示（zellij：grid 焦點導航的 direction）。無則回 None。"""
        ...


# --------------------------------------------------------------------------
# ZellijBackend：包現有 zj + layout，行為與 B1 前 teamops 內嵌邏輯完全等價。
# --------------------------------------------------------------------------

class ZellijBackend:
    def __init__(self, session: str):
        self.session = session

    def name(self) -> BackendName:
        return "zellij"

    def capabilities(self) -> BackendCaps:
        return BackendCaps(delivery_mode="push", can_observe_state=True,
                           can_capture_output=True, can_force_interrupt=True,
                           can_tile=True)

    # ---- lifecycle ----
    def placement_hint(self) -> str | None:
        # column-major 網格：第 k 個新 pane 的落點方向（k＝目前 pane 數含 MAIN）。
        # list-panes 逾時會回空 → k=0 → 對 MAIN 往右切、版面全錯；MAIN 恆在所以 0 一定是讀失敗，
        # 重試幾次（2026-09-30）。
        k = 0
        for _ in range(PLACEMENT_HINT_RETRIES):
            k = len(zj.row_terminal_ids(self.session))
            if k > 0:
                break
            time.sleep(NEW_PANE_POLL_SEC)
        if k == 0:
            # Codex 紅隊（2026-09-30）：重試仍空＝zellij 讀不到，用 k=0 硬切會把版面切壞且
            # 之後的 pane id 解析也不可信；明確失敗讓呼叫端標 degraded，不盲切。
            raise RuntimeError(f"zellij list-panes 連續 {PLACEMENT_HINT_RETRIES} 次讀不到任何 pane"
                               f"（逾時/高負載），拒絕盲切格位")
        return layout.focus_grid_target(self.session, k)

    def spawn_agent(self, spec: SpawnSpec) -> AgentHandle:
        before = zj.pane_ids_snapshot(self.session)
        direction = self.placement_hint()
        time.sleep(0.15)
        sname = spec.spawn_name or spec.agent_id
        cp = zj.new_pane(sname, spec.cwd, list(spec.argv), session=self.session,
                         close_on_exit=True, direction=direction)
        new_pid = self._resolve_new_pane_id(cp, before, sname)
        if new_pid:
            rn = zj.rename_pane(new_pid, spec.agent_id, session=self.session)
            if getattr(rn, "returncode", 0) != 0:
                # rename 失敗＝後續 name 匹配（live_names/重名檢查）都會失準，必須留訊號
                print(f"[zat] WARNING: rename_pane {new_pid}→'{spec.agent_id}' 失敗"
                      f"（rc={rn.returncode}）：{(rn.stderr or '').strip()[:120]}")
        return AgentHandle(backend="zellij", agent_id=spec.agent_id,
                           runtime_id=new_pid, session_id=spec.session_id)

    def _resolve_new_pane_id(self, cp, before, name) -> str | None:
        """new-pane 後解析新 pane id：stdout 直回 → before/after diff → max id → name 匹配。
        與 B1 前 teamops._resolve_new_pane_id 等價（faithful move）。"""
        new_pid = None
        out = (cp.stdout or "").strip()
        if out:
            cand = out.split()[-1]
            if cand.startswith("terminal_"):
                new_pid = cand
        time.sleep(1)
        # 晚到 pane（2026-09-30）：zellij 高負載時 new-pane 逾時、pane 數十秒後才現身。
        # 輪詢預算拉到 NEW_PANE_POLLS×NEW_PANE_POLL_SEC；正常情況首輪即命中不會多等。
        # fresh ≥2（同時段有別的 new-pane）＝無法分辨，跳出交給後面的 name 匹配，不猜。
        ambiguous = False
        t0 = time.monotonic()
        polls = 0
        for polls in range(1, NEW_PANE_POLLS + 1):
            if new_pid:
                break
            if time.monotonic() - t0 > NEW_PANE_WALL_SEC:   # 牆鐘到：交給 pending/adopt
                break
            after = zj.pane_ids_snapshot(self.session)
            fresh = list(after - before)
            if len(fresh) == 1:
                new_pid = fresh[0]
                break
            if len(fresh) >= 2:
                ambiguous = True
                break
            time.sleep(NEW_PANE_POLL_SEC)
        if polls > 10:   # 超過 ~5s 才拿到／沒拿到 → 留痕，讓「zellij 變慢」可被看見
            print(f"[zat] WARNING: '{name}' 的 pane 晚到：等了 {polls} 輪/{time.monotonic() - t0:.0f}s，"
                  f"結果={new_pid or ('多個新 pane，無法分辨' if ambiguous else '未出現')}")
        if not new_pid and not ambiguous:
            # 最大 id fallback 只准撿「spawn 前不存在」的 pane；既有 pane（別的隊員）絕不撿——
            # 事故本體就是這裡把 tester 的 pane 4 撿給 integrator。
            mt = zj.max_terminal_id(self.session)
            before_nums = {_norm_pid(p) for p in before}
            if mt and mt != "0" and _norm_pid(mt) not in before_nums:
                new_pid = mt
        if not new_pid:
            new_pid = self._name_match(name)
        return new_pid

    def wait_settled(self, timeout: float = 45.0) -> bool:
        """fresh session 熟化閘（canary 實證，非盲目 sleep）。
        ⚠️ 根因（2026-07-02 兩度 live 重現）：zellij server 啟動後數十秒內，外部 new-pane
        會回報成功（stdout 給 terminal_N）但 pane 隨即被 server 的 async 初始化流程丟棄，
        pane 內程序樹（claude）孤兒化——resume 進全新 session 必踩；add 因 MAIN 開機已熟化
        session 而天然安全。對策：先 spawn 一個 canary pane，確認它存活 ≥3s 才視為熟化，
        canary 用 `sleep 3` + close_on_exit 自關（不留殘 pane）。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            before = zj.pane_ids_snapshot(self.session)
            cp = zj.new_pane("zat-canary", os.path.expanduser("~"),
                             ["bash", "-c", "sleep 15"], session=self.session,
                             close_on_exit=True, direction=None)
            # 精確追蹤 canary 自己的 pane id（agy 紅隊：只看 diff 會被同時段其他 new-pane
            # 假陽性掩蓋）。sleep 15 給足 IPC 延遲餘裕（sleep 6 在高負載下會先自關→假陰性）。
            out = (cp.stdout or "").strip().split()
            cid = out[-1].replace("terminal_", "") if out and out[-1].startswith("terminal_") else None
            settled = True
            for delay in (2.0, 3.0):
                time.sleep(delay)
                now = {p.replace("terminal_", "") for p in zj.pane_ids_snapshot(self.session)}
                present = (cid in now) if cid else bool(now - {p.replace("terminal_", "") for p in before})
                if not present:
                    settled = False
                    break
            # 主動收掉 canary（不等 sleep 15 自關）
            if cid:
                try:
                    zj.close_pane(cid, session=self.session)
                except Exception:
                    pass
            if settled:
                return True
            time.sleep(2.0)       # 尚未熟化，稍候重試
        return False

    def close(self, handle: AgentHandle) -> bool:
        if not handle.runtime_id:
            return False
        cp = zj.close_pane(handle.runtime_id, session=self.session)
        return getattr(cp, "returncode", 1) == 0

    # ---- lookup / state ----
    def name_matches(self, name: str) -> list[str]:
        """所有名稱/標題等於 name 的 pane id（adopt 用：必須恰好 1 個才認領）。"""
        out = []
        for p in zj.list_panes(self.session):
            if p.get("name") == name or p.get("title") == name:
                pid = p.get("pane_id") if p.get("pane_id") is not None else p.get("id")
                if pid is not None:
                    out.append(str(pid))
        return out

    def _name_match(self, name: str) -> str | None:
        for p in zj.list_panes(self.session):
            if p.get("name") == name or p.get("title") == name:
                pid = p.get("pane_id") if p.get("pane_id") is not None else p.get("id")
                if pid is not None:
                    return str(pid)
        return None

    def resolve(self, agent_id: str, pane_id_hint: str | None = None) -> AgentHandle | None:
        pid = pane_id_hint or self._name_match(agent_id)
        if not pid:
            return None
        return AgentHandle(backend="zellij", agent_id=agent_id, runtime_id=str(pid),
                           session_id="")

    def get_state(self, handle: AgentHandle) -> AgentState:
        if not handle.runtime_id:
            return "unknown"
        scr = zj.strip_ansi(zj.dump_screen(handle.runtime_id, session=self.session))
        if not scr.strip():
            # dump 空白（2026-07-16）：可能是 pane 已消失（crash/close-on-exit）。原本無條件
            # 回 busy → tell 靜默入收件箱、永遠沒人領。查 pane 快照：不在＝dead（呼叫端可警告）。
            pid = str(handle.runtime_id).replace("terminal_", "")
            ids = {p.replace("terminal_", "") for p in zj.pane_ids_snapshot(self.session)}
            return "busy" if pid and pid in ids else "dead"
        # B2（2026-09-07 顧問紅隊）：CC 忙碌時底部照樣有 ❯，只看 ❯ 會把 busy 判成 idle，
        # push 的字就打進正在執行的 TUI。先找忙碌專屬訊號，有就是 busy；沒有才看 ❯。
        # [claude code 2026-10-01] 範圍 12→20 行，並認「框線黏著的輸入列 `───❯`」：閒置隊長框內殘留多行字時，
        # ❯ 被擠出最後 6 行 → 舊版判 busy → 訊息全改走收件箱，閒置隊長不觸發 hook → 整晚沒人領（DEMO 實錄）。
        # [claude code 2026-10-01 二修] 扁平 dump（見 _find_box 註解）：❯ 永遠落在「最後 6 行」內，舊法對忙碌隊員恆判 idle，
        # 旋轉符列又因 ^ 錨定抓不到 → 會把字推進正在跑的 TUI。有框線就改看「框上方緊貼的狀態列」。
        box, above = self._find_box(scr)
        if box is not None:
            if self._BUSY_FLAT.search(above[-self._STATUS_WINDOW:]):
                return "busy"
            return "idle"
        lines = scr.splitlines()
        tail = lines[-self._IDLE_SCAN_LINES:]
        if any(self._BUSY.search(ln) for ln in tail):
            return "busy"
        last6 = "\n".join(lines[-6:])
        if "❯" in last6 or any(self._BOX_PROMPT.search(ln) for ln in tail):
            return "idle"
        return "busy"

    # [claude code 2026-10-07] 回合邊界競態（DEMO 20:15 coder 20 分鐘沒收到派工）：隊員 Stop hook 已 drain 過收件箱、
    # 畫面還停在「(running Stop hooks…)」時被判 busy → 訊息留箱 → 轉 idle 後沒有任何 hook 會再來領。
    # busy_kind 把 busy 再分兩種，給 teamops.send 決定要不要由寄件端自己等到 idle 再推：
    #   finishing＝狀態列是 Stop hooks 收尾（下一刻就 idle，值得等）；working＝其它忙碌（旋轉符＋秒數、
    #   UserPromptSubmit/PostToolUse hooks＝回合剛開始或進行中，Stop hook 之後會領，不等）。
    # 只讀畫面、不送任何鍵；判不出來回 unknown，呼叫端當 working 處理（寧可不等，不亂推）。
    _FINISHING = re.compile(r"\(running Stop hooks")

    def busy_kind(self, handle: AgentHandle) -> str:
        """回 'finishing' | 'working' | 'idle' | 'unknown'。"""
        if not handle.runtime_id:
            return "unknown"
        try:
            scr = zj.strip_ansi(zj.dump_screen(handle.runtime_id, session=self.session))
        except Exception:
            return "unknown"
        if not scr.strip():
            return "unknown"
        box, above = self._find_box(scr)
        if box is not None:
            status = above[-self._STATUS_WINDOW:]
            if self._FINISHING.search(status):
                return "finishing"
            return "working" if self._BUSY_FLAT.search(status) else "idle"
        lines = scr.splitlines()
        tail = lines[-self._IDLE_SCAN_LINES:]
        if any(self._FINISHING.search(ln) for ln in tail):
            return "finishing"
        if any(self._BUSY.search(ln) for ln in tail):
            return "working"
        return "idle"

    def interrupt(self, handle: AgentHandle, timeout: float = 15.0) -> bool:
        """[claude code 2026-09-08] 送一個 ESC 中斷隊員當前回合（等同人在 pane 按 Esc）。
        只送**一個**：Claude Code 連按兩下 Esc 會開「回溯到某則訊息」選單，不是我們要的。
        不驗證結果（呼叫端用 get_state 複查），失敗回 False 不丟例外。"""
        if not handle.runtime_id:
            return False
        cp = zj.write_byte(handle.runtime_id, zj.ESC, session=self.session, timeout=timeout)
        return getattr(cp, "returncode", 1) == 0

    def capture_output(self, handle: AgentHandle, n: int = 20) -> str | None:
        if not handle.runtime_id:
            return None
        scr = zj.strip_ansi(zj.dump_screen(handle.runtime_id, session=self.session))
        lines = [ln for ln in scr.splitlines() if ln.strip()]
        return "\n".join(lines[-n:])

    # [claude code] 2026-09-07 嚴重錯誤修復：長訊息卡在對方輸入框沒送出（VE 團隊實錄）。
    # 根因：write-chars 一次灌入上千字，Claude Code 把這波高速輸入當「貼上」處理；固定 0.2s
    # 後送的 ENTER 落在貼上仍在消化的窗口內，被當成貼上內容裡的換行（游標停在文字下方空行），
    # 訊息就停在輸入框——對隊員來說等同永遠沒收到。機器負載高時（多 pane＋重測試）必現。
    # 對策三層：① 等待時間隨長度放大 ② ENTER 後看畫面確認輸入框已清空 ③ 沒清就補按，最多 3 次。
    _SETTLE_BASE = 0.2
    _SETTLE_PER_CHAR = 1.0 / 800     # 1600 字 ≈ 2.2s
    _SETTLE_CAP = 3.0
    _ENTER_RETRIES = 3
    _VERIFY_WAIT = 0.5
    _CONFIRM_CHECKS = 3        # 連續 3 眼（≈1.5s）沒看到卡框才算送出：吸收高負載下的畫面刷新延遲
    _CONFIRM_MAX_POLLS = 20    # 觀察上限（含補按與讀不到畫面），用完仍無法確認 → 回 True 並警告
    _IDLE_SCAN_LINES = 20      # get_state 找忙碌訊號與框線輸入列的範圍（框內多行殘字會把 ❯ 擠出最後 6 行）
    _BOX_PROMPT = re.compile(r"^\s*─+\s*❯")
    _ACTIVITY = re.compile(r"^\s*[●⏺✻✽✶·\*]|esc to interrupt")
    # ⑤ CC 2.1.263 忙碌時把送出的訊息排隊：回顯改為 `❯ 訊息…`（不是 `>`），輸入列變成
    #   `❯ Press up to edit queued messages`。看到這句＝ENTER 已被吃、訊息已進佇列（2026-09-07 DEMO 隊長實錄）。
    _QUEUED = re.compile(r"Press up to edit queued message")
    # 忙碌專屬訊號：旋轉符開頭的進行列（含秒數/token 計數）、esc to interrupt、Waiting for task
    # [claude code 2026-10-01] 補「旋轉符＋動詞…(running … hooks …」型進行列（CC 跑 hook 時的狀態列，
    # 括號後不是數字，舊式漏判；以前靠 ❯ 只看 6 行碰巧蓋掉，放寬 idle 視窗後必須補上）。完成列「✻ Brewed for 1m」無「…(」不受影響。
    _BUSY = re.compile(r"esc to interrupt|Waiting for task|^\s*[✻✽✶✢✳·\*]\s*\S.*\(\d+[smh]"
                       r"|[✻✽✶✢✳·\*]\s*\S+…\s*\(running\b")
    # [claude code 2026-10-01 二修] zellij 0.45.1（Windows）`dump-screen` 只在硬換行處給 \n，CC TUI 畫面幾乎整片黏成一行
    # （live 實錄 1042 字只有 3 個 \n；DEMO 兩份 dump 同型）。所有逐行錨定的訊號（^旋轉符、整行 ❯、「尾段之後的活動列」）
    # 在這種 dump 上全失效 → 送出成功仍判「卡框」→ 補按 3 次＋清框＋回 False → 收件箱 → Stop hook 再餵一次
    # （transcript 自 09-07 起 1069 次「補按 3 次後仍卡」）。改以「輸入框」為錨：上框線黏著 ❯ 開始、下一個換行＋框線結束，
    # 不依賴行結構；找不到框（舊版面／對話框）才退回逐行訊號。
    _BOX_TOP = re.compile(r"─{5,}\s*❯")
    _BOX_END = re.compile(r"\n\s*─{5,}")
    _STATUS_WINDOW = 400      # 框上方取多少字找忙碌狀態列（狀態列緊貼框上方，約 8 列寬 50 的畫面）
    _BUSY_FLAT = re.compile(r"esc to interrupt|Waiting for task"
                            r"|[✻✽✶✢✳·\*]\s*\S[^\n]{0,80}?\(\d+[smh]"
                            r"|[✻✽✶✢✳·\*]\s*\S+…\s*\(running\b")
    _HINT_SEP = "｜　【要回覆"   # _fmt_msg／_reply_hint 的尾巴對同一對寄收件者完全相同，簽名要取它前面的本文

    def _find_box(self, scr: str) -> tuple[str | None, str]:
        """回 (輸入框內容, 框上方的畫面)；沒有框線輸入框回 (None, 全畫面)。"""
        last = None
        for last in self._BOX_TOP.finditer(scr):
            pass
        if last is None:
            return None, scr
        end = self._BOX_END.search(scr, last.end())
        box = scr[last.end():end.start()] if end else scr[last.end():]
        return box, scr[:last.start()]

    def _input_pending(self, handle: AgentHandle, text: str) -> bool:
        """ENTER 之後判「訊息仍卡在輸入框」。四個獨立訊號**全部成立**才算卡：
        ① 訊息尾段仍在畫面上；② 沒有 `> 訊息開頭` 的送出回顯（CC 送出後把使用者訊息回顯成 `> …`，
        排隊中的訊息也一樣）；③ 尾段之後沒有任何活動列（● ⏺ 旋轉符 / esc to interrupt）；
        ④ 看不到「空的 ❯ 輸入列」。
        [claude code] 2026-09-07 第二修：第一版只用 ①③，訊息送進忙碌隊員時 CC 把它排隊顯示在最底、
        後面沒活動列 → 每則都誤判卡住、補按 3 次 ENTER 並印警告（DEMO 隊長實錄）。誤補按比漏補按
        更糟（多餘 ENTER 會送到對方 TUI），所以寧可多一個訊號漏判，不可少一個訊號誤判。"""
        try:
            scr = zj.strip_ansi(zj.dump_screen(handle.runtime_id, session=self.session))
        except Exception:
            return False          # 看不到畫面就不補按（補按有副作用，寧可漏補不亂按）
        return self._screen_pending(scr, text)

    def _pending_state(self, handle: AgentHandle, text: str) -> str:
        """[claude code 2026-10-01] 三態：pending＝確定卡框；clear＝這一眼沒看到卡框；unknown＝畫面讀不到。
        unknown 不得當成送出（高負載 dump 逾時實錄），由 inject 的連續確認決定。"""
        try:
            scr = zj.strip_ansi(zj.dump_screen(handle.runtime_id, session=self.session))
        except Exception:
            return "unknown"
        if not scr.strip():
            return "unknown"      # dump_screen 非零退出回空字串（Codex 紅隊 2026-10-01）：讀不到≠沒卡
        return "pending" if self._screen_pending(scr, text) else "clear"

    def _screen_pending(self, scr: str, text: str) -> bool:
        squash = lambda s: re.sub(r"\s+", "", s)
        body = squash(text)
        tail = body[-24:]
        head = body[:16]
        if not tail:
            return False
        # [claude code 2026-10-01 二修] 有框線輸入框就只看框內（扁平 dump 下唯一可靠的錨）：
        # 框內含本則簽名 → 卡；否則（空框／排隊提示／別則殘字）→ 不是本則卡框。簽名取回覆提示前的本文尾段，
        # 因為提示尾巴對同一對寄收件者每則都一樣，拿它當簽名會把別則殘字誤認成本則。
        box, _above = self._find_box(scr)
        if box is not None:
            if self._QUEUED.search(box):
                return False
            sig = squash(text.split(self._HINT_SEP, 1)[0])[-24:] or tail
            return sig in squash(box)
        lines = scr.splitlines()
        flat = ""
        starts = []
        for ln in lines:
            starts.append(len(flat))
            flat += squash(ln)
        pos = flat.rfind(tail)
        if pos < 0:
            return False                                    # ① 尾段不在畫面
        if any(self._QUEUED.search(ln) for ln in lines):
            return False                                    # ⑤ 已排隊（忙碌隊員），不是卡框
        for ln in lines:
            st = ln.strip()
            # [claude code] 2026-09-07 第三修：CC 2.1.263 的送出回顯是 `❯ 訊息`，跟「訊息還在框內」長得一樣，
            #   所以②只認舊版 `>`；idle 隊員的已送出改由④接（輸入列在 dump 裡常與框線黏成 `──────❯ `）。
            if st.startswith(">") and squash(st[1:]).startswith(head[:8]):
                return False                                # ② 已有送出回顯 `> 訊息開頭`
        idx = max(i for i, st in enumerate(starts) if st <= pos)
        if any(self._ACTIVITY.search(ln) for ln in lines[idx + 1:]):
            return False                                    # ③ 尾段之後有活動列
        for ln in lines:
            st = ln.strip()
            if st in ("❯", ">") or re.fullmatch(r"[─\s]*❯\s*", st):
                return False                                # ④ 有空的輸入列（可能黏著框線）＝已送出
        return True

    def inject(self, handle: AgentHandle, text: str, timeout: float = 15.0) -> bool:
        """把 text 打進隊員終端並送出（write-chars + ENTER + 送出確認）。失敗回 False（不丟例外）。"""
        if not handle.runtime_id:
            return False
        cp = zj.write_chars(handle.runtime_id, text, session=self.session, timeout=timeout)
        if getattr(cp, "returncode", 1) != 0:
            return False
        time.sleep(min(self._SETTLE_CAP, self._SETTLE_BASE + len(text) * self._SETTLE_PER_CHAR))
        cp = zj.write_byte(handle.runtime_id, zj.ENTER, session=self.session, timeout=timeout)
        if getattr(cp, "returncode", 1) != 0:
            return False
        # [claude code 2026-10-01] 卡框死結修正：舊版 ENTER 後只看一次畫面，高負載時畫面尚未刷新
        # （尾段不在）或 dump 逾時 → 判「已送出」，訊息其實停在框內（DEMO 隊長整晚收不到）。
        # 改為連續 _CONFIRM_CHECKS 次確認未卡才算送出；dump 失敗不計入確認；看到卡框就補按並歸零。
        retries = 0
        clean = 0
        for _ in range(self._CONFIRM_MAX_POLLS):
            time.sleep(self._VERIFY_WAIT)
            st = self._pending_state(handle, text)
            if st == "unknown":
                clean = 0
                continue
            if st == "clear":
                clean += 1
                if clean >= self._CONFIRM_CHECKS:
                    return True
                continue
            clean = 0
            if retries >= self._ENTER_RETRIES:
                # B1（2026-09-07 顧問紅隊）：卡住時不得回 True——水印會推過去＝真丟訊。
                # 清掉輸入框殘字再回 False，讓呼叫端把訊息留在收件箱。補按的 ENTER 會在框內多出換行，
                # Ctrl-U 只清一行（2026-10-01 殘字累積實錄）→ 每行 Ctrl-U＋Backspace 刪換行，清到全空。
                for _ in range(retries + 2):
                    zj.write_byte(handle.runtime_id, zj.CTRL_U, session=self.session, timeout=timeout)
                    zj.write_byte(handle.runtime_id, zj.BACKSPACE, session=self.session, timeout=timeout)
                print(f"[zat] ⚠️ WARNING: 補按 {self._ENTER_RETRIES} 次後訊息仍卡在 {handle.agent_id} 輸入框，"
                      f"已清框並改入收件箱待其輪詢領取")
                return False
            retries += 1
            print(f"[zat] ⚠️ 訊息仍停在 {handle.agent_id} 輸入框（ENTER 被當成換行），補按第 {retries} 次")
            cp = zj.write_byte(handle.runtime_id, zj.ENTER, session=self.session, timeout=timeout)
            if getattr(cp, "returncode", 1) != 0:
                return False
        # 觀察窗用完仍無法確認（畫面一直讀不到）：維持舊的「寧可漏補不亂按」回 True，但明說未確認
        print(f"[zat] ⚠️ WARNING: 無法確認訊息已送進 {handle.agent_id}（畫面持續讀不到），請 `zat read {handle.agent_id}` 目視")
        return True

    def live_names(self) -> set[str]:
        out: set[str] = set()
        for p in zj.list_panes(self.session):
            n = p.get("name") or p.get("title") or ""
            if n:
                out.add(n)
        return out

    def list_live(self) -> Sequence[AgentHandle]:
        out: list[AgentHandle] = []
        for p in zj.list_panes(self.session):
            if p.get("is_plugin"):
                continue
            n = p.get("name") or p.get("title") or ""
            pid = p.get("pane_id") if p.get("pane_id") is not None else p.get("id")
            if n and pid is not None:
                out.append(AgentHandle(backend="zellij", agent_id=n,
                                       runtime_id=str(pid), session_id=""))
        return out

    def balance(self) -> None:
        layout.balance(self.session)


# --------------------------------------------------------------------------
# 選擇器
# --------------------------------------------------------------------------

# --------------------------------------------------------------------------
# WindowBackend（Phase B2）：Zellij 壞掉時的後路——各隊員一個獨立 OS 視窗（pwsh→bash→claude）。
# 定位「bus-first, runtime-second」：B2 不做即時 push（caps.delivery_mode="pull"），
# 訊息留 bus 收件箱由隊員輪詢領取；ConPTY 喚醒 helper 列 B3。
# 不做 screen-scrape / tile（can_capture_output / can_tile = False）。
# --------------------------------------------------------------------------

_GIT_BASH = os.environ.get("ZAT_BASH", r"C:\Program Files\Git\bin\bash.exe")


def find_pids_by_sid(session_id: str | None) -> list[int]:
    """模組級：找 commandline 帶 `--session-id <uuid>` 的隊員程序（claude/sh/node 正向過濾，
    防查詢者 self-match）。zellij 與 window 兩 backend 的孤兒清理共用（2026-07-02 抽出：
    zellij fresh-session resume pane 消失時，claude 樹同樣被孤兒化，需按 sid 收屍）。"""
    if not session_id:
        return []
    return find_pids_by_sids([session_id]).get(session_id, [])


def find_pids_by_sids(session_ids) -> dict[str, list[int]]:
    """一次 CIM 查詢對應多個 session_id（2026-10-19）：/exit trap Step 1a 原本每圈對每名隊員各跑
    一次 PowerShell 全程序枚舉（6 圈×7 人＝42 次，忙碌時每次 5–30s → 關團拖 4 分鐘）。
    改成列出 claude/sh/node 的 PID+CommandLine 一次，比對在 Python 做。回 {sid: [pid...]}，
    查無或失敗的 sid 給空 list（fail-closed：呼叫端把「空」當「已退出」，與舊行為一致）。"""
    sids = [s for s in (session_ids or []) if s]
    out: dict[str, list[int]] = {s: [] for s in sids}
    if not sids:
        return out
    ps = ("Get-CimInstance Win32_Process | "
          "Where-Object { $_.Name -eq 'claude.exe' -or $_.Name -eq 'sh.exe' -or $_.Name -eq 'node.exe' } | "
          "Where-Object { $_.CommandLine -like '*session-id*' } | "
          "ForEach-Object { \"$($_.ProcessId)`t$($_.CommandLine)\" }")   # 雙引號才會把 `t 展成 tab（單引號是字面值，2026-10-19 正控制抓到）
    try:
        cp = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                            capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=40)
    except (subprocess.SubprocessError, UnicodeDecodeError, OSError):
        return out
    for line in (cp.stdout or "").splitlines():
        pid_s, _, cmd = line.partition("\t")
        if not pid_s.strip().isdigit():
            continue
        for s in sids:
            if s in cmd:
                out[s].append(int(pid_s))
    return out


def kill_tree_by_sids(session_ids) -> dict[str, list[int]]:
    """批次版 kill_tree_by_sid：一次查詢、逐 PID taskkill。回 {sid: [killed pid...]}。"""
    found = find_pids_by_sids(session_ids)
    return {s: _taskkill_pids(s, pids) for s, pids in found.items()}


def _taskkill_pids(session_id: str | None, pids: list[int]) -> list[int]:
    killed: list[int] = []
    for pid in pids:
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=15)
            killed.append(pid)
        except (subprocess.SubprocessError, UnicodeDecodeError, OSError) as e:
            print(f"[zat] WARNING: taskkill PID {pid} 失敗（{e}），可能殘留孤兒，"
                  f"請手動確認 claude.exe --session-id {session_id}")
    return killed


def kill_tree_by_sid(session_id: str | None) -> list[int]:
    """按 session_id 殺整棵隊員程序樹，回傳實際處理過的 PID 清單。"""
    killed: list[int] = []
    for pid in find_pids_by_sid(session_id):
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=15)
            killed.append(pid)
        except (subprocess.SubprocessError, UnicodeDecodeError, OSError) as e:
            print(f"[zat] WARNING: taskkill PID {pid} 失敗（{e}），可能殘留孤兒，"
                  f"請手動確認 claude.exe --session-id {session_id}")
    return killed


def _pid_alive(pid: int) -> bool:
    """Windows：OpenProcess + GetExitCodeProcess 判 PID 是否仍存活（STILL_ACTIVE=259）。"""
    if not pid:
        return False
    import ctypes
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    k = ctypes.windll.kernel32
    h = k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        return False
    try:
        code = ctypes.c_ulong()
        if k.GetExitCodeProcess(h, ctypes.byref(code)):
            return code.value == STILL_ACTIVE
        return False
    finally:
        k.CloseHandle(h)


class WindowBackend:
    def __init__(self, session: str):
        self.session = session

    def name(self) -> BackendName:
        return "window"

    def capabilities(self) -> BackendCaps:
        # B2：純 bus pull、不可觀測畫面/狀態、不可平鋪。喚醒（wake_only）列 B3。
        return BackendCaps(delivery_mode="pull", can_observe_state=False,
                           can_capture_output=False, can_force_interrupt=False,
                           can_tile=False)

    # ---- lifecycle ----
    def placement_hint(self) -> str | None:
        return None

    def _launcher_path(self, agent_id: str) -> str:
        safe = self.session.replace("/", "_").replace("\\", "_")
        return os.path.join(os.path.expanduser("~"), ".claude",
                            f".zat_winlaunch_{safe}_{agent_id}.sh")

    @staticmethod
    def _host_available() -> bool:
        """是否用 ConPTY host 做即時 push（含 idle）。
        ⚠️ 預設 OFF：2026-06-30 live 實測，整合 host 會使隊員 claude 崩潰（疑 pywinpty 並發
        read/write 破壞 ConPTY；注入機制本身 spike 已證可行，但整合穩定性未過關）。故降為
        **實驗性 opt-in**：需顯式 `ZAT_PTY_HOST=1` + pywinpty 可用才啟用；預設走 plain
        Start-Process（pull + 開機 initial-drain + Stop-hook 回合邊界喚醒，隊員穩定存活）。"""
        if not os.environ.get("ZAT_PTY_HOST"):
            return False
        try:
            import winpty  # noqa: F401
            return True
        except Exception:
            return False

    def spawn_agent(self, spec: SpawnSpec) -> AgentHandle:
        """起一個獨立 OS 視窗跑隊員。argv=['bash','-lc',script]→寫成 launcher.sh。
        - pywinpty 可用 → 經 ConPTY host 託管（zat_pty_host.py 持續輪詢 bus 注入＝即時 push，含 idle）。
        - 否則 → 直接 bash -l launcher（pull-only，閒置不收訊）。
        runtime_id=啟動視窗的 bash PID（可 taskkill）；真 claude 仍靠 --session-id 精準 kill。"""
        argv = list(spec.argv)
        if len(argv) >= 3 and argv[0] == "bash" and argv[1] == "-lc":
            script = argv[2]
        else:
            script = " ".join(argv)
        launcher = self._launcher_path(spec.agent_id)
        with open(launcher, "w", encoding="utf-8", newline="\n") as f:
            f.write("#!/bin/bash\n" + script + "\n")
        launcher_unix = "/" + launcher.replace(":", "").replace("\\", "/")  # C:\..→/C/..

        if self._host_available():
            # host_launcher：在視窗 bash 裡跑 ConPTY host，host 再 spawn `bash -l launcher`（含 claude）。
            host_py = "/" + os.path.join(os.path.dirname(os.path.abspath(__file__)), "zat_pty_host.py").replace(":", "").replace("\\", "/")
            host_launcher = launcher.replace(".sh", "_host.sh")
            host_cmd = (f"python {shlex.quote(host_py)} --agent {spec.agent_id} --session '{self.session}' "
                        f"-- bash -l '{launcher_unix}'")
            with open(host_launcher, "w", encoding="utf-8", newline="\n") as f:
                f.write("#!/bin/bash\n" + host_cmd + "\n")
            host_launcher_unix = "/" + host_launcher.replace(":", "").replace("\\", "/")
            pid = self._start_process(host_launcher_unix, spec.cwd)
        else:
            pid = self._start_process(launcher_unix, spec.cwd)
        return AgentHandle(backend="window", agent_id=spec.agent_id,
                           runtime_id=str(pid) if pid else None,
                           session_id=spec.session_id, pid=pid)

    def _start_process(self, launcher_unix: str, cwd: str) -> int | None:
        """powershell Start-Process 起獨立視窗，-PassThru 取 PID。失敗回 None（不丟例外）。"""
        ps = (f"$p = Start-Process -FilePath '{_GIT_BASH}' "
              f"-ArgumentList '-l','{launcher_unix}' -PassThru; $p.Id")
        try:
            cp = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                                capture_output=True, text=True, timeout=20)
        except subprocess.SubprocessError:
            return None
        out = (cp.stdout or "").strip().splitlines()
        for line in reversed(out):
            line = line.strip()
            if line.isdigit():
                return int(line)
        return None

    def close(self, handle: AgentHandle) -> bool:
        """終止隊員。⚠️ 關鍵：MSYS fork/exec 會把真 claude.exe（含 sh shim）reparent 到
        launcher bash 樹**之外**（live 實證 2026-06-30），故 taskkill /T launcher bash 殺不到
        claude → 變孤兒。可靠作法＝用隊員唯一 session_id（在 claude commandline 的 --session-id）
        找出真 claude/shim 程序樹殺掉，**外加**殺 launcher bash 樹（收掉 conhost 視窗）。"""
        sid = handle.session_id or self._registry_sid(handle.agent_id)
        killed_any = False
        for pid in self._find_pids_by_sid(sid):
            if self._taskkill_tree(pid):
                killed_any = True
        # 收掉 launcher bash + conhost 視窗（其 commandline 不含 sid，故另殺）
        if handle.runtime_id and str(handle.runtime_id).isdigit():
            if self._taskkill_tree(int(handle.runtime_id)):
                killed_any = True
        # 清 launcher .sh（zellij 的 rolefile 由 teamops 清；window 的 launcher + host_launcher 在此清）
        for lp in (self._launcher_path(handle.agent_id),
                   self._launcher_path(handle.agent_id).replace(".sh", "_host.sh")):
            try:
                if os.path.exists(lp):
                    os.unlink(lp)
            except OSError:
                pass
        return killed_any

    @staticmethod
    def _taskkill_tree(pid: int) -> bool:
        try:
            cp = subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                                capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=15)
            return cp.returncode == 0
        except (subprocess.SubprocessError, UnicodeDecodeError, OSError):
            return False

    def _find_pids_by_sid(self, session_id: str | None) -> list[int]:
        """委派模組級 find_pids_by_sid（sid 旗標比對 + claude/sh/node 正向過濾防 self-match，
        踩坑史見該函式 docstring）。"""
        return find_pids_by_sid(session_id)

    def _sid_alive(self, session_id: str | None) -> bool:
        return bool(self._find_pids_by_sid(session_id))

    # ---- lookup / state ----
    def _registry_tm(self, agent_id: str) -> dict | None:
        import registry
        return registry.load(self.session).get("teammates", {}).get(agent_id)

    def _registry_pid(self, agent_id: str) -> str | None:
        tm = self._registry_tm(agent_id)
        return str(tm["pane_id"]) if tm and tm.get("pane_id") else None

    def _registry_sid(self, agent_id: str) -> str | None:
        tm = self._registry_tm(agent_id)
        return tm.get("session_id") if tm else None

    def resolve(self, agent_id: str, pane_id_hint: str | None = None) -> AgentHandle | None:
        tm = self._registry_tm(agent_id)
        pid = pane_id_hint or (str(tm["pane_id"]) if tm and tm.get("pane_id") else None)
        if not tm and not pid:
            return None
        sid = tm.get("session_id") if tm else ""
        return AgentHandle(backend="window", agent_id=agent_id, runtime_id=str(pid) if pid else None,
                           session_id=sid or "", pid=int(pid) if (pid or "").isdigit() else None)

    def get_state(self, handle: AgentHandle) -> AgentState:
        # 無法觀測 TUI idle/busy；用「session_id 對應的 claude 程序是否存活」區分 dead vs unknown。
        sid = handle.session_id or self._registry_sid(handle.agent_id)
        if not sid:
            # 退而用 launcher bash PID（不可靠，但聊勝於無）
            pid = handle.pid or (int(handle.runtime_id) if (handle.runtime_id or "").isdigit() else None)
            if pid is None:
                return "unknown"
            return "unknown" if _pid_alive(pid) else "dead"
        return "unknown" if self._sid_alive(sid) else "dead"

    def capture_output(self, handle: AgentHandle, n: int = 20) -> str | None:
        return None  # B2 不擷取畫面

    def inject(self, handle: AgentHandle, text: str, timeout: float = 15.0) -> bool:
        return False  # B2 無 push 通道；訊息一律經 bus 收件箱由輪詢領取

    def interrupt(self, handle: AgentHandle, timeout: float = 15.0) -> bool:
        return False  # window 後路沒有鍵盤通道，can_force_interrupt=False

    def live_names(self) -> set[str]:
        import registry
        out: set[str] = set()
        for nm, tm in registry.load(self.session).get("teammates", {}).items():
            if self._sid_alive(tm.get("session_id")):
                out.add(nm)
        return out

    def list_live(self) -> Sequence[AgentHandle]:
        import registry
        out: list[AgentHandle] = []
        for nm, tm in registry.load(self.session).get("teammates", {}).items():
            if self._sid_alive(tm.get("session_id")):
                pid = tm.get("pane_id")
                out.append(AgentHandle(backend="window", agent_id=nm,
                                       runtime_id=str(pid) if pid else None,
                                       session_id=tm.get("session_id", ""),
                                       pid=int(pid) if str(pid or "").isdigit() else None))
        return out

    def balance(self) -> None:
        return None  # 獨立視窗不平鋪


# --------------------------------------------------------------------------
# 選擇器
# --------------------------------------------------------------------------

def get_backend(session: str, name: BackendName | None = None) -> AgentBackend:
    """回傳綁定 session 的 backend。優先序：明示 name > ZAT_BACKEND env > manifest 記錄的 backend
    > 預設 zellij。

    ⚠️ 刻意**不**用「當前 shell 是否在 zellij」自動偵測 window——backend 是**團隊屬性**（記在
    manifest），不是呼叫端 shell 屬性。zat 常從 zellij 外的 bash 驅動 zellij 團隊（live 測試即如此），
    若據 shell 猜成 window 會誤選。故 window 只在**顯式** ZAT_BACKEND=window（pwsh wrapper 設）
    或 manifest 已記為 window 時進入；其餘一律 zellij（既有團隊全是 zellij，安全預設）。
    跨 backend 復原挑回（original/resume backend）列 B4。"""
    choice = name or os.environ.get("ZAT_BACKEND") or _manifest_backend(session) or "zellij"
    if choice == "window":
        return WindowBackend(session)
    if choice == "zellij":
        return ZellijBackend(session)
    print(f"[zat] 未知 backend '{choice}'，退回 zellij。")
    return ZellijBackend(session)


def _manifest_backend(session: str) -> BackendName | None:
    """讀 manifest 記錄的 backend（B4 寫入）；無則 None。容錯：任何讀取問題回 None。"""
    try:
        import manifest
        b = manifest.load(session).get("backend")
        return b if b in ("zellij", "window") else None
    except Exception:
        return None
