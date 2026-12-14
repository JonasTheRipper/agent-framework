"""Add transient context compaction to the installed progress/budget adapter."""
import argparse
import ast
import os
from pathlib import Path
import stat
import tempfile

MARKER = '# context-manager:v1'


def instrument(source):
    ast.parse(source)
    changes = [
        ('from .progress_detector import ProgressConfig, ProgressDetector\n# progress-detector:v1\n',
         'from .progress_detector import ProgressConfig, ProgressDetector\n# progress-detector:v1\n'
         'from .context_manager import ContextManager\n' + MARKER + '\n'),
        ('        self.counts = {}\n',
         '        self.counts = {}\n'
         '        self.context_manager = ContextManager()\n'),
        ('        if any(m.get("role") in ("user", "tool") and isinstance(m.get("content"), str) for m in messages):\n',
         '        model_messages, context_stats = self.context.context_manager.prepare(messages)\n'
         '        if context_stats["enabled"]:\n'
         '            if self.context.logger is not None:\n'
         '                self.context.logger.emit("agent_context_status", **context_stats)\n'
         '            if context_stats["compacted_messages"] or context_stats["soft_limit_exceeded"]:\n'
         '                status["context"] = context_stats\n'
         '        if any(m.get("role") in ("user", "tool") and isinstance(m.get("content"), str) for m in messages):\n'),
        ('response = self.backend.generate(messages=budget_messages(messages, status), tools=tools)',
         'response = self.backend.generate(messages=budget_messages(model_messages, status), tools=tools)'),
    ]
    if MARKER in source:
        if any(source.count(new) != 1 for _, new in changes):
            raise ValueError('Partial or customized context installation; inspect manually.')
        return source
    for old, new in changes:
        if source.count(old) != 1:
            raise ValueError(f'Unsupported progress/budget adapter; expected exactly one occurrence of {old!r}.')
        source = source.replace(old, new, 1)
    ast.parse(source)
    return source


def install(root, check=False):
    root = Path(root)
    path = root / 'orchestration/supervisor_budget.py'
    original = path.read_text(encoding='utf-8')
    updated = instrument(original)
    for needed in ('orchestration/context_manager.py', 'config/context.yaml'):
        if not (root / needed).is_file():
            raise ValueError(f'Missing update file: {needed}')
    if updated == original:
        return 'Already installed.'
    backup = path.with_name(path.name + '.pre_context_manager')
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
                                         prefix='.context-', delete=False) as f:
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
    return 'Context manager installed. Backup: ' + str(backup)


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
