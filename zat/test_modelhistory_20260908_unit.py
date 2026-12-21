"""單元測試：跨團隊隊員模型記憶（2026-09-08）。

症狀：重建團隊（新 session、空 manifest）後隊員全部退回 sonnet，使用者每次都要重選。
修法：manifest.last_model_for(name, cwd) 查同專案 cwd 上一代團隊；teamops.add 在本團隊沒記錄時採用。
"""
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

_fail = 0
def check(c, m):
    global _fail
    print(("  [PASS] " if c else "  [FAIL] ") + m)
    if not c:
        _fail += 1

_TMP = tempfile.mkdtemp(prefix="zat_modelhist_test_")
import manifest
manifest._BASE = _TMP
manifest._MLOCK = os.path.join(_TMP, ".zat_manifest.lock")

try:
    PROJ = os.path.join(_TMP, "projA")
    OTHER = os.path.join(_TMP, "projB")
    # 上一代團隊（已關閉）：coder=opus, tester=sonnet
    manifest.ensure_team("old-team", cwd=PROJ)
    manifest.record_teammate("old-team", "coder", session_id="s1", model="opus")
    manifest.record_teammate("old-team", "tester", session_id="s2", model="sonnet")
    manifest.mark_closed("old-team")
    # 別的專案：coder=haiku（不得串到 projA）
    manifest.ensure_team("other-proj", cwd=OTHER)
    manifest.record_teammate("other-proj", "coder", session_id="s3", model="haiku")

    check(manifest.last_model_for("coder", PROJ) == "opus", "同 cwd 上一代 coder → opus")
    check(manifest.last_model_for("tester", PROJ) == "sonnet", "同 cwd 上一代 tester → sonnet")
    check(manifest.last_model_for("integrator", PROJ) is None, "上一代沒有的隊員 → None")
    check(manifest.last_model_for("coder", OTHER) == "haiku", "別專案各自獨立 → haiku")
    check(manifest.last_model_for("coder", None) is None, "cwd 不明 → None（不猜）")
    check(manifest.last_model_for("coder", os.path.join(_TMP, "projC")) is None, "無此專案 → None")
    # 路徑正規化：斜線方向 / 大小寫（Windows）
    alt = PROJ.replace("\\", "/") + "/"
    check(manifest.last_model_for("coder", alt) == "opus", "cwd 正規化後仍命中")

    # 更新的一代覆蓋更舊的：新團隊把 coder 改成 fable
    import time; time.sleep(1.1)
    manifest.ensure_team("newer-team", cwd=PROJ)
    manifest.record_teammate("newer-team", "coder", session_id="s4", model="fable")
    check(manifest.last_model_for("coder", PROJ) == "fable", "取 updated_at 最新一代 → fable")
    check(manifest.last_model_for("coder", PROJ, exclude="newer-team") == "opus", "exclude 自己 → 退回上一代 opus")

    # updated_at 壞值不炸、且不排序到最前
    manifest.ensure_team("bad-ts", cwd=PROJ)
    manifest.record_teammate("bad-ts", "coder", session_id="s9", model="haiku")
    import json as _j
    pth = manifest.path("bad-ts"); dd = _j.load(open(pth, encoding="utf-8")); dd["updated_at"] = "not-a-number"
    _j.dump(dd, open(pth, "w", encoding="utf-8"))
    check(manifest.last_model_for("coder", PROJ) == "fable", "updated_at 壞值 → 當 0，不炸也不搶最新")
    # 最新一代 model 不合格 → 退到更舊的合格候選
    time.sleep(1.1)   # updated_at 秒級，平手時走字典序，測試要避開平手
    manifest.ensure_team("bogus-latest", cwd=PROJ)
    manifest.record_teammate("bogus-latest", "coder", session_id="s10", model="gpt-9000")
    check(manifest.last_model_for("coder", PROJ) == "gpt-9000", "無 accept → 照最新回傳（呼叫方自己驗）")
    check(manifest.last_model_for("coder", PROJ, accept=lambda m: m in ("sonnet", "opus", "haiku", "fable")) == "fable",
          "accept 過濾：最新不合格 → 退到較舊合格的 fable")
    manifest.dismiss("bogus-latest")
    check(manifest.last_model_for("coder", PROJ, accept=lambda m: m != "gpt-9000") == "fable", "dismissed 不炸、仍可過濾")
    os.remove(manifest.path("bogus-latest"))
    # 相對路徑 cwd 等價
    cur = os.getcwd(); os.chdir(_TMP)
    try:
        check(manifest.last_model_for("coder", "projA") == "fable", "相對 cwd 正規化為絕對後命中")
    finally:
        os.chdir(cur)

    # 壞檔不炸
    with open(os.path.join(_TMP, ".zat_team_broken.json"), "w") as f:
        f.write("{not json")
    check(manifest.last_model_for("coder", PROJ) == "fable", "壞 manifest 跳過不炸")

    # teamops.add 整合：本團隊空 → 應採用歷史值（攔截 _add_impl 看實際傳入的 model）
    import teamops
    got = {}
    def fake_add_impl(session, name, model="sonnet", no_wait=False, work_dir=None):
        got[name] = model; return 0
    teamops._add_impl = fake_add_impl
    teamops.add("brand-new", "coder", model=None, work_dir=PROJ)
    teamops.add("brand-new", "integrator", model=None, work_dir=PROJ)
    teamops.add("brand-new", "tester", model="haiku", work_dir=PROJ)
    check(got.get("coder") == "fable", f"add 無 --model → 沿用同專案歷史 fable（{got.get('coder')}）")
    check(got.get("integrator") == "sonnet", "add 無歷史 → 預設 sonnet")
    check(got.get("tester") == "haiku", "顯式 --model 最優先")
    # 本團隊 manifest 已有紀錄時優先本團隊
    time.sleep(1.1)
    manifest.ensure_team("brand-new", cwd=PROJ)
    manifest.record_teammate("brand-new", "coder", session_id="s5", model="opus")
    teamops.add("brand-new", "coder", model=None, work_dir=PROJ)
    check(got.get("coder") == "opus", "本團隊 manifest 有紀錄 → 優先本團隊")

    # transcript 優先於 manifest：上一代 manifest 記 fable，但 transcript 最後觀測 opus（pane 內 /model）
    teamops._detect_model_from_transcript = lambda sid, cwd=None, root=None: "haiku" if sid == "s5" else None
    teamops.add("brand-new-2", "coder", model=None, work_dir=PROJ)
    check(got.get("coder") == "haiku", f"transcript 最後觀測模型優先於 manifest（brand-new manifest=opus, transcript=haiku → {got.get('coder')}）")
    def _boom(sid, cwd=None, root=None):
        raise RuntimeError("boom")
    teamops._detect_model_from_transcript = _boom
    teamops.add("brand-new-3", "coder", model=None, work_dir=PROJ)
    check(got.get("coder") == "opus", f"transcript 讀取炸掉 → 退最新一代 manifest 值（brand-new=opus）不中斷 add（{got.get('coder')}）")

    # 尾讀逐級放大：最後一個 "model" 距檔尾 100KB（> 64KB），舊版讀不到，新版要抓到
    import importlib; importlib.reload(teamops)
    big = os.path.join(_TMP, "big.jsonl")
    with open(big, "wb") as f:
        f.write(b'{"message":{"model":"claude-sonnet-5"}}\n')
        f.write(b'{"message":{"model":"claude-opus-5"}}\n')
        f.write(b'{"pad":"' + b"x" * (100 * 1024) + b'"}\n')
    check(teamops._tail_last_model(big, tail_bytes=65536) is None, "空白對照：只讀 64KB 抓不到（重現舊症狀）")
    check(teamops._tail_last_model(big) == "claude-opus-5", "逐級放大後抓到最後一個 model")
    small = os.path.join(_TMP, "small.jsonl")
    with open(small, "wb") as f:
        f.write(b'{"pad":"nomodel"}\n')
    check(teamops._tail_last_model(small) is None, "整檔無 model → None 不誤報")
finally:
    import shutil; shutil.rmtree(_TMP, ignore_errors=True)

print("FAIL" if _fail else "ALL PASS", _fail)
sys.exit(1 if _fail else 0)
