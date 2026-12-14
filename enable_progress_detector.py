"""Add progress tracking to the installed supervisor budget adapter, safely."""
import argparse
import ast
import os
from pathlib import Path
import stat
import tempfile

MARKER = '# progress-detector:v1'


def instrument(source):
    ast.parse(source)
    changes = [
        ('import yaml\n', 'import yaml\n\nfrom .progress_detector import ProgressConfig, ProgressDetector\n' + MARKER + '\n'),
        ('        self.logger = logger\n        self.phase = None\n',
         '        self.logger = logger\n        self.progress = ProgressDetector(ProgressConfig.load(), logger)\n        self.phase = None\n'),
        ('    def begin(self, phase, supervisor):\n        self.phase = phase\n',
         '    def begin(self, phase, supervisor):\n        self.progress.reset(phase)\n        self.phase = phase\n'),
        ('        if self.context.logger is not None:\n            self.context.logger.emit("agent_budget_status", **status)\n',
         '        if any(m.get("role") in ("user", "tool") and isinstance(m.get("content"), str) for m in messages):\n'
         '            notices = self.context.progress.before_model()\n'
         '            if notices:\n'
         '                status["progress_warnings"] = notices\n'
         '        if self.context.logger is not None:\n            self.context.logger.emit("agent_budget_status", **status)\n'),
        ('        return self.registry.execute_tool_call(tool_call)\n',
         '        result = self.registry.execute_tool_call(tool_call)\n'
         '        if self.context.phase is not None:\n'
         '            self.context.progress.observe(tool_call, result)\n'
         '        return result\n'),
    ]
    if MARKER in source:
        if any(source.count(new) != 1 for _, new in changes):
            raise ValueError('Partial or customized progress installation; inspect manually.')
        return source
    for old, new in changes:
        if source.count(old) != 1:
            raise ValueError(f'Unsupported budget adapter; expected exactly one occurrence of {old!r}.')
        source = source.replace(old, new, 1)
    ast.parse(source)
    return source


def install(root, check=False):
    root = Path(root)
    path = root / 'orchestration/supervisor_budget.py'
    original = path.read_text(encoding='utf-8')
    updated = instrument(original)
    for needed in ('orchestration/progress_detector.py', 'config/progress.yaml'):
        if not (root / needed).is_file():
            raise ValueError(f'Missing update file: {needed}')
    if updated == original:
        return 'Already installed.'
    backup = path.with_name(path.name + '.pre_progress_detector')
    if backup.exists():
        raise ValueError(f'Backup already exists: {backup}; refusing to overwrite it.')
    if check:
        return 'Compatible. No files changed.'
    with backup.open('x', encoding='utf-8') as f:
        f.write(original)
        f.flush()
        os.fsync(f.fileno())
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         prefix='.progress-', delete=False) as f:
            temp = Path(f.name)
            f.write(updated)
            f.flush()
            os.fsync(f.fileno())
        temp.chmod(stat.S_IMODE(path.stat().st_mode))
        if path.read_text(encoding='utf-8') != original:
            raise ValueError('Budget adapter changed during installation; aborting.')
        os.replace(temp, path)
        temp = None
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return 'Progress detector installed. Backup: ' + str(backup)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    try:
        print(install(Path(__file__).resolve().parent, args.check))
    except (ValueError, SyntaxError, OSError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
