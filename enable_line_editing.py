"""Extend the existing filesystem tool factory without replacing existing tools."""
import argparse
import ast
import os
import tempfile
from pathlib import Path

MARKER = '# line-editing:v1'


def instrument(source):
    tree = ast.parse(source)
    if MARKER in source:
        if 'from .line_editing import create_line_tools' not in source or '+ create_line_tools(sandbox)' not in source:
            raise ValueError('Incomplete existing line-editing integration.')
        return source
    if 'create_line_tools' in source or 'line_editing' in source:
        raise ValueError('Custom line-editing integration found; refusing to overwrite.')
    funcs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'create_filesystem_tools']
    if len(funcs) != 1:
        raise ValueError('Expected exactly one create_filesystem_tools factory.')
    func = funcs[0]
    if not func.args.args or func.args.args[0].arg != 'sandbox':
        raise ValueError('Unknown filesystem factory signature.')
    returns = [n for n in func.body if isinstance(n, ast.Return)]
    if len(returns) != 1 or not isinstance(returns[0].value, ast.List):
        raise ValueError('Expected the original list-returning filesystem factory.')
    ret = returns[0]
    names = {n.args[0].value for n in ret.value.elts if isinstance(n, ast.Call) and n.args and isinstance(n.args[0], ast.Constant)}
    if not {'read_file', 'edit_file', 'write_file', 'list_files'} <= names:
        raise ValueError('Original filesystem tool names were not found.')
    if names & {'read_lines', 'replace_lines', 'insert_lines'}:
        raise ValueError('Tool name collision.')
    raw = source.encode('utf-8')
    offsets = [0]
    for line in raw.splitlines(keepends=True):
        offsets.append(offsets[-1]+len(line))
    start = offsets[ret.lineno-1]
    end = offsets[ret.value.end_lineno-1]+ret.value.end_col_offset
    indent = raw[start:start+ret.col_offset]
    if indent.strip():
        raise ValueError('Unknown indentation of return statement.')
    newline = b'\r\n' if b'\r\n' in raw else b'\n'
    import_text = indent+MARKER.encode()+newline+indent+b'from .line_editing import create_line_tools'+newline
    updated = (raw[:start]+import_text+raw[start:end]+b' + create_line_tools(sandbox)'+raw[end:]).decode('utf-8')
    compile(updated, 'tools/filesystem_tools.py', 'exec')
    return updated


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='Check compatibility, change nothing')
    args = parser.parse_args()
    path = Path('tools/filesystem_tools.py')
    try:
        if not Path('tools/line_editing.py').is_file():
            raise ValueError('Extract the update into the framework root first.')
        source = path.read_bytes().decode('utf-8')
        updated = instrument(source)
        if updated == source:
            print('Line editing already enabled.')
            return 0
        if args.check:
            print('Filesystem factory compatible. No files changed.')
            return 0
        backup = path.with_suffix('.py.pre_line_editing')
        with backup.open('xb') as f:
            f.write(source.encode('utf-8'))
        fd, tmp = tempfile.mkstemp(prefix='.line-editing-', dir=path.parent)
        try:
            with os.fdopen(fd, 'wb') as f:
                f.write(updated.encode('utf-8'))
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, path.stat().st_mode & 0o777)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        print(f'Line editing enabled. Backup: {backup}')
        return 0
    except (OSError, ValueError, SyntaxError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
