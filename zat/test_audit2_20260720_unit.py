"""2026-07-20 第二輪體檢修補單元測試（Codex+AGY 雙顧問審查後接手的 4 項殘留）。

跑：python -X utf8 test_audit2_20260720_unit.py
全程用臨時 _BASE 隔離，不碰真實 ~/.claude、不碰任何現役團隊資料。

涵蓋：
  #1 manifest 損毀檔 fail-closed（mutator raise ManifestCorrupt、不以空骨架覆寫、備份+原檔保留）
  #2 resume-list choices 原子寫（valid JSON、無 .tmp 殘留、resolve_pick 正確、崩潰不留半截）
  #3 UTF-8 讀取容錯（壞編碼行跳過保留好行；狀態檔損毀走既有分支不裸崩）
  #4 bus.clear per-inbox 鎖（happy path 清乾淨；busy/OSError 容忍不崩）
"""
from __future__ import annotations

import os
import sys
import json
import glob
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bus          # noqa: E402
import manifest     # noqa: E402
import registry     # noqa: E402
import teamops      # noqa: E402

_fail = 0


def check(cond, desc):
    global _fail
    print(("  [PASS] " if cond else "  [FAIL] ") + desc)
    if not cond:
        _fail += 1


def _point_base(tmp: str) -> None:
    """把三個狀態模組的 _BASE 與 manifest 全域鎖指到臨時目錄。"""
    bus._BASE = tmp
    manifest._BASE = tmp
    manifest._MLOCK = os.path.join(tmp, ".zat_manifest.lock")
    registry._BASE = tmp
    teamops._ROLE_BASE = tmp   # rolefile 也進沙箱（2026-09-06 防漏到真實 ~/.claude）


# ───────────────────── #1 manifest fail-closed ─────────────────────
def test_manifest_missing_is_new_team():
    with tempfile.TemporaryDirectory() as tmp:
        _point_base(tmp)
        s = "m-missing"
        # 檔不存在＝正常新團隊：load 與 _load_for_write 都回骨架、都不 raise
        check(manifest.load(s)["teammates"] == {}, "#1 缺檔 load()→空骨架（新團隊）")
        check(manifest._load_for_write(s)["teammates"] == {}, "#1 缺檔 _load_for_write()→骨架不 raise")


def test_manifest_corrupt_failclosed_no_wipe():
    with tempfile.TemporaryDirectory() as tmp:
        _point_base(tmp)
        s = "m-corrupt"
        # 先建有隊員的真實團隊
        manifest.ensure_team(s, cwd="/w")
        manifest.record_teammate(s, "coder", session_id="U1", model="sonnet")
        manifest.record_teammate(s, "tester", session_id="U2", model="sonnet")
        p = manifest.path(s)
        orig = open(p, encoding="utf-8").read()
        # 模擬半寫/損毀（例如手動編輯或 crash 留下壞 JSON）
        with open(p, "w", encoding="utf-8") as f:
            f.write('{ "teammates": {  BROKEN')
        broken = open(p, encoding="utf-8").read()

        # 唯讀 load() 仍寬容回骨架（供 .get 型呼叫端降級不崩）
        check(manifest.load(s)["teammates"] == {}, "#1 損毀檔唯讀 load()→骨架不崩")

        # 會 save 的 mutator 一律 fail-closed raise，不得以空骨架覆寫
        raised = False
        try:
            manifest.record_teammate(s, "integrator", session_id="U3")
        except manifest.ManifestCorrupt:
            raised = True
        check(raised, "#1 損毀檔上跑 mutator→raise ManifestCorrupt（不 wipe）")
        check(open(p, encoding="utf-8").read() == broken, "#1 損毀原檔保留、未被空骨架覆寫")
        check(len(glob.glob(p + ".corrupt.*")) >= 1, "#1 損毀檔已備份 .corrupt.<ts> 副本")

        # 其他 mutator 同樣 fail-closed
        for fn in (lambda: manifest.set_title(s, "x"),
                   lambda: manifest.ensure_team(s, cwd="/w2"),
                   lambda: manifest.set_resume_backend(s, "window"),
                   lambda: manifest.mark_closed(s)):
            r = False
            try:
                fn()
            except manifest.ManifestCorrupt:
                r = True
            check(r, "#1 mutator fail-closed（不覆寫損毀檔）")
        # ManifestCorrupt 帶備份路徑（誠實回報用）
        try:
            manifest.record_teammate(s, "z", session_id="Z")
        except manifest.ManifestCorrupt as e:
            check(getattr(e, "backup", "MISSING") is None or os.path.exists(e.backup),
                  "#1 ManifestCorrupt.backup=實際備份路徑或 None（誠實）")


