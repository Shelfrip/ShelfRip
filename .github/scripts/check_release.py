"""Reject inconsistent release versions before packaging or uploading artifacts."""
import json
import re
import sys
from pathlib import Path


def check(root, tag=''):
    version = (root / 'version.txt').read_text(encoding='utf-8').strip()
    if not re.fullmatch(r'\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?', version):
        raise ValueError('version.txt must contain a semantic version')
    match = re.search(r'^APP_VERSION = "([^"]+)"', (root / 'paths.py').read_text(encoding='utf-8'), re.M)
    manifest = json.loads((root / '.release-please-manifest.json').read_text(encoding='utf-8'))
    if not match or match[1] != version or manifest.get('.') != version:
        raise ValueError('APP_VERSION, version.txt and the release manifest must match')
    if tag and tag != 'v' + version:
        raise ValueError('Release tag must be v' + version)
    return version


if __name__ == '__main__':
    try:
        print(check(Path(__file__).resolve().parents[2], sys.argv[1] if len(sys.argv)>1 else ''))
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
