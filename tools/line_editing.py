"""Bounded, version-checked line edits executed only inside PythonSandbox."""
import json
from collections import OrderedDict

from .tool import Tool


LINE_SCRIPT = r'''
import hashlib
import json
import os
import stat
import sys
import uuid
from pathlib import PurePosixPath

ROOT = '/workspace'
MAX_BYTES = 32768
MAX_READ_BYTES = 6000
MAX_RANGE = 100


def open_parent(value):
    p = PurePosixPath(value)
    if p.is_absolute() or not p.parts or '..' in p.parts or '\x00' in value:
        raise ValueError('Expected a relative workspace file path.')
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(ROOT, flags)
    try:
        for part in p.parts[:-1]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd, p.parts[-1]
    except BaseException:
        os.close(fd)
        raise


def load_file(parent, name):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, 'rb') as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('Expected a regular file with exactly one hard link.')
        data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError('File exceeds 32768-byte limit.')
    data.decode('utf-8')
    if b'\x00' in data or b'\r' in data.replace(b'\r\n', b''):
        raise ValueError('Expected UTF-8 text with LF or CRLF line endings.')
    return data, info


def digest(data):
    return hashlib.sha256(data).hexdigest()


def split(data):
    if not data:
        return []
    parts = data.split(b'\n')
    return [p+b'\n' for p in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def ending(line):
    return b'\r\n' if line.endswith(b'\r\n') else b'\n' if line.endswith(b'\n') else b''


def new_lines(content, eol, last_eol):
    # Exactly one optional trailing newline is a terminator, not an extra line.
    if not isinstance(content, str) or len(content) > 8000:
        raise ValueError('New content exceeds 8000 characters or is not text.')
    if '\x00' in content or '\r' in content:
        raise ValueError('Use LF newlines and no NUL characters in new_content.')
    if not content:
        return []
    if content.endswith('\n'):
        content = content[:-1]
    parts = content.encode('utf-8').split(b'\n')
    # A final empty logical line needs a terminator to exist on disk.
    if not parts[-1] and not last_eol:
        last_eol = eol
    return [p+eol for p in parts[:-1]] + [parts[-1]+last_eol]


def atomic_write(parent, name, original, info, updated):
    if len(updated) > MAX_BYTES:
        raise ValueError('Edited file would exceed 32768-byte limit.')
    if updated == original:
        return False
    temp = '.line-edit-' + uuid.uuid4().hex
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                 0o600, dir_fd=parent)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(updated)
            f.flush()
            os.fchmod(f.fileno(), stat.S_IMODE(info.st_mode) & 0o777)
            os.fsync(f.fileno())
        latest, now = load_file(parent, name)
        if latest != original or (now.st_dev, now.st_ino, now.st_mode) != (info.st_dev, info.st_ino, info.st_mode):
            raise ValueError('File changed during edit; read_lines again.')
        os.replace(temp, name, src_dir_fd=parent, dst_dir_fd=parent)
        os.fsync(parent)
        return True
    finally:
        try:
            os.unlink(temp, dir_fd=parent)
        except FileNotFoundError:
            pass


def number(value, name):
    if type(value) is not int or value < 1:
        raise ValueError(name + ' must be a positive integer.')
    return value


def main():
    op = sys.argv[1]
    args = json.loads(sys.argv[2])
    parent, name = open_parent(args['path'])
    try:
        data, info = load_file(parent, name)
        lines = split(data)
        total = len(lines)
        if op == 'read_lines':
            start = number(args['start_line'], 'start_line')
            end = number(args['end_line'], 'end_line')
            if end < start or end-start+1 > MAX_RANGE:
                raise ValueError('Read at most 100 lines per call, inclusive.')
            if start > max(1, total):
                raise ValueError(f'Start line outside file ({total} lines).')
            end = min(end, total)
            selected = lines[start-1:end]
            if sum(map(len, selected)) > MAX_READ_BYTES:
                raise ValueError('Selected text exceeds 6000 bytes; read a smaller range.')
            # Number prefixes are presentation only, not part of file content.
            listing = '\n'.join(f'{i}: {line[:len(line)-len(ending(line))].decode("utf-8")}'
                                for i, line in enumerate(selected, start))
            result = {'sha256': digest(data), 'total_lines': total,
                      'start_line': start, 'end_line': end, 'text': listing}
            if end < total:
                result['next_start_line'] = end+1
            print(json.dumps(result, ensure_ascii=False))
            return
        if digest(data) != args['sha256']:
            raise ValueError('File changed since read_lines; read the target range again.')
        if op == 'replace_lines':
            start = number(args['start_line'], 'start_line')
            end = number(args['end_line'], 'end_line')
            if not start <= end <= total or end-start+1 > MAX_RANGE:
                raise ValueError(f'Invalid replacement range; file has {total} lines, max 100 per edit.')
            eol = next((ending(l) for l in lines[start-1:end] if ending(l)),
                       next((ending(l) for l in lines if ending(l)), b'\n'))
            replacement = new_lines(args['new_content'], eol, ending(lines[end-1]))
            prefix, suffix = lines[:start-1], lines[end:]
            removed = end-start+1
        elif op == 'insert_lines':
            start = number(args['before_line'], 'before_line')
            if start > total+1 or not args['new_content']:
                raise ValueError(f'Insert before a line from 1 to {total+1}; content must be nonempty.')
            prefix, suffix = lines[:start-1], lines[start-1:]
            eol = next((ending(l) for l in suffix+prefix[::-1] if ending(l)), b'\n')
            # Preserve the EOF newline convention of nonempty files.
            last_eol = eol if suffix or not lines or ending(lines[-1]) else b''
            replacement = new_lines(args['new_content'], eol, last_eol)
            if prefix and not ending(prefix[-1]):
                prefix[-1] += eol
            removed = 0
        else:
            raise ValueError('Unknown line operation.')
        if len(replacement) > MAX_RANGE:
            raise ValueError('Insert or replace at most 100 new lines per call.')
        updated = b''.join(prefix+replacement+suffix)
        changed = atomic_write(parent, name, data, info, updated)
        print(json.dumps({'changed': changed, 'start_line': start,
                          'removed_lines': removed, 'inserted_lines': len(replacement),
                          'total_lines': len(split(updated))}))
    finally:
        os.close(parent)


try:
    main()
except (OSError, ValueError, UnicodeError) as error:
    print(f'Line editing error: {error}', file=sys.stderr)
    sys.exit(1)
'''


