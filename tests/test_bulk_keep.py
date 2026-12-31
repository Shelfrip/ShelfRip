"""Review's Keep all, Skip all and Undo (issue #111)."""
from pathlib import Path
import shutil
import subprocess
import unittest


class BulkKeep(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node required for UI regression tests')
    def test_keep_all_skip_all_and_undo(self):
        subprocess.run(['node', str(Path(__file__).with_name('bulk_keep_ui.cjs'))], check=True)


if __name__ == '__main__':
    unittest.main()
