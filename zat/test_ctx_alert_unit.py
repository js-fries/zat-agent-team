import tempfile
from pathlib import Path
from unittest.mock import patch
import teamops as t


def test_alert():
    with tempfile.TemporaryDirectory() as root, patch.object(t, "_ROLE_BASE", root), \
            patch.object(t, "_ctx_cfg", return_value=(30, 1800)), \
            patch.object(t.registry, "load", return_value={"teammates": {"coder": {}}}), \
            patch.object(t, "ctx_usage_snapshot") as read:
        def check(now, pct, force=False):
            read.return_value = {"MAIN": None, "coder": pct}
            return t.context_watch("s", "MAIN", force, now)
        assert not t.context_watch("s", "coder", True)
        read.assert_not_called()
        assert "🟠" in check(0, 40)
        assert not check(299, 65)
        assert "🔴" in check(300, 60)
        assert not check(419, 60)
        assert "待核對" in check(420, None)
        assert "未獲同意禁止壓縮" in check(540, 65)
        assert "🔴" not in check(660, 15)
        assert not check(960, 65)
        assert "🔴" in check(961, 65, True)
        assert "🟠" not in check(1081, 30)
        assert not check(1381, 30)
        assert Path(t._ctxwatch_path("s")).exists()
        with patch("main_compact.recovery", return_value="verified"):
            def main(now, value):
                read.return_value = {"MAIN": value, "coder": 0}
                return t.context_watch("recovered", "MAIN", now=now)
            assert not main(0, 0)
            assert not main(600, 21)
            assert not main(900, 21)
            assert not main(1200, 38)
            assert "main-compact" in main(1500, 39)
            assert "main-compact" in main(1800, 40)
            assert not main(1920, 40)
            assert "main-compact" in main(2040, 60)
        read.return_value = {"MAIN": 21}
        assert "main-compact" in t.context_watch("fresh", "MAIN", now=0)
        assert not t.context_watch("fresh", "MAIN", now=300)
        assert not t.context_watch("fresh", "MAIN", now=600)
        print("PASS fresh 21% once, recovered 21% silent, escalation 39/40/60")


if __name__ == "__main__":
    test_alert()
