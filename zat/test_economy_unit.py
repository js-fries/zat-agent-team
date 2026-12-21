import argparse
import io
import json
import os
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import bus
import main_compact as c
import zat


def run():
    with tempfile.TemporaryDirectory() as root, patch.object(bus, "_BASE", root), \
            patch.object(c.t, "_ROLE_BASE", root), patch.dict(os.environ, ZELLIJ_SESSION_NAME="s"):
        tp = Path(root) / "id.jsonl"
        tp.write_text(json.dumps(dict(type="system", subtype="compact_boundary", uuid="a")) +
                      "\n" + json.dumps(dict(type="assistant", message=dict(usage=dict(input_tokens=420000)))))

        def stop(active=False):
            buf = io.StringIO()
            data = dict(session_id="id", transcript_path=str(tp), stop_hook_active=active)
            with redirect_stdout(buf), patch("sys.stdin", io.StringIO(json.dumps(data))):
                zat.cmd_hook_poll(argparse.Namespace(agent="MAIN", session="s", event="Stop"))
            return buf.getvalue()

        assert not stop()
        bus.append("s", to="MAIN", frm="coder", body="check delivery")
        assert not stop(True)
        result = json.loads(stop())
        assert result["decision"] == "block" and "check delivery" in result["reason"]
        assert not stop()
        stats = c.read(c.stats_path("s", "MAIN"))
        assert stats["context_tokens"] == 420000 and stats["compactions_seen"] == 1
        assert stats["stops"] == 3 and stats["inbox_continuations"] == 1
        with patch.object(c.t.registry, "load", return_value={}), \
                patch.object(c.t, "ctx_usage_snapshot", side_effect=lambda *a: {"MAIN": None}):
            assert "核對 HUD" in c.t.context_watch("s", "MAIN")
    print("PASS Stop silence, unread once, stats, HUD fallback")


if __name__ == "__main__":
    run()