def test_manifest_valid_json_wrong_schema():
    # Codex 複審：合法 JSON 但頂層 null/list/str，或 teammates 非 dict → 也算損毀，不得 AttributeError 裸崩
    for payload, desc in (("null", "頂層 null"), ("[1,2]", "頂層 list"),
                          ('"hi"', "頂層 str"), ('{"teammates": null}', "teammates=null"),
                          ('{"teammates": [1]}', "teammates=list")):
        with tempfile.TemporaryDirectory() as tmp:
            _point_base(tmp)
            s = "m-schema"
            with open(manifest.path(s), "w", encoding="utf-8") as f:
                f.write(payload)
            # 唯讀 load 不崩、回骨架
            crashed = False
            try:
                d = manifest.load(s)
            except Exception:
                crashed = True
            check(not crashed and d["teammates"] == {}, f"#1 唯讀 load 容忍壞 schema（{desc}）")
            # mutator fail-closed
            raised = False
            try:
                manifest.record_teammate(s, "a", session_id="A")
            except manifest.ManifestCorrupt:
                raised = True
            check(raised, f"#1 mutator 對壞 schema fail-closed（{desc}）")


def test_manifest_teammate_value_not_dict():
    # Codex 三審：{"teammates": {"alice": null}} teammates 是 dict 但成員 value 非 dict → 亦視損毀
    with tempfile.TemporaryDirectory() as tmp:
        _point_base(tmp)
        s = "m-tmval"
        with open(manifest.path(s), "w", encoding="utf-8") as f:
            f.write('{"status":"active","teammates":{"alice":null,"bob":123}}')
        crashed = False
        try:
            d = manifest.load(s)
        except Exception:
            crashed = True
        check(not crashed and d["teammates"] == {}, "#1 唯讀 load 容忍隊員 value 非 dict")
        raised = False
        try:
            manifest.record_teammate(s, "carol", session_id="C")
        except manifest.ManifestCorrupt:
            raised = True
        check(raised, "#1 隊員 value 非 dict → mutator fail-closed（防 tm.update 裸崩）")


def test_noncreate_mutator_missing_is_ManifestMissing():
    # Codex 三審：非建團操作（rekey/backend/close/dismiss）遇缺檔不建幽靈 manifest
    with tempfile.TemporaryDirectory() as tmp:
        _point_base(tmp)
        # rekey：old 不存在 → ManifestMissing，且不產生 new 幽靈檔
        raised = False
        try:
            manifest.rekey("ghost-old", "ghost-new")
        except manifest.ManifestMissing:
            raised = True
        check(raised, "#3 rekey 缺 old manifest → ManifestMissing")
        check(not os.path.exists(manifest.path("ghost-new")), "#3 rekey 缺檔未建無隊員的幽靈 new manifest")
        # set_resume_backend：缺檔 → ManifestMissing，不建檔
        raised = False
        try:
            manifest.set_resume_backend("ghost-b", "window")
        except manifest.ManifestMissing:
            raised = True
        check(raised, "#3 set_resume_backend 缺檔 → ManifestMissing")
        check(not os.path.exists(manifest.path("ghost-b")), "#3 set_resume_backend 缺檔未建幽靈檔")
        # mark_closed / dismiss：缺檔 → 安靜 no-op（不 raise、不建檔）
        crashed = False
        try:
            manifest.mark_closed("ghost-c")
            r = manifest.dismiss("ghost-d")
        except Exception:
            crashed = True
        check(not crashed and r is False, "#3 mark_closed/dismiss 缺檔安靜 no-op（dismiss 回 False）")
        check(not os.path.exists(manifest.path("ghost-c")) and not os.path.exists(manifest.path("ghost-d")),
              "#3 mark_closed/dismiss 缺檔未建幽靈檔")
        # 對照：建團類 ensure_team 缺檔仍正常建立
        manifest.ensure_team("real-new", cwd="/w")
        check(os.path.exists(manifest.path("real-new")), "#3 對照：ensure_team（建團類）缺檔仍正常建立")


