"""唯一碰 zellij CLI 的層 —— 解耦核心。

zellij 改版只改這一個檔（外加跑回歸測試），其餘模組與 zat 入口都不需動。
鐵則（Codex 顧問）：所有呼叫用 subprocess.run([...]) list argv，絕不 shell 插值。
"""
from __future__ import annotations

import os
import re
import json
import subprocess

# zellij 執行檔：可用 ZAT_ZELLIJ 覆蓋，預設使用者既有路徑
ZELLIJ = os.environ.get("ZAT_ZELLIJ", os.path.join(os.path.expanduser("~"), "bin", "zellij.exe"))

# 控制字元（送進 pane 用 action write <decimal-byte>）
ESC = 27
CTRL_C = 3
ENTER = 13
CTRL_U = 21   # 清空 CC 輸入框整行（B1：卡住時先清再回 False，避免下次 push 貼成兩份）
BACKSPACE = 127  # [claude code 2026-10-01] 搭配 Ctrl-U 刪掉補按 ENTER 產生的換行（多行殘字清框）


class ZellijError(RuntimeError):
    pass


def _run(args: list[str], timeout: float = 15.0) -> subprocess.CompletedProcess:
    """執行 zellij <args>，回傳 CompletedProcess（不丟例外，由 caller 判 rc）。

    timeout 到期也不丟（回 rc=124 合成結果），維持「不丟例外」契約——
    否則 zellij 懸死會讓 zat 整個 traceback 炸出。
    """
    try:
        return subprocess.run(
            [ZELLIJ, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            args=[ZELLIJ, *args], returncode=124,
            stdout="", stderr=f"zellij 指令逾時（>{timeout}s）: {' '.join(args)}")


def _action(args: list[str], session: str | None = None, timeout: float = 15.0):
    full = []
    if session:
        full += ["--session", session]
    full += ["action", *args]
    return _run(full, timeout=timeout)


# ---- 查詢 ----------------------------------------------------------------

def list_panes(session: str | None = None) -> list[dict]:
    """回傳 pane 清單（dict list）。zellij 輸出格式變動只需在此修正。"""
    cp = _action(["list-panes", "--json", "--all"], session=session)
    if cp.returncode != 0 or not cp.stdout.strip():
        return []
    try:
        data = json.loads(cp.stdout)
    except json.JSONDecodeError:
        return []
    panes: list[dict] = []
    if isinstance(data, dict):
        for v in data.values():
            if isinstance(v, list):
                panes.extend(v)
    elif isinstance(data, list):
        panes = data
    return panes


def list_sessions() -> list[str]:
    cp = _run(["list-sessions", "-n"])
    if cp.returncode != 0:
        return []
    out = []
    for line in cp.stdout.splitlines():
        line = line.strip()
        if not line or "(EXITED" in line:
            continue
        out.append(line.split()[0])
    return out


# ---- 操控 ----------------------------------------------------------------

def new_pane(name: str, cwd: str, command: list[str], session: str | None = None,
             close_on_exit: bool = True, direction: str | None = None) -> subprocess.CompletedProcess:
    """新增 pane。direction="right" + 先 focus MAIN → 扁平單列（供等寬均分）。

    不帶 direction 則交給 zellij 自動 2D 平鋪（會讓 MAIN 獨大，已不採用）。
    """
    args = ["new-pane", "--name", name, "--cwd", cwd]
    if direction:
        args += ["--direction", direction]
    if close_on_exit:
        args.append("--close-on-exit")
    args += ["--", *command]
    return _action(args, session=session)


def row_sizes(session: str | None = None) -> list[int]:
    """讀 dump-layout 中單列各 pane 的寬度百分比（左→右順序，排除 size=1 的 bar）。"""
    out = []
    for m in re.finditer(r'size="(\d+)%"', dump_layout(session)):
        out.append(int(m.group(1)))
    return out


def pane_geometry(session: str | None = None) -> list[dict]:
    """各 terminal pane 的幾何 {id,x,y,w,h}（單位 cols/rows），排除 plugin/bar。

    來源 list-panes --json 的 PaneManifest。欄位名因 zellij 版本而異，逐一嘗試；
    任何幾何欄位缺失就跳過該 pane。id 取與 resize/focus 同一空間（pane_id|id），
    供 layout.equalize_columns 以「位置（x 序）對齊 terminal_N movers」使用。
    """
    out: list[dict] = []
    for p in list_panes(session):
        if p.get("is_plugin"):
            continue
        pid = p.get("pane_id") if p.get("pane_id") is not None else p.get("id")
        if pid is None:
            continue
        x = p.get("pane_x", p.get("x"))
        y = p.get("pane_y", p.get("y"))
        w = p.get("pane_columns", p.get("columns", p.get("width")))
        h = p.get("pane_rows", p.get("rows", p.get("height")))
        if any(v is None for v in (x, y, w, h)):
            continue
        try:
            out.append({"id": str(pid), "x": int(x), "y": int(y), "w": int(w), "h": int(h)})
        except (TypeError, ValueError):
            continue
    return out


def row_terminal_ids(session: str | None = None) -> list[str]:
    """單列中的 terminal pane id，依數字排序（terminal_0=MAIN 最左，遞增=左到右）。"""
    nums = []
    cp = _action(["list-panes"], session=session)
    for line in cp.stdout.splitlines():
        line = line.strip()
        if line.startswith("terminal_"):
            n = line[len("terminal_"):].split()[0].rstrip(":")
            if n.isdigit():
                nums.append(int(n))
    return [f"terminal_{n}" for n in sorted(nums)]


def write_chars(pane_id: str, text: str, session: str | None = None, timeout: float = 15.0):
    return _action(["write-chars", "--pane-id", str(pane_id), text], session=session, timeout=timeout)


def write_byte(pane_id: str, byte: int, session: str | None = None, timeout: float = 15.0):
    return _action(["write", "--pane-id", str(pane_id), str(byte)], session=session, timeout=timeout)


def dump_screen(pane_id: str, session: str | None = None) -> str:
    cp = _action(["dump-screen", "--pane-id", str(pane_id)], session=session)
    return cp.stdout if cp.returncode == 0 else ""


def close_pane(pane_id: str, session: str | None = None):
    return _action(["close-pane", "--pane-id", str(pane_id)], session=session)


def rename_pane(pane_id: str, name: str, session: str | None = None):
    return _action(["rename-pane", "--pane-id", str(pane_id), name], session=session)


def kill_session(session: str) -> subprocess.CompletedProcess:
    return _run(["delete-session", "--force", session])


def focus_pane(pane_id: str, session: str | None = None):
    return _action(["focus-pane-id", str(pane_id)], session=session)


def move_focus(direction: str, session: str | None = None):
    return _action(["move-focus", direction], session=session)


def resize(direction: str, session: str | None = None):
    """resize 當前 focused pane（increase/decrease + 方向，zellij 為相對增量）。"""
    return _action(["resize", direction], session=session)


def resize_pane(pane_id: str, amount: str, border: str, session: str | None = None):
    """resize 指定 pane：amount=increase|decrease，border=left|right|up|down（相對增量）。"""
    return _action(["resize", "-p", str(pane_id), amount, border], session=session)


def dump_layout(session: str | None = None) -> str:
    cp = _action(["dump-layout"], session=session)
    return cp.stdout if cp.returncode == 0 else ""


def max_terminal_id(session: str | None = None) -> str | None:
    """zellij pane id 單調遞增；最新建立的 = 最大 terminal_N（MAIN 恆為 terminal_0）。

    比 name/title 匹配可靠，避開 claude OSC title 覆蓋競態。
    """
    cp = _action(["list-panes"], session=session)
    if cp.returncode != 0:
        return None
    ids = []
    for line in cp.stdout.splitlines():
        line = line.strip()
        if line.startswith("terminal_"):
            num = line[len("terminal_"):].split()[0].rstrip(":")
            if num.isdigit():
                ids.append(int(num))
    if not ids:
        return None
    return str(max(ids))


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def pane_ids_snapshot(session: str | None = None) -> set[str]:
    """目前所有非 plugin pane 的 id 集合（供 before/after diff 找新 pane）。"""
    out: set[str] = set()
    for p in list_panes(session):
        if p.get("is_plugin"):
            continue
        pid = p.get("pane_id") if p.get("pane_id") is not None else p.get("id")
        if pid is not None:
            out.add(str(pid))
    return out
