import contextlib
import io
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

import bus
import handoff
import manifest
import recall
import teamops
import zat


def ask(*args):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        zat.main(["--session", "same", "recall", *args])
    return buf.getvalue()


def run(tmp):
    root = tmp / "one"
    (root / "ai_agent").mkdir(parents=True)
    (root / "ai_agent/project.json").write_text("{}")
    (root / "md").mkdir()
    (root / "md/project_rules.md").touch()
    assert recall.project_root(root / "ai_agent") == root
    path = root / "ai_agent/tickets/T/decisions/DEC-0032.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"topic":"示例"}', encoding="utf8")
    info = {"cwd": str(root), "epoch": 1}
    with patch.object(manifest, "load", return_value=info):
        bus.log_convo("same", "coder", "MAIN", "第一輪交付")
        bus.append("same", "MAIN", "coder", "待確認交接")
        assert "示例" in ask("DEC-0032")
        later = path.with_name("DEC-0033.json")
        later.write_text('{"decision":"DEC-0032 視為 superseded"}', encoding="utf8")
        hit = ask("DEC-0032", "--limit", "1")
        assert "[uncertain]" in hit and "DEC-0033.json" in hit
        later.unlink()
        assert "第一輪交付" in ask("--agent", "coder")
        assert "第一輪交付" in ask("--id", "1")
        focus = root / "ai_agent/status/focus_lead.txt"
        focus.parent.mkdir()
        focus.write_text("RTL r020", encoding="utf8")
        os.utime(focus, (1000, 1000))
        (root / "md/progress.md").write_text("# progress\n- 舊紀錄\n- RTL r026", encoding="utf8")
        assert "可能過期" in ask("--agent", "MAIN", "--kind", "focus")
        latest = ask("--kind", "progress")
        assert "r026" in latest and "舊紀錄" not in latest
        assert bus.unread_count("same", "MAIN") == 1
        path.write_text('{"status":"superseded"}', encoding="utf8")
        assert "[uncertain]" in ask("DEC-0032")
        path.unlink()
        assert "查無" in ask("DEC-0032")
        bus.log_convo("same", "tester", "MAIN", "token=demo_hidden")
        assert "demo_hidden" not in ask()
        assert bus.clear("same", archive=True)
        assert "待確認交接" in ask("--kind", "handoff")
        assert ask().count("第一輪交付") == 1
        assert bus.clear("same", archive=True)
        assert ask().count("第一輪交付") == 1
        info["epoch"] = 2
        bus.log_convo("same", "coder", "MAIN", "新一輪")
        assert "same@2" in ask() and "same@1" in ask()
        assert "新一輪" in ask("--agent", "coder", "--limit", "1")
        zat.main(["--session", "same", "remember", "lesson", "核對腳位"])
        assert "核對腳位" in ask("--kind", "lesson")
        with patch.object(recall, "save_log", side_effect=OSError):
            assert not bus.clear("same", archive=True)
        assert Path(bus.convo_path("same")).exists()
        assert bus.clear("same", archive=True)
        info.update(cwd=str(tmp / "two"), epoch=3)
        assert "第一輪交付" not in ask() and "新一輪" not in ask()
        info["cwd"] = str(root)
        lead = root / "ai_agent/status/focus_lead.txt"
        lead.parent.mkdir(exist_ok=True)
        lead.write_text("RTL r020")
        verdict = root / "ai_agent/verdicts/rtl.json"
        verdict.parent.mkdir(exist_ok=True)
        verdict.write_text('{"stage":"RTL","rev":"r026"}')
        (root / "md/progress.md").write_text("progress")
        assert handoff.check("same") is False
        lead.write_text("RTL r026")
        with patch.object(handoff, "clean_head", return_value="abc") as head, patch.object(handoff.subprocess, "run") as run_docs:
            run_docs.return_value.stdout = b"DOCS_VALID\r\n"
            run_docs.return_value.returncode = 1
            assert not handoff.check("same", True) and not handoff.check("same")
            run_docs.return_value.returncode = 0
            assert handoff.check("same", True) and handoff.check("same")
            head.return_value = "def"
            assert not handoff.check("same")
        with patch.object(bus, "convo_for", return_value=[
                {"from":"MAIN", "to":"tester", "body":str(i) + "x"*3000} for i in range(1447)]):
            preview = teamops._main_preview("same")
            assert "1446x" in preview and len(preview) < 800
    print("PASS recall: project, epoch, archive, failure, redaction, handoff, evidence, preview")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory, patch.object(bus, "_BASE", directory), \
            patch.object(recall, "HOME", Path(directory) / "archive"):
        run(Path(directory))