class LineEditor:
    """Revision numbers are short session-local handles, not content hashes."""
    def __init__(self, sandbox):
        self.sandbox = sandbox
        self.revisions = OrderedDict()
        self.counter = 0

    def _execute(self, operation, **args):
        result = self.sandbox.execute([
            'python', '-I', '-c', LINE_SCRIPT, operation,
            json.dumps(args, ensure_ascii=False),
        ])
        if (result.returncode != 0 or result.timed_out or result.output_limit_exceeded):
            return {'accepted': False, 'error': (result.stderr or 'Sandbox execution failed or was truncated.')[:1000],
                    'returncode': result.returncode, 'timed_out': result.timed_out,
                    'output_limit_exceeded': result.output_limit_exceeded}
        try:
            return json.loads(result.stdout)
        except (ValueError, TypeError):
            return {'accepted': False, 'error': 'Invalid sandbox response. Read the file again before editing.'}

    def read_lines(self, path, start_line=1, end_line=None):
        if end_line is None:
            end_line = start_line+59
        result = self._execute('read_lines', path=path, start_line=start_line, end_line=end_line)
        if 'sha256' not in result:
            return result
        sha = result.pop('sha256')
        previous = self.revisions.get(path)
        if previous is not None and previous[1] == sha:
            revision = previous[0]
        else:
            self.counter += 1
            revision = self.counter
        self.revisions[path] = (revision, sha)
        self.revisions.move_to_end(path)
        while len(self.revisions) > 128:
            self.revisions.popitem(last=False)
        return {'accepted': True, 'path': path, 'revision': revision, **result}

    def _edit(self, operation, path, revision, **args):
        previous = self.revisions.get(path)
        if type(revision) is not int or previous is None or previous[0] != revision:
            return {'accepted': False, 'error': 'Unknown or outdated revision for this path. Call read_lines first.'}
        # Invalidate even on an ambiguous/failed execution. An edit might have
        # reached disk before a timeout or transport failure.
        del self.revisions[path]
        result = self._execute(operation, path=path, sha256=previous[1], **args)
        if 'changed' not in result:
            return result
        return {'accepted': True, 'path': path, **result,
                'notice': 'Read the next target range before another line edit.'}

    def replace_lines(self, path, start_line, end_line, new_content, revision):
        return self._edit('replace_lines', path, revision, start_line=start_line,
                          end_line=end_line, new_content=new_content)

    def insert_lines(self, path, before_line, new_content, revision):
        return self._edit('insert_lines', path, revision, before_line=before_line,
                          new_content=new_content)


def create_line_tools(sandbox):
    editor = LineEditor(sandbox)
    path = {'type': 'string', 'minLength': 1, 'maxLength': 512}
    line = {'type': 'integer', 'minimum': 1, 'maximum': 32769}
    revision = {'type': 'integer', 'minimum': 1}
    content = {'type': 'string', 'maxLength': 8000}

    def schema(properties, required):
        return {'type': 'object', 'properties': properties,
                'required': required, 'additionalProperties': False}

    return [
        Tool('read_lines', 'Read numbered UTF-8 lines (1-based, inclusive, default 60, max 100). '
             'Use compiler line numbers to inspect only the relevant range. Returns a short revision number; '
             'copy it into replace_lines or insert_lines. Number prefixes are not source text.',
             schema({'path': path, 'start_line': line, 'end_line': line}, ['path']), editor.read_lines),
        Tool('replace_lines', 'Prefer for existing code repairs. Replace inclusive 1-based lines without copying old text. '
             'Use the exact path and revision from read_lines. Empty new_content deletes the range; '
             'preserve indentation and use LF newlines, no line-number prefixes. Read again before another edit. '
             'Run cargo_check or the relevant test after changes. Max 100 old/new lines.',
             schema({'path': path, 'start_line': line, 'end_line': line, 'new_content': content,
                     'revision': revision}, ['path', 'start_line', 'end_line', 'new_content', 'revision']),
             editor.replace_lines),
        Tool('insert_lines', 'Insert before a 1-based line; total_lines+1 appends (also works on an empty existing file). '
             'Use revision from read_lines. Preserve indentation; no line-number prefixes. Max 100 new lines.',
             schema({'path': path, 'before_line': line, 'new_content': {**content, 'minLength': 1},
                     'revision': revision}, ['path', 'before_line', 'new_content', 'revision']), editor.insert_lines),
    ]
