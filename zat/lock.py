"""跨命令 file lock（Codex 顧問建議：包住「查 pane→決策→zellij action」整段）。

跨平台：Windows 用 msvcrt、POSIX 用 fcntl。帶 timeout 防 MAIN 崩潰後死鎖。
無狀態設計，每次 zat 執行獨立取鎖，鎖檔放 session 專屬路徑。
"""
from __future__ import annotations

import os
import time
import errno
import contextlib

try:
    import msvcrt  # Windows
    _WIN = True
except ImportError:  # POSIX
    import fcntl
    _WIN = False


class LockTimeout(Exception):
    pass


@contextlib.contextmanager
def file_lock(lock_path: str, timeout: float = 10.0, poll: float = 0.1):
    """以 lock_path 為鎖；timeout 秒內取不到就丟 LockTimeout。

    用法：
        with file_lock(path):
            ... 查 pane → 決策 → zellij action（整段互斥）...
    """
    os.makedirs(os.path.dirname(lock_path), exist_ok=True)
    start = time.monotonic()
    # 開鎖檔本身也要容忍 Windows 爭用：防毒掃描、或另一程序 clear() 正在刪同夾檔案時，
    # open 會丟 PermissionError（errno EACCES）。在 timeout 內 backoff 重試，不讓爭用直接擊穿。
    fh = None
    while True:
        try:
            fh = open(lock_path, "a+")
            break
        except OSError as e:
            if e.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            if time.monotonic() - start >= timeout:
                raise LockTimeout(f"開鎖檔逾時 {timeout}s（爭用未解）: {lock_path}")
            time.sleep(poll)
    try:
        while True:
            try:
                if _WIN:
                    # offset 一致（2026-07-17 AGY 紅隊）：'a+' 開檔指標在 EOF，若不先 seek(0)，
                    # 上鎖鎖的是 EOF 位置那 byte、解鎖卻 seek(0) 解 byte 0；空鎖檔巧合一致（EOF=0），
                    # 但一旦鎖檔有內容即錯位、解鎖靜默失敗只靠 close() 被動釋放。顯式 seek(0) 對齊。
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as e:
                if e.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                if time.monotonic() - start >= timeout:
                    raise LockTimeout(f"取鎖逾時 {timeout}s: {lock_path}")
                time.sleep(poll)
        yield
    finally:
        try:
            if _WIN:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()
