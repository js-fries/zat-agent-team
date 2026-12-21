import os
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

import main_compact as c


def run():
    with tempfile.TemporaryDirectory() as root, patch.object(c.t, "_ROLE_BASE", root), \
            patch.dict(os.environ, CLAUDE_ZAT_AGENT="MAIN", ZELLIJ_SESSION_NAME="s"), \
            patch.object(c.manifest, "load", return_value={"epoch": 3, "status": "active"}) as manifest, \
            patch.object(c.t, "_resolve_handle", return_value=Mock(backend="zellij", runtime_id="0")), \
            patch.object(c.t, "_be") as backend, patch.object(c, "traffic", return_value=42), \
            patch.object(c.bus, "unread_count", return_value=0) as unread, \
            patch.object(c.time, "sleep"), patch.object(c.subprocess, "Popen") as launch:
        be = backend.return_value
        be.get_state.return_value = "idle"
        be._find_box.return_value = ("", "")
        be.capture_output.return_value = "🧠86%"
        assert c.schedule("s", "待命") == 0
        job = c.read(c.location("s"))
        try:
            c.schedule("s", "重複")
            raise AssertionError
        except ValueError:
            pass
        launch.assert_called_once()
        unread.return_value = 1
        assert c.attempt("s", job) == "deferred"
        unread.return_value = 0
        manifest.return_value["epoch"] = 4
        assert c.attempt("s", job) == "expired"
        manifest.return_value["epoch"] = 3
        be.get_state.return_value = "busy"
        assert c.attempt("s", job) == "timeout"
        be.get_state.return_value = "idle"
        be._find_box.return_value = ("typed", "")
        assert c.attempt("s", job) == "deferred"
        be._find_box.return_value = ("", "")
        for screen in ("", "🧠0%"):
            be.capture_output.return_value = screen
            assert c.attempt("s", job) == "deferred"
        be.inject.assert_not_called()
        be.capture_output.side_effect = ["🧠22%"] * 3 + ["🧠21%"] * 60
        assert c.attempt("s", job) == "unconfirmed"
        be.inject.assert_called_once()
        be.inject.reset_mock()
        be.capture_output.side_effect = ["🧠12%"] * 3 + ["🧠0%"]
        c.worker("s", job["id"])
        c.worker("s", job["id"])
        be.inject.assert_called_once()
        assert be.inject.call_args.args[1] == "/compact"
        assert c.read(c.location("s"))["after"] == 0
        assert "12→0%" in c.receipt("s")
        assert not c.receipt("s")
        os.environ["CLAUDE_ZAT_AGENT"] = "tester"
        try:
            c.identity("s")
            raise AssertionError
        except ValueError:
            pass
    print("PASS MAIN identity, epoch, idle, pending input, unread, HUD, dedup, receipt")


if __name__ == "__main__":
    run()
