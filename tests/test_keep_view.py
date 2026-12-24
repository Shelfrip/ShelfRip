"""Timed refreshes keep open sections and scroll positions (review.html keepView)."""
from pathlib import Path
import shutil
import subprocess
import unittest


class KeepView(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node required for UI regression tests')
    def test_refresh_keeps_open_sections_and_scroll(self):
        subprocess.run(['node', str(Path(__file__).with_name('keep_view_ui.cjs'))], check=True)


if __name__ == '__main__':
    unittest.main()
