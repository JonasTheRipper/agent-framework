"""Workspace file tools, executed inside the Python sandbox."""
import json

from sandboxes.abstract_sandbox import ExecutionResult
from sandboxes.python_sandbox import PythonSandbox
from .tool import Tool


FILESYSTEM_SCRIPT = r'''
import json
import stat
import sys
from pathlib import Path

ROOT = Path('/workspace').resolve(strict=True)
MAX_BYTES = 32768
MAX_ENTRIES = 200


def resolve_path(value):
    p = Path(value)
    if p.is_absolute() or '..' in p.parts or '\x00' in value:
        raise ValueError('Only relative workspace paths are allowed.')
    target = ROOT / p
    # Reject symlinks, including dangling links, along the requested path.
    current = ROOT
    for part in p.parts:
        current = current / part
        if current.is_symlink():
            raise ValueError('Symbolic links are not allowed.')
    target = target.resolve()
    if not target.is_relative_to(ROOT):
        raise ValueError('Path leaves workspace.')
    return target


def read_bytes(path):
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError('Expected a regular file.')
    with path.open('rb') as file:
        data = file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError('File exceeds size limit.')
    return data


def write_bytes(path, data):
    if len(data) > MAX_BYTES:
        raise ValueError('File exceeds size limit.')
    if path.exists() and not stat.S_ISREG(path.stat().st_mode):
        raise ValueError('Expected a regular file.')
    path.write_bytes(data)


def main():
    operation = sys.argv[1]
    args = json.loads(sys.argv[2])
    path = resolve_path(args.get('path', '.'))
    if operation == 'list_files':
        if not path.is_dir():
            raise ValueError('Expected a directory.')
        entries = []
        for entry in path.iterdir():
            if len(entries) >= MAX_ENTRIES:
                raise ValueError('Directory exceeds listing limit; use a narrower path.')
            suffix = '@' if entry.is_symlink() else '/' if entry.is_dir() else ''
            entries.append(entry.name + suffix)
        print('\n'.join(sorted(entries)))
    elif operation == 'read_file':
        sys.stdout.write(read_bytes(path).decode('utf-8'))
    elif operation == 'write_file':
        write_bytes(path, args['content'].encode('utf-8'))
        print('File written successfully.')
    elif operation == 'create_directory':
        path.mkdir(parents=True, exist_ok=True)
        print('Directory created successfully.')
    elif operation == 'edit_file':
        content = read_bytes(path).decode('utf-8')
        old = args['old_content']
        if not old or content.count(old) != 1:
            raise ValueError('old_content must match exactly once.')
        updated = content.replace(old, args['new_content'], 1)
        write_bytes(path, updated.encode('utf-8'))
        print('File edited successfully.')
    else:
        raise ValueError('Unknown filesystem operation.')


try:
    main()
except (OSError, ValueError, UnicodeError) as error:
    print(f'Filesystem error: {error}', file=sys.stderr)
    sys.exit(1)
'''


class FilesystemTools:
    def __init__(self, sandbox: PythonSandbox):
        self.sandbox = sandbox

    def _execute(self, operation: str, **arguments) -> ExecutionResult:
        return self.sandbox.execute([
            'python', '-I', '-c', FILESYSTEM_SCRIPT,
            operation, json.dumps(arguments, ensure_ascii=False),
        ])

    def list_files(self, path: str = '.') -> ExecutionResult:
        return self._execute('list_files', path=path)

    def read_file(self, path: str) -> ExecutionResult:
        return self._execute('read_file', path=path)

    def write_file(self, path: str, content: str) -> ExecutionResult:
        return self._execute('write_file', path=path, content=content)

    def create_directory(self, path: str) -> ExecutionResult:
        return self._execute('create_directory', path=path)

    def edit_file(self, path: str, old_content: str, new_content: str) -> ExecutionResult:
        return self._execute('edit_file', path=path, old_content=old_content, new_content=new_content)


def create_filesystem_tools(sandbox: PythonSandbox) -> list[Tool]:
    filesystem = FilesystemTools(sandbox)
    path = {'type': 'string', 'minLength': 1, 'maxLength': 512}

    def schema(properties, required):
        return {'type': 'object', 'properties': properties,
                'required': required, 'additionalProperties': False}

    # line-editing:v1
    from .line_editing import create_line_tools
    return [
        Tool('list_files', 'List a workspace directory (default: current directory).',
             schema({'path': {**path, 'default': '.'}}, []), filesystem.list_files),
        Tool('read_file', 'Read a UTF-8 file using a relative workspace path.',
             schema({'path': path.copy()}, ['path']), filesystem.read_file),
        Tool('write_file', 'Create or replace a UTF-8 file; parent directory must exist.',
             schema({'path': path.copy(), 'content': {'type': 'string', 'maxLength': 16000}},
                    ['path', 'content']), filesystem.write_file),
        Tool('create_directory', 'Create a directory and missing parents in the workspace.',
             schema({'path': path.copy()}, ['path']), filesystem.create_directory),
        Tool('edit_file', 'Replace exactly one occurrence of old_content in an existing file.',
             schema({'path': path.copy(), 'old_content': {'type': 'string', 'minLength': 1, 'maxLength': 8000},
                     'new_content': {'type': 'string', 'maxLength': 8000}},
                    ['path', 'old_content', 'new_content']), filesystem.edit_file),
    ] + create_line_tools(sandbox)
