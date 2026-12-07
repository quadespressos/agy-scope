import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import pane_state as ps  # noqa: E402


class PaneStateTests(unittest.TestCase):
    def test_remind_until_opened_and_capped(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "state.json"
            for _ in range(ps.REMIND_MAX):
                self.assertTrue(ps.should_remind("c1", path=p))
            self.assertFalse(ps.should_remind("c1", path=p))
            self.assertTrue(ps.should_remind("c2", path=p))
            ps.mark_opened("c2", path=p)
            self.assertFalse(ps.should_remind("c2", path=p))

    def test_reminder_short_and_top_priority(self):
        import hook_runner as hr

        t = ps.reminder_text("abc")
        self.assertLess(len(t), 260)
        out = hr._prioritize_alerts(["Straggler: x", "Tool thrashing: y", t])
        self.assertEqual(out[0], t)

    def test_no_id(self):
        self.assertFalse(ps.should_remind(None))
        self.assertIn("conversation_id", ps.reminder_text("abc"))


if __name__ == "__main__":
    unittest.main()
