import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _isolated_env  # noqa: E402,F401  (isolates HOME/ANTIGRAVITY_HOME before importing scripts)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import server_stamp as ss  # noqa: E402


class StampTests(unittest.TestCase):
    def test_stale_warns_once(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            code = d / "code"
            code.mkdir()
            f = code / "a.py"
            f.write_text("x=1")
            stamp = d / "stamp.json"
            ss.write_stamp(path=stamp, scripts_dir=code)
            self.assertIsNone(ss.stale_warning(path=stamp, scripts_dir=code))
            t = f.stat().st_mtime + 60
            os.utime(f, (t, t))
            self.assertIn("restart the plugin", ss.stale_warning(path=stamp, scripts_dir=code))
            self.assertIsNone(ss.stale_warning(path=stamp, scripts_dir=code))

    def test_missing_stamp(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertIsNone(ss.stale_warning(path=Path(td) / "none.json"))


if __name__ == "__main__":
    unittest.main()