def test_manifest_oserror_not_corrupt():
    # AGY 複審：權限/IO 類 OSError 不可誤判為 ManifestCorrupt。用『path 指向目錄』模擬 open 失敗
    # （IsADirectoryError/PermissionError ⊂ OSError，非 ValueError/FileNotFoundError）→ 應原樣拋 OSError。
    with tempfile.TemporaryDirectory() as tmp:
        _point_base(tmp)
        s = "m-oserr"
        os.makedirs(manifest.path(s), exist_ok=True)   # 把 manifest 路徑做成目錄
        got = None
        try:
            manifest._load_for_write(s)
        except manifest.ManifestCorrupt:
            got = "corrupt"
        except OSError:
            got = "oserror"
        check(got == "oserror", "#1 OSError（非損毀）原樣拋出、未誤判 ManifestCorrupt")


# ───────────────────── #2 choices 原子寫 ─────────────────────
def test_choices_atomic_and_resolvable():
    with tempfile.TemporaryDirectory() as tmp:
        _point_base(tmp)
        cpath = os.path.join(tmp, ".zat_resume_choices.json")
        teamops._choices_path = lambda: cpath          # 導向臨時檔
        teamops.zj.list_sessions = lambda: []          # 解耦 zellij：active 團隊皆算中斷
        # 建兩個可 resume 的中斷團隊
        for s, t in (("c-alpha", "任務A"), ("c-beta", "任務B")):
            manifest.ensure_team(s, cwd="/w", title=t)
            manifest.record_teammate(s, "coder", session_id="X", model="sonnet")

        items = teamops.resume_list("c-cur")
        check(len(items) >= 2, f"#2 resume_list 列出中斷團隊（{len(items)}）")
        # 產物是合法 JSON、無 .tmp 殘留
        with open(cpath, encoding="utf-8") as f:
            data = json.load(f)
        check("choices" in data and len(data["choices"]) >= 2, "#2 choices 檔為合法 JSON")
        check(glob.glob(os.path.join(tmp, ".zat_choices_*.tmp")) == [], "#2 原子寫無 .tmp 殘留")
        # resolve_pick 正確映射
        idx = items[0]["index"]
        check(teamops.resolve_pick(idx) == items[0]["session"], "#2 resolve_pick 正確映射編號→session")
        check(teamops.resolve_pick(999) is None, "#2 resolve_pick 越界回 None")


# ───────────────────── #3 UTF-8 讀取容錯 ─────────────────────
def test_bus_reader_skips_bad_utf8_keeps_good():
    with tempfile.TemporaryDirectory() as tmp:
        _point_base(tmp)
        s = "u-bus"
        bus.append(s, to="beta", frm="alpha", body="好訊息1")
        bus.append(s, to="beta", frm="alpha", body="好訊息2")
        # 在收件箱中間插入一行非 UTF-8 位元組（模擬手動 ANSI/CP950 編輯或污染）
        p = bus.inbox_path(s, "beta")
        with open(p, "ab") as f:
            f.write(b"\xb0\xea\xa6\x6e bad-cp950 line\n")   # 非 UTF-8
        bus.append(s, to="beta", frm="alpha", body="好訊息3")
        msgs = bus._all_msgs(s, "beta")
        bodies = [m.get("body") for m in msgs]
        check(bodies == ["好訊息1", "好訊息2", "好訊息3"],
              f"#3 壞編碼行跳過、三則好訊息全保留（得 {bodies}）")


