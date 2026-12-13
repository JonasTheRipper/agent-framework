"""Apply narrowly scoped instrumentation to the Development-mode launcher.

Does not replace existing prompts or agent settings. Fails before writing if
an expected code anchor is missing. Run from the framework root.
"""
import argparse
import ast
import os
import tempfile
from pathlib import Path


REPLACEMENTS = (
    ('from orchestration.checkpoint_manager import CheckpointManager',
     'from observability.checkpoints import ObservedCheckpointManager\n'
     'from observability.instrumentation import ObservedBackend, ObservedToolRegistry', 1),
    ('checkpoints = CheckpointManager(args.runs_dir)',
     'checkpoints = ObservedCheckpointManager(args.runs_dir)', 1),
    ('state = checkpoints.load(args.resume)',
     'state = checkpoints.load(args.resume)\n            checkpoints.observe_resume(state)', 1),
    ('backend = QwenBackend(load_config("backends")["backends"]["qwen"])',
     'backend = ObservedBackend(QwenBackend(load_config("backends")["backends"]["qwen"]), checkpoints.logger)', 1),
    ('tool_registry=make_registry(sandboxes, dev_workspace)',
     'tool_registry=ObservedToolRegistry(make_registry(sandboxes, dev_workspace), checkpoints.logger)', 1),
    ('tool_registry=make_registry(sandboxes, test_workspace, review=True)',
     'tool_registry=ObservedToolRegistry(make_registry(sandboxes, test_workspace, review=True), checkpoints.logger)', 1),
    ('tool_registry=registry, config=config',
     'tool_registry=ObservedToolRegistry(registry, checkpoints.logger), config=config', 2),
)


def instrument(source):
    ast.parse(source)
    if ('from observability.checkpoints import ObservedCheckpointManager' in source
            or 'ObservedBackend(' in source):
        if all(source.count(new) == count for _, new, count in REPLACEMENTS):
            return source
        raise ValueError('Partial or custom instrumentation detected. No changes written.')
    for old, new, count in REPLACEMENTS:
        if source.count(old) != count:
            raise ValueError(f'Unexpected launcher code: expected {count} occurrence(s) of {old!r}. No changes written.')
        source = source.replace(old, new)
    ast.parse(source)
    return source


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='Validate compatibility without writing')
    args = parser.parse_args()
    path = Path('run_supervisor.py')
    try:
        source = path.read_text(encoding='utf-8')
        updated = instrument(source)
        if updated == source:
            print('Observability already enabled.')
            return 0
        if args.check:
            print('Launcher compatible. No files changed.')
            return 0
        backup = path.with_suffix('.py.pre_observability')
        with backup.open('x', encoding='utf-8') as file:
            file.write(source)
        fd, tmp = tempfile.mkstemp(prefix='.observability-', dir=path.parent)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as file:
                file.write(updated)
                file.flush()
                os.fsync(file.fileno())
            os.chmod(tmp, path.stat().st_mode & 0o777)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        print(f'Observability enabled. Original saved to {backup}.')
        return 0
    except (OSError, ValueError, SyntaxError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    raise SystemExit(main())
