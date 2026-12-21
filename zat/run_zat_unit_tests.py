#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
run_zat_unit_tests.py — zat 確定性單元測試 runner（保護閘的靜態回歸指令）。

設計要點（見 plan generic-knitting-whistle / new-mechanism-gate）：
- 只跑 test_*_unit.py（確定性、可隨時重跑）；**排除 *_live.py**（需真 zellij session）。
- **逐檔以獨立子行程執行**：隔離跑＝已知綠，規避 back-to-back 全跑時的 Windows
  os.replace WinError5 flaky（test_fixbatch / test_manifest 曾踩）。
- 全部子行程 exit 0 才整體 exit 0；任一非 0 → 整體 exit 1 並印哪支失敗＋末段輸出。
- 純新增檔，不 import 任何 zat 內部模組（與被守衛對象解耦）。

用法：
  python run_zat_unit_tests.py            # 跑全部 test_*_unit.py
  python run_zat_unit_tests.py --list     # 只列出會跑哪些
"""
import glob
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PER_FILE_TIMEOUT = 60   # 秒/單檔（2026-10-06 使用者裁示 30→60：六個 claude 同跑 CPU 100% 時 30s 會假紅；總時限仍由 TOTAL_DEADLINE 兜住）
TOTAL_DEADLINE = 480    # 秒：整套硬總時限（18×30=540 最壞，但實測全套約 30s；
                        # Stop 端 timeout_sec 需 > 本值 + 緩衝，settings hook timeout=610）
RETRIES = 2             # 失敗重試次數：吸收已知 Windows os.replace 並發 flaky
                        # （test_fixbatch/test_audit2 的執行緒併發寫壓力測試 standalone 恆綠）。
                        # 真失敗會穩定重現、重試仍 fail；flaky 會在重試通過 → 不誤鎖。


def discover():
    files = sorted(glob.glob(os.path.join(HERE, "test_*_unit.py")))
    # 明確再排除任何 *_live.py（防未來有人命名成 test_x_live_unit.py 之類）
    return [f for f in files if not os.path.basename(f).endswith("_live.py")]


def run_one(path, budget):
    """budget＝本檔可用秒數（取 PER_FILE_TIMEOUT 與剩餘總時限的較小值）。"""
    if budget <= 0:
        return 124, "", "SKIPPED: 總時限用罄"
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP  # 便於逾時清理
    try:
        cp = subprocess.run(
            [sys.executable, "-X", "utf8", path],
            cwd=HERE, env=env, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=budget, **kw,
        )
        return cp.returncode, cp.stdout, cp.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "TIMEOUT after %ds" % budget
    except Exception as e:  # noqa: BLE001 - runner 需吞任何 spawn 失敗回報為 fail
        return 125, "", "SPAWN-ERROR: %s: %s" % (type(e).__name__, e)


def main(argv):
    tests = discover()
    if "--list" in argv:
        for t in tests:
            print(os.path.basename(t))
        return 0
    if not tests:
        print("[runner] 找不到任何 test_*_unit.py（HERE=%s）" % HERE)
        return 1

    failed = []
    start = time.monotonic()
    for t in tests:
        name = os.path.basename(t)
        attempt = 0
        while True:
            remaining = TOTAL_DEADLINE - (time.monotonic() - start)
            budget = min(PER_FILE_TIMEOUT, int(remaining))
            rc, out, err = run_one(t, budget)
            if rc == 0 or attempt >= RETRIES or budget <= 0:
                break
            attempt += 1
        if rc == 0:
            status = "PASS" + ("(retry×%d)" % attempt if attempt else "")
        else:
            status = "FAIL(rc=%d,tried %d)" % (rc, attempt + 1)
        print("[%s] %s" % (status, name))
        if rc != 0:
            tail_out = "\n".join((out or "").splitlines()[-15:])
            tail_err = "\n".join((err or "").splitlines()[-15:])
            failed.append((name, rc, tail_out, tail_err))

    print("\n==== SUMMARY: %d/%d passed ====" % (len(tests) - len(failed), len(tests)))
    if failed:
        for name, rc, tail_out, tail_err in failed:
            print("\n---- FAILED: %s (rc=%d) ----" % (name, rc))
            if tail_out:
                print("STDOUT tail:\n" + tail_out)
            if tail_err:
                print("STDERR tail:\n" + tail_err)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
