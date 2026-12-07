"""Validate the subject that will become the squash commit; never execute its contents."""
import os
import re
import sys

TYPES = 'feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert'
TITLE = re.compile(rf'(?:{TYPES})(?:\([a-zA-Z0-9][a-zA-Z0-9._/-]*\))?!?: [^\s].*')


def valid(title):
    return bool(TITLE.fullmatch(title)) and not any(c in title for c in '\r\n') and title == title.rstrip()


if __name__ == '__main__':
    if not valid(os.environ.get('PR_TITLE', '')):
        print('Use a Conventional Commit title: type(optional-scope)!: description. See CONTRIBUTING.md.', file=sys.stderr)
        sys.exit(1)
