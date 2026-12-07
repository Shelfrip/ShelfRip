"""The sharing prompt reflects the saved preference, not the contribution count."""
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parent.parent

class SharingBanner(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node is needed for UI tests')
    def test_enabled_disabled_and_first_contribution(self):
        subprocess.run(['node', '-e', r'''
const fs=require('fs'), vm=require('vm'), assert=require('assert/strict');
const html=fs.readFileSync('review.html','utf8');
const context=vm.createContext({});
vm.runInContext(html.slice(html.indexOf('function sharingMessage('),html.indexOf('function renderShelf(')),context);
assert.match(context.sharingMessage({shared:0},true),/Sharing is on/);
assert.doesNotMatch(context.sharingMessage({shared:0},true),/Turn.*on/);
assert.match(context.sharingMessage({shared:0},false),/Sharing is off/);
assert.match(context.sharingMessage({shared:4,pioneer:2},true),/2 of yours/);
assert.match(context.sharingMessage({shared:4},false),/Sharing is off/);
'''],cwd=ROOT,check=True)

if __name__=='__main__': unittest.main()