def test_convo_reader_skips_bad_utf8():
    with tempfile.TemporaryDirectory() as tmp:
        _point_base(tmp)
        s = "u-convo"
        bus.log_convo(s, "MAIN", "coder", "派工A")
        with open(bus.convo_path(s), "ab") as f:
            f.write(b"\xff\xfe non-utf8\n")
        bus.log_convo(s, "coder", "MAIN", "回報B")
        got = [m.get("body") for m in bus.read_convo(s)]
        check(got == ["派工A", "回報B"], f"#3 convo 壞行跳過、好行保留（得 {got}）")


def test_append_count_survives_bad_utf8():
    with tempfile.TemporaryDirectory() as tmp:
        _point_base(tmp)
        s = "u-append"
        p = bus.inbox_path(s, "beta")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(b"\xb0\xea\xa6\x6e not utf8\n")   # 收件箱首行就是壞編碼
        # append 主路徑不得因計行解碼而裸崩
        nid = bus.append(s, to="beta", frm="alpha", body="新訊息")
        check(isinstance(nid, int) and nid >= 2, "#3 收件箱含壞編碼行時 append 仍成功不崩")


def test_state_file_bad_utf8_not_crash():
    with tempfile.TemporaryDirectory() as tmp:
        _point_base(tmp)
        # manifest 壞編碼：唯讀 load 回骨架、mutator fail-closed（皆不裸崩）
        s = "u-mani"
        with open(manifest.path(s), "wb") as f:
            f.write(b"\xff\xfe\x00 not utf8 json")
        check(manifest.load(s)["teammates"] == {}, "#3 manifest 壞編碼唯讀 load 回骨架")
        raised = False
        try:
            manifest.ensure_team(s, cwd="/w")
        except manifest.ManifestCorrupt:
            raised = True
        check(raised, "#3 manifest 壞編碼 mutator fail-closed")
        # registry 壞編碼：回空（可重建，非權威狀態）
        rs = "u-reg"
        with open(registry._path(rs), "wb") as f:
            f.write(b"\xff\xfe not utf8")
        check(registry.load(rs)["teammates"] == {}, "#3 registry 壞編碼回空不崩")


def test_registry_teammates_schema():
    # Codex 四審：registry.load 對 teammates 非 dict / 成員 value 非 dict 需回空骨架，防 set_teammate 裸崩
    with tempfile.TemporaryDirectory() as tmp:
        _point_base(tmp)
        for payload, desc in (('{"teammates": null}', "teammates=null"),
                              ('{"teammates": [1,2]}', "teammates=list"),
                              ('{"teammates": {"a": null}}', "成員 value=null"),
                              ('[1,2,3]', "頂層 list")):
            rs = "reg-schema"
            with open(registry._path(rs), "w", encoding="utf-8") as f:
                f.write(payload)
            crashed = False
            try:
                d = registry.load(rs)
                # 載入後接著 set_teammate 不得裸崩（模擬真實使用）
                registry.set_teammate(rs, "coder", pane_id="p1")
            except Exception:
                crashed = True
            check(not crashed, f"#4 registry 壞 schema 安全回空、set_teammate 不崩（{desc}）")
            os.unlink(registry._path(rs))


# ───────────────────── #4 bus.clear per-inbox 鎖 ─────────────────────
def test_clear_happy_removes_dir():
    with tempfile.TemporaryDirectory() as tmp:
        _point_base(tmp)
        s = "cl-happy"
        bus.append(s, to="beta", frm="alpha", body="msg")
        bus.append(s, to="gamma", frm="alpha", body="msg")
        bus.read_new(s, "beta")   # 產生 .seen 水印
        d = bus._dir(s)
        check(os.path.isdir(d), "#4 clear 前 bus 目錄存在")
        bus.clear(s)
        check(not os.path.isdir(d), "#4 clear 後 bus 目錄已刪除")


