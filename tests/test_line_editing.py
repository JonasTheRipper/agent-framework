"""Run the actual sandbox script in a temporary directory, without Podman."""
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from jsonschema import validate, ValidationError

from tools.line_editing import LineEditor, create_line_tools
from enable_line_editing import instrument


class LocalSandbox:
    def __init__(self, root):
        self.root = root

    def execute(self, argv):
        assert argv[:3] == ['python', '-I', '-c']
        # Only the test changes the root. Production always uses /workspace.
        script = argv[3].replace("ROOT = '/workspace'", f'ROOT = {str(self.root)!r}', 1)
        p = subprocess.run([sys.executable, '-I', '-c', script, *argv[4:]],
                           capture_output=True, text=True, timeout=5)
        return SimpleNamespace(stdout=p.stdout, stderr=p.stderr, returncode=p.returncode,
                               timed_out=False, output_limit_exceeded=False)


@pytest.fixture
def setup(tmp_path):
    root = tmp_path / 'workspace'
    root.mkdir()
    file = root / 'lib.rs'
    file.write_bytes(b'fn main() {\n    let x = 1;\n}\n')
    return root, file, LineEditor(LocalSandbox(root))


def test_read_and_replace(setup):
    root, f, e = setup
    r = e.read_lines('lib.rs', 2, 2)
    assert r['text'] == '2:     let x = 1;'
    assert r['total_lines'] == 3 and r['next_start_line'] == 3
    assert 'sha256' not in r and r['revision'] == 1
    f.chmod(0o640)
    result = e.replace_lines('lib.rs', 2, 2, '    let x = 2;', r['revision'])
    assert result['accepted'] and result['changed']
    assert f.read_bytes() == b'fn main() {\n    let x = 2;\n}\n'
    assert f.stat().st_mode & 0o777 == 0o640
    assert not list(root.glob('.line-edit-*'))


def test_stale_after_other_write(setup):
    _, f, e = setup
    rev = e.read_lines('lib.rs')['revision']
    f.write_text('external change\n')
    result = e.replace_lines('lib.rs', 1, 1, 'oops', rev)
    assert not result['accepted'] and 'changed since' in result['error']
    assert f.read_text() == 'external change\n'


def test_revision_invalidated_after_edit(setup):
    _, f, e = setup
    rev = e.read_lines('lib.rs')['revision']
    assert e.replace_lines('lib.rs', 2, 2, '    let y = 2;', rev)['accepted']
    assert not e.replace_lines('lib.rs', 2, 2, 'wrong', rev)['accepted']
    assert 'let y' in f.read_text()
    assert e.read_lines('lib.rs')['revision'] != rev


def test_revision_scoped_to_path_and_session(setup):
    root, f, e = setup
    (root/'other.rs').write_bytes(f.read_bytes())
    rev = e.read_lines('lib.rs')['revision']
    assert not e.replace_lines('other.rs', 1, 1, 'wrong', rev)['accepted']
    other = LineEditor(LocalSandbox(root))
    assert not other.replace_lines('lib.rs', 1, 1, 'wrong', rev)['accepted']


def test_same_revision_multiple_reads(setup):
    _, _, e = setup
    assert e.read_lines('lib.rs', 1, 1)['revision'] == e.read_lines('lib.rs', 2, 3)['revision']


def test_delete_multiline_and_insert(setup):
    _, f, e = setup
    rev = e.read_lines('lib.rs')['revision']
    assert e.replace_lines('lib.rs', 1, 2, '', rev)['accepted']
    assert f.read_bytes() == b'}\n'
    rev = e.read_lines('lib.rs')['revision']
    assert e.insert_lines('lib.rs', 1, 'fn main() {\n    let x = 2;\n', rev)['accepted']
    assert f.read_bytes() == b'fn main() {\n    let x = 2;\n}\n'


def test_append_without_final_newline(setup):
    _, f, e = setup
    f.write_bytes(b'a')
    rev = e.read_lines('lib.rs')['revision']
    assert e.insert_lines('lib.rs', 2, 'b\nc', rev)['accepted']
    assert f.read_bytes() == b'a\nb\nc'
    rev = e.read_lines('lib.rs')['revision']
    assert e.insert_lines('lib.rs', 4, '\n', rev)['accepted']
    assert f.read_bytes() == b'a\nb\nc\n\n'


def test_empty_file_and_blank_line(setup):
    _, f, e = setup
    f.write_bytes(b'')
    r = e.read_lines('lib.rs')
    assert r['total_lines'] == 0 and r['text'] == ''
    assert e.insert_lines('lib.rs', 1, '\n', r['revision'])['accepted']
    assert f.read_bytes() == b'\n'


