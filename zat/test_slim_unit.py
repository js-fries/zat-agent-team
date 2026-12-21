"""Offline protocol checks. No live session or pane access."""
import os
import unittest
from unittest.mock import patch
import backend
import teamops as t
import zat_pty_host as host


class Slim(unittest.TestCase):
    @patch.dict(os.environ)
    def test_defaults(self):
        import zat
        for key in ("ZAT_REPLY_HINT", "ZAT_REPORT", "ZAT_ACK"):
            os.environ.pop(key, None)
        self.assertIn("zat.py send --from coder --to MAIN", t._reply_hint("MAIN", "coder"))
        self.assertNotIn("zat-send", t._role_text("coder", "n", ".", "main", "."))
        role, _ = t._compose_recovery_role_at("coder", "n", ".", "main", ".", [], 10)
        self.assertNotIn("zat-send", role)
        self.assertIn("[DONE]", t._role_text("coder", "n", ".", "main", "."))
        task = ["tell", "coder", "work"]
        self.assertTrue(zat.build_parser().parse_args(task).ack)
        self.assertFalse(zat.build_parser().parse_args(task + ["--no-ack"]).ack)
        os.environ.update(ZAT_ACK="off", ZAT_REPORT="full", ZAT_REPLY_HINT="full")
        self.assertFalse(zat.build_parser().parse_args(task).ack)
        self.assertEqual(t._report_rule(), "")
        self.assertIn("--from coder", t._reply_hint("MAIN", "coder"))

    def test_receipts(self):
        import receipts
        import tempfile
        import bus
        import zat
        args = zat.build_parser().parse_args(["tell", "--ack", "coder", "test"])
        self.assertTrue(args.ack)
        with tempfile.TemporaryDirectory() as tmp, patch.object(bus, "_BASE", tmp):
            sent = []
            def deliver(session, name, body):
                sent.append(body)
                return int(name == "dead")
            receipts.dispatch("s", "coder", "work", deliver)
            key = receipts.status("s")[0]["task_id"]
            self.assertIn("ack " + key, sent[0])
            for agent in ("other", None):
                with self.assertRaises(ValueError):
                    receipts.accept("s", key, agent)
            row = receipts.accept("s", key, "coder")
            self.assertEqual(row["state"], "accepted")
            self.assertEqual(row, receipts.accept("s", key, "coder"))
            self.assertEqual(receipts.status("other"), [])
            self.assertEqual(bus.unread_count("s", "MAIN"), 0)
            receipts.dispatch("s", "dead", "work", deliver)
            failed = next(r for r in receipts.status("s") if r["agent"] == "dead")
            self.assertEqual(failed["state"], "failed")
            with self.assertRaises(ValueError):
                receipts.accept("s", failed["task_id"], "dead")

    @patch.dict(os.environ, ZAT_REPORT="l1")
    def test_report(self):
        role, _ = t._compose_recovery_role_at("coder", "n", ".", "main", ".", [], 10)
        self.assertIn("[DONE] sev=", role.split("回報鐵則")[-1])
        os.environ["ZAT_REPORT"] = "invalid"
        self.assertEqual(t._report_rule(), "")

    @patch.dict(os.environ, ZAT_REPLY_HINT="short")
    def test_short(self):
        def message(body):
            m = {"from": "MAIN", "to": "coder", "body": body}
            self.assertEqual(t._fmt_msg(m), host._fmt_msg(m))
            return t._fmt_msg(m)
        a, b = message("任務甲"), message("任務乙")
        self.assertIn("zat.py send --from coder --to MAIN", a)
        be = backend.ZellijBackend.__new__(backend.ZellijBackend)
        screen = "─" * 40 + "❯ " + a + "\n" + "─" * 40
        self.assertIsNotNone(be._find_box(screen)[0])
        self.assertTrue(be._screen_pending(screen, a))
        self.assertFalse(be._screen_pending(screen, b))
        self.assertIn("--from MAIN", t._reply_hint("coder", "MAIN"))
        role, _ = t._compose_recovery_role_at("coder", "n", ".", "main", ".", [], 10)
        self.assertNotIn("--from coder", role)
        self.assertIn("zat-send MAIN", role.split("回報鐵則")[-1])
        self.assertIn("export PATH=", t._reply_env())

    @patch.dict(os.environ, ZAT_REPLY_HINT="invalid")
    def test_full(self):
        self.assertIn("--from coder", t._reply_hint("MAIN", "coder"))
        self.assertNotIn("PATH=", t._reply_env())
        self.assertNotIn("zat-send", t._role_text("coder", "n", ".", "main", "."))


if __name__ == "__main__":
    unittest.main()