def test_clear_tolerates_oserror():
    with tempfile.TemporaryDirectory() as tmp:
        _point_base(tmp)
        s = "cl-busy"
        bus.append(s, to="beta", frm="alpha", body="msg")
        d = bus._dir(s)
        # 在 bus 目錄內塞一個非空子目錄：對它 unlink 會 OSError → clear 須容忍不崩、不拋
        sub = os.path.join(d, "stuck_subdir")
        os.makedirs(sub, exist_ok=True)
        open(os.path.join(sub, "x"), "w").close()
        crashed = False
        try:
            bus.clear(s)
        except Exception as e:  # noqa: BLE001
            crashed = True
            print("     unexpected:", e)
        check(not crashed, "#4 clear 遇 OSError（非空子目錄）容忍不崩")
        # beta 收件箱已被刪（可清的都清了）
        check(not os.path.exists(bus.inbox_path(s, "beta")), "#4 可刪的收件箱仍被清除")


def test_clear_skips_locked_inbox_no_forcedelete():
    # Codex 複審最嚴重項：拿不到 per-inbox 鎖時**不可強刪**（會破壞鎖保護、讓 writer 續寫已刪 inode）。
    # 用 monkeypatch 讓某 inbox 的鎖必定 LockTimeout，驗證該收件箱被保留、其他被清、且不崩。
    with tempfile.TemporaryDirectory() as tmp:
        _point_base(tmp)
        s = "cl-locked"
        bus.append(s, to="beta", frm="alpha", body="held")
        bus.append(s, to="gamma", frm="alpha", body="free")
        locked_lock = bus._lock_path(s, "beta")
        _orig = bus.file_lock

        import contextlib as _ctx
        def _fake_lock(path, timeout=10.0, poll=0.1):
            if path == locked_lock:
                raise bus.LockTimeout("模擬 beta 收件箱正被占用")
            return _orig(path, timeout=timeout, poll=poll)
        bus.file_lock = _fake_lock
        try:
            crashed = False
            try:
                bus.clear(s)
            except Exception as e:  # noqa: BLE001
                crashed = True
                print("     unexpected:", e)
        finally:
            bus.file_lock = _orig
        check(not crashed, "#4 clear 遇持鎖收件箱不崩")
        check(os.path.exists(bus.inbox_path(s, "beta")), "#4 拿不到鎖的收件箱被保留（不強刪）")
        check(os.path.exists(locked_lock), "#4 拿不到鎖的 .lock 檔亦保留（不破壞鎖語義）")
        check(not os.path.exists(bus.inbox_path(s, "gamma")), "#4 其他可鎖收件箱正常清除")


def test_clear_skipped_preserves_seen_no_replay():
    # Codex 三審 regression：跳過(取不到鎖)的 inbox，其 .seen 水印必須保留，否則下次全量重播＝重複投遞
    with tempfile.TemporaryDirectory() as tmp:
        _point_base(tmp)
        s = "cl-seen"
        bus.append(s, to="beta", frm="alpha", body="m1")
        bus.read_new(s, "beta")                       # 推進水印（產生 .seen_beta）
        seen_p = bus._seen_path(s, "beta")
        check(os.path.exists(seen_p), "#4 前置：.seen 水印存在")
        locked = bus._lock_path(s, "beta")
        _orig = bus.file_lock
        def _fake(path, timeout=10.0, poll=0.1):
            if path == locked:
                raise bus.LockTimeout("beta busy")
            return _orig(path, timeout=timeout, poll=poll)
        bus.file_lock = _fake
        try:
            bus.clear(s)
        finally:
            bus.file_lock = _orig
        check(os.path.exists(bus.inbox_path(s, "beta")), "#4 跳過的收件箱保留")
        check(os.path.exists(seen_p), "#4 跳過的收件箱其 .seen 水印亦保留（不刪→下次不重播）")