def test_crlf_utf8_preserved(setup):
    _, f, e = setup
    f.write_bytes('ä\r\nβ\r\nω'.encode())
    rev = e.read_lines('lib.rs')['revision']
    assert e.replace_lines('lib.rs', 2, 2, 'ö\nü', rev)['accepted']
    assert f.read_bytes() == 'ä\r\nö\r\nü\r\nω'.encode()
    rev = e.read_lines('lib.rs')['revision']
    assert e.replace_lines('lib.rs', 4, 4, 'é', rev)['accepted']
    assert f.read_bytes().endswith('é'.encode())


def test_invalid_ranges_and_limits(setup):
    _, f, e = setup
    data = f.read_bytes()
    assert not e.read_lines('lib.rs', 0, 1)['accepted']
    assert not e.read_lines('lib.rs', 1, 101)['accepted']
    assert not e.read_lines('lib.rs', 4, 5)['accepted']
    rev = e.read_lines('lib.rs')['revision']
    assert not e.replace_lines('lib.rs', 2, 4, 'x', rev)['accepted']
    assert f.read_bytes() == data
    rev = e.read_lines('lib.rs')['revision']
    assert not e.insert_lines('lib.rs', 1, '\n'.join(['x']*101), rev)['accepted']
    assert f.read_bytes() == data
    f.write_bytes(b'a'*7000)
    assert not e.read_lines('lib.rs')['accepted']
    f.write_bytes(b'a'*32769)
    assert not e.read_lines('lib.rs')['accepted']


def test_size_limit_after_edit(setup):
    _, f, e = setup
    data = b'a\n'*16000
    f.write_bytes(data)
    rev = e.read_lines('lib.rs', 1, 1)['revision']
    assert not e.replace_lines('lib.rs', 1, 1, 'x'*8000, rev)['accepted']
    assert f.read_bytes() == data


def test_paths_symlinks_hardlinks_fifo(setup):
    root, f, e = setup
    outside = root.parent/'outside'
    outside.write_text('secret')
    (root/'symlink').symlink_to(outside)
    (root/'dirlink').symlink_to(root.parent, target_is_directory=True)
    os.link(outside, root/'hardlink')
    os.mkfifo(root/'fifo')
    for path in ('../outside', str(outside), 'symlink', 'dirlink/outside', 'hardlink', 'fifo', '.'):
        assert not e.read_lines(path)['accepted'], path
    assert outside.read_text() == 'secret'


def test_symlink_swap_after_read(setup):
    root, f, e = setup
    rev = e.read_lines('lib.rs')['revision']
    outside = root.parent/'outside'
    outside.write_bytes(f.read_bytes())
    f.unlink()
    f.symlink_to(outside)
    assert not e.replace_lines('lib.rs', 1, 1, 'bad', rev)['accepted']
    assert outside.read_bytes().startswith(b'fn main')


def test_noop_reports_no_change(setup):
    _, f, e = setup
    rev = e.read_lines('lib.rs')['revision']
    inode = f.stat().st_ino
    r = e.replace_lines('lib.rs', 2, 2, '    let x = 1;', rev)
    assert r['accepted'] and not r['changed'] and f.stat().st_ino == inode


def test_tool_schema_and_shared_editor(setup):
    root, f, _ = setup
    tools = {t.name:t for t in create_line_tools(LocalSandbox(root))}
    assert set(tools) == {'read_lines', 'replace_lines', 'insert_lines'}
    r = tools['read_lines'].handler(path='lib.rs')
    args = dict(path='lib.rs', start_line=2, end_line=2, new_content='    let x = 3;', revision=r['revision'])
    validate(args, tools['replace_lines'].parameters)
    with pytest.raises(ValidationError):
        validate({**args, 'revision': '1'}, tools['replace_lines'].parameters)
    assert tools['replace_lines'].handler(**args)['accepted']
    assert 'let x = 3' in f.read_text()


def test_installer_preserves_existing_factory():
    original = '''from .tool import Tool\n\ndef create_filesystem_tools(sandbox):\n    return [Tool("read_file", "r", {}, None), Tool("list_files", "l", {}, None),\n            Tool("edit_file", "e", {}, None), Tool("write_file", "w", {}, None)]\n'''
    updated = instrument(original)
    assert '+ create_line_tools(sandbox)' in updated
    assert instrument(updated) == updated
    compile(updated, '<test>', 'exec')
    assert updated.replace('    # line-editing:v1\n    from .line_editing import create_line_tools\n', '').replace(' + create_line_tools(sandbox)', '') == original
    with pytest.raises(ValueError):
        instrument('def create_filesystem_tools(sandbox):\n    return make_tools(sandbox)\n')
