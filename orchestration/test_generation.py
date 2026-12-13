"""Append-only generation of independent Rust tests in a candidate snapshot."""

APPEND_SCRIPT = r'''
import os
import stat
import sys
from pathlib import Path

root = Path('/workspace')
project = root / sys.argv[1]
tests = project / 'tests'
for directory in (root, project):
    if not stat.S_ISDIR(directory.lstat().st_mode):
        raise ValueError('Invalid project directory')
tests.mkdir(exist_ok=True)
if not stat.S_ISDIR(tests.lstat().st_mode):
    raise ValueError('Invalid tests directory')
path = tests / 'independent_tests.rs'
content = ('\n\n' + sys.argv[2] + '\n').encode('utf-8')
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
with os.fdopen(fd, 'ab') as file:
    info = os.fstat(file.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError('Expected an unlinked regular test file')
    if info.st_size + len(content) > 32768:
        raise ValueError('Independent test file would exceed read limit')
    file.write(content)
print('Independent tests appended.')
'''


def register_generation_tools(registry, filesystem_tools, sandbox, project):
    import re
    from tools.tool import Tool
    if not re.fullmatch(r'[a-zA-Z][a-zA-Z0-9_-]{0,63}', project):
        raise ValueError('Invalid project name')
    for tool in filesystem_tools:
        if tool.name in {'list_files', 'read_file'}:
            registry.register(tool)

    def append_tests(content):
        if not isinstance(content, str) or not content.strip() or len(content) > 12000:
            raise ValueError('Invalid test content')
        return sandbox.execute(['python', '-I', '-c', APPEND_SCRIPT, project, content])

    registry.register(Tool('append_independent_tests',
        'Append Rust test functions or a uniquely named test module to independent_tests.rs. '
        'Existing tests are preserved. Do not use crate-level attributes.',
        {'type': 'object', 'properties': {'content': {'type': 'string', 'minLength': 1,
                                                    'maxLength': 12000}},
         'required': ['content'], 'additionalProperties': False}, append_tests))