def test_clear_tolerates_lock_oserror():
    # Codex 五審：file_lock 取鎖流程本身可能拋一般 OSError（makedirs/開鎖檔權限/ACL/防毒），
    # clear 只攔 LockTimeout 會裸腰斬 close-all/gc。驗證 clear 對 OSError 亦容忍、不崩、保留檔案。
    with tempfile.TemporaryDirectory() as tmp:
        _point_base(tmp)
        s = "cl-lockerr"
        bus.append(s, to="beta", frm="alpha", body="m")
        bus.log_convo(s, "MAIN", "beta", "convo")
        _orig = bus.file_lock
        def _fake(path, timeout=10.0, poll=0.1):
            raise PermissionError("模擬取鎖流程 OSError（防毒/ACL）")
        bus.file_lock = _fake
        try:
            crashed = False
            try:
                bus.clear(s)
            except Exception as e:  # noqa: BLE001
                crashed = True
                print("     unexpected:", e)
        finally:
            bus.file_lock = _orig
        check(not crashed, "#4 file_lock 拋 OSError 時 clear 不裸崩（close-all 不腰斬）")
        check(os.path.exists(bus.inbox_path(s, "beta")), "#4 取鎖 OSError→收件箱保留交 GC")
        check(os.path.exists(bus.convo_path(s)), "#4 取鎖 OSError→convo 正本保留")


def test_clear_does_not_delete_convo_via_wrong_lock():
    # Codex 三審高嚴重項：convo.jsonl 不可被當隊員、用錯的 .bus_convo.lock 刪除。
    # 模擬 .convo.lock 被 log_convo 持有時 clear → convo 正本必須保留（不繞過 convo 鎖）。
    with tempfile.TemporaryDirectory() as tmp:
        _point_base(tmp)
        s = "cl-convo"
        bus.log_convo(s, "MAIN", "coder", "重要派工正本")
        bus.append(s, to="coder", frm="MAIN", body="inbox msg")
        convo_lock = bus._convo_lock(s)
        _orig = bus.file_lock
        def _fake(path, timeout=10.0, poll=0.1):
            if path == convo_lock:                    # 模擬 convo 鎖被 log_convo 占用
                raise bus.LockTimeout("convo busy")
            return _orig(path, timeout=timeout, poll=poll)
        bus.file_lock = _fake
        try:
            bus.clear(s)
        finally:
            bus.file_lock = _orig
        check(os.path.exists(bus.convo_path(s)), "#4 convo 鎖被持有時 convo.jsonl 正本保留（未被誤刪）")
        check(bus.read_convo(s)[0]["body"] == "重要派工正本", "#4 convo 內容完好可讀")


def test_model_family_maps_to_alias():
    # v2（2026-07-20）：只記家族別名、不記版號；掃已知家族子字串；認不出/非字串回 ""
    cases = {
        "claude-sonnet-5": "sonnet", "claude-fable-5": "fable",
        "claude-opus-4-8": "opus", "claude-haiku-4-5-20251001": "haiku",
        "claude-3-7-sonnet-20250219": "sonnet",   # 舊式順序 id 也能靠子字串辨識（Codex#4）
        "opus": "opus", "sonnet": "sonnet", "": "",
        "claude-unknownfam-9": "",                # 認不出 → ""（不回完整版號）
        "gpt-4o": "", None: "", 123: "",          # 非 Claude / 非字串 → ""
    }
    ok = True
    for mid, want in cases.items():
        got = teamops._model_family(mid)
        if got != want:
            ok = False
            print(f"     _model_family({mid!r})={got!r} 期望 {want!r}")
    check(ok, "v2 模型 id → 家族別名（子字串辨識、認不出回空、防非字串）")


