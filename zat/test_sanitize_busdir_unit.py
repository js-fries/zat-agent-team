"""2026-07-16 殘留問題修復的單元測試：
① bus 控制字元過濾（實錄 integrator 訊息夾帶 \x07 BEL 污染 convo 正本）
② resume rekey 後 manifest.bus_dir 殘留舊值（實錄 0716 團隊 manifest 指著 0715 bus 目錄）
"""
from __future__ import annotations

import os
import tempfile

import bus
import manifest

_results = []


def check(desc, cond):
    _results.append((desc, cond))
    print(f"  [{'PASS' if cond else 'FAIL'}] {desc}")


def test_sanitize_strips_ctrl_keeps_text():
    with tempfile.TemporaryDirectory() as tmp:
        bus._BASE = tmp
        s = "san1"
        # BEL/ESC/NUL/DEL 濾除；中文、\n、\t 保留；\r\n 正規化成 \n
        bus.append(s, to="beta", frm="alpha", body="判\x07斷\x1b[0m\x00A\x7f")
        bus.append(s, to="beta", frm="alpha", body="行1\r\n行2\n\t縮排")
        msgs = bus.read_new(s, "beta")
        check("BEL/ESC/NUL/DEL 全濾除、中文保留", msgs[0]["body"] == "判斷[0mA")
        check("\\n \\t 保留、\\r\\n 正規化", msgs[1]["body"] == "行1\n行2\n\t縮排")


def test_sanitize_log_convo():
    with tempfile.TemporaryDirectory() as tmp:
        bus._BASE = tmp
        s = "san2"
        bus.log_convo(s, "integrator", "MAIN", "判\x07斷可並行")
        convo = bus.read_convo(s)
        check("convo 正本同樣過濾控制字元", convo[0]["body"] == "判斷可並行")


def test_sanitize_clean_body_untouched():
    with tempfile.TemporaryDirectory() as tmp:
        bus._BASE = tmp
        s = "san3"
        body = "[R1] 收到，§1~§4 對齊✅，emoji 🎯 與全形，。保留\n第二行"
        bus.append(s, to="beta", frm="alpha", body=body)
        check("乾淨訊息一字不動", bus.read_new(s, "beta")[0]["body"] == body)


def test_rekey_then_ensure_team_updates_bus_dir():
    with tempfile.TemporaryDirectory() as tmp:
        bus._BASE = tmp
        manifest._BASE = tmp
        old, new = "team-old", "team-new"
        manifest.ensure_team(old, cwd="C:/work", bus_dir=bus._dir(old))
        manifest.record_teammate(old, "coder", session_id="SID-1", model="sonnet")
        epoch0 = manifest.load(old)["epoch"]
        # 模擬 teamops.resume 步驟 2：rekey 後補寫 bus_dir（本次修復的行為）
        data = manifest.rekey(old, new)
        check("rekey 後 bus_dir 殘留舊值（原始問題重現）",
              data["bus_dir"] == bus._dir(old))
        data = manifest.ensure_team(new, bus_dir=bus._dir(new))
        check("ensure_team 補寫後 bus_dir 指向新目錄", data["bus_dir"] == bus._dir(new))
        check("隊員名單未被清空", "coder" in data["teammates"]
              and data["teammates"]["coder"]["session_id"] == "SID-1")
        check("epoch 未被誤 bump（非新一代）", data["epoch"] == epoch0)
        check("status 維持 active", data["status"] == "active")
        check("舊鍵 manifest 標 closed 留存", manifest.load(old)["status"] == "closed")


if __name__ == "__main__":
    test_sanitize_strips_ctrl_keeps_text()
    test_sanitize_log_convo()
    test_sanitize_clean_body_untouched()
    test_rekey_then_ensure_team_updates_bus_dir()
    failed = [d for d, ok in _results if not ok]
    print()
    if failed:
        print(f"FAIL {len(failed)}/{len(_results)}：" + "；".join(failed))
        raise SystemExit(1)
    print(f"全部通過 ✅ ({len(_results)}/{len(_results)})")
