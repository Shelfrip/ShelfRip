"""Exercise release version validation and untrusted PR-title handling without publishing."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent


def module(name):
    spec = importlib.util.spec_from_file_location(name,ROOT/'.github/scripts'/f'{name}.py')
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


class ReleasePolicy(unittest.TestCase):
    def test_titles(self):
        valid = module('check_pr_title').valid
        for title in ('feat: add notifications','fix(linux): open files','feat(api)!: remove v1',
                      'chore(main): release 1.3.0','perf: reduce scan time','refactor(ui/review): split rendering'):
            with self.subTest(title=title): self.assertTrue(valid(title))
        for title in ('Add support','Feat: add support','fix:no space','fix: ','fix(): empty scope',
                      'fix: first\nfeat: second','fix: trailing ','fix(bad scope): no','fix: line\rreturn'):
            with self.subTest(title=title): self.assertFalse(valid(title))

    def test_title_is_data_not_shell_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = ROOT/'.github/scripts/check_pr_title.py'
            result = subprocess.run([sys.executable,str(script)],cwd=tmp,
                env={**os.environ,'PR_TITLE':'fix: $(touch sentinel) `touch sentinel`'},capture_output=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertFalse((Path(tmp)/'sentinel').exists())
            result = subprocess.run([sys.executable,str(script)],cwd=tmp,
                env={**os.environ,'PR_TITLE':'invalid'},capture_output=True)
            self.assertNotEqual(result.returncode,0)

    def test_version_mismatch_and_wrong_tag_block_publication(self):
        check = module('check_release').check
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'version.txt').write_text('1.3.0\n')
            (root/'paths.py').write_text('APP_VERSION = "1.3.0"  # x-release-please-version\n')
            manifest=root/'.release-please-manifest.json'
            manifest.write_text(json.dumps({'.':'1.3.0'}))
            self.assertEqual(check(root,'v1.3.0'),'1.3.0')
            for tag in ('v1.2.0','1.3.0','../main','--latest'):
                with self.subTest(tag=tag), self.assertRaises(ValueError): check(root,tag)
            manifest.write_text(json.dumps({'.':'1.2.0'}))
            with self.assertRaises(ValueError): check(root)
            manifest.write_text(json.dumps({'.':'1.3.0'}))
            (root/'paths.py').write_text('APP_VERSION = "1.2.0"\n')
            with self.assertRaises(ValueError): check(root)

    def test_repository_versions_and_updater_annotation(self):
        module('check_release').check(ROOT)
        config=json.loads((ROOT/'release-please-config.json').read_text())
        package=config['packages']['.']
        self.assertEqual(package['release-type'],'simple')
        self.assertIn({'type':'generic','path':'paths.py'},package['extra-files'])
        self.assertRegex((ROOT/'paths.py').read_text(),r'APP_VERSION = "[^"\n]+"  # x-release-please-version')


if __name__ == '__main__':
    unittest.main()