def test_detect_model_from_transcript():
    # v2 resume 還原 native /model：優先 cwd 精準推導，退一層 glob 唯一命中，多檔不猜
    with tempfile.TemporaryDirectory() as tmp:
        sid = "9c7d0a38-e159-45be-b0ba-7d7c94dff2d2"
        cwd = r"D:\proj\Foo_Bar\src"
        import re as _re
        enc = _re.sub(r"[^A-Za-z0-9]", "-", cwd)
        pdir = os.path.join(tmp, enc)
        os.makedirs(pdir, exist_ok=True)
        with open(os.path.join(pdir, sid + ".jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "assistant", "message": {"model": "claude-sonnet-5"}}) + "\n")
            f.write(json.dumps({"type": "user", "message": {"role": "user"}}) + "\n")
            f.write(json.dumps({"type": "assistant", "message": {"model": "claude-fable-5"}}) + "\n")
        # cwd 精準推導 → 讀到最後模型 fable
        check(teamops._detect_model_from_transcript(sid, cwd=cwd, root=tmp) == "fable",
              "#model cwd 精準推導 → 最後模型 fable")
        # 無 cwd → 退一層 glob 唯一命中仍可
        check(teamops._detect_model_from_transcript(sid, root=tmp) == "fable",
              "#model 無 cwd → 一層 glob 唯一命中 fable")
        # 造第二個同 sid（另一 proj）→ 無 cwd 時多檔 → None（不猜）；有 cwd 仍精準命中
        pdir2 = os.path.join(tmp, "other-proj")
        os.makedirs(pdir2, exist_ok=True)
        with open(os.path.join(pdir2, sid + ".jsonl"), "w", encoding="utf-8") as f:
            f.write(json.dumps({"message": {"model": "claude-haiku-4-5"}}) + "\n")
        check(teamops._detect_model_from_transcript(sid, root=tmp) is None,
              "#model 多檔同 sid + 無 cwd → None（不猜）")
        check(teamops._detect_model_from_transcript(sid, cwd=cwd, root=tmp) == "fable",
              "#model 多檔時 cwd 仍精準命中正確 transcript")
        # session_id 格式閘：路徑逃逸/空 → None
        check(teamops._detect_model_from_transcript("../../x", cwd=cwd, root=tmp) is None,
              "#model 非法 session_id → None（防逃逸）")
        check(teamops._detect_model_from_transcript("", cwd=cwd, root=tmp) is None,
              "#model 空 session_id → None")
        # 查無 → None
        check(teamops._detect_model_from_transcript("aaaaaaaa-0000-0000-0000-000000000000",
                                                    cwd=cwd, root=tmp) is None,
              "#model 查無 transcript → None")
        # 壞編碼行 + tail-read 仍抓到 opus
        sid2 = "bbbbbbbb-1111-1111-1111-111111111111"
        with open(os.path.join(pdir, sid2 + ".jsonl"), "wb") as f:
            f.write(b'\xff\xfe garbage line\n')
            f.write((json.dumps({"message": {"model": "claude-opus-4-8"}}) + "\n").encode("utf-8"))
        check(teamops._detect_model_from_transcript(sid2, cwd=cwd, root=tmp) == "opus",
              "#model 壞編碼行 + tail-read 仍讀到最後 opus")


def test_readers_missing_return_empty():
    # TOCTOU/缺檔：reader 對不存在的收件箱/convo 回 []（try/except FileNotFoundError），不裸崩
    with tempfile.TemporaryDirectory() as tmp:
        _point_base(tmp)
        s = "r-missing"
        check(bus._all_msgs(s, "nobody") == [], "#3 缺收件箱 _all_msgs 回 []")
        check(bus.read_convo(s) == [], "#3 缺 convo read_convo 回 []")
        check(bus.unread_count(s, "nobody") == 0, "#3 缺收件箱 unread_count 回 0")


def run():
    for fn in (
        test_manifest_missing_is_new_team,
        test_manifest_corrupt_failclosed_no_wipe,
        test_manifest_valid_json_wrong_schema,
        test_manifest_teammate_value_not_dict,
        test_noncreate_mutator_missing_is_ManifestMissing,
        test_manifest_oserror_not_corrupt,
        test_choices_atomic_and_resolvable,
        test_bus_reader_skips_bad_utf8_keeps_good,
        test_convo_reader_skips_bad_utf8,
        test_append_count_survives_bad_utf8,
        test_state_file_bad_utf8_not_crash,
        test_registry_teammates_schema,
        test_clear_happy_removes_dir,
        test_clear_tolerates_oserror,
        test_clear_skips_locked_inbox_no_forcedelete,
        test_clear_skipped_preserves_seen_no_replay,
        test_clear_tolerates_lock_oserror,
        test_clear_does_not_delete_convo_via_wrong_lock,
        test_model_family_maps_to_alias,
        test_detect_model_from_transcript,
        test_readers_missing_return_empty,
    ):
        print(f"— {fn.__name__} —")
        fn()
    print()
    if _fail:
        print(f"FAIL: {_fail} 項")
        sys.exit(1)
    print("PASS (all)")


if __name__ == "__main__":
    run()
