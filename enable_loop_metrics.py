"""Narrow optional patch for the existing Observability update. No backend changes."""
import argparse
import ast
import os
import tempfile
from pathlib import Path


PATCHES = {
    'observability/instrumentation.py': (
        "        self.logger.emit('model_response', call=call, seconds=time.monotonic()-start,\n",
        "        finally:\n"
        "            recovery = getattr(self.backend, 'generation_recovery', None)\n"
        "            if recovery is not None and getattr(self.backend, 'stream', False):\n"
        "                stats = recovery.last_stats\n"
        "                if stats.loops_detected:\n"
        "                    self.logger.emit('generation_recovery', call=call, **stats.to_dict())\n"
        "        self.logger.emit('model_response', call=call, seconds=time.monotonic()-start,\n",
    ),
    'observability/metrics.py': (
        "        'truncated_responses': sum(r.get('finish_reason') == 'length' for r in responses),\n",
        "        'truncated_responses': sum(r.get('finish_reason') == 'length' for r in responses),\n"
        "        'generation_loops_detected': sum(e['data']['loops_detected'] for e in events if e['type'] == 'generation_recovery'),\n"
        "        'generation_retries': sum(e['data']['retries'] for e in events if e['type'] == 'generation_recovery'),\n"
        "        'generation_recovery_successes': sum(e['data']['recovered'] for e in events if e['type'] == 'generation_recovery'),\n"
        "        'generation_recovery_failures': sum(e['data']['failed'] for e in events if e['type'] == 'generation_recovery'),\n"
        "        'generation_discarded_wall_seconds': round(sum(e['data']['discarded_wall_seconds'] for e in events if e['type'] == 'generation_recovery'), 6),\n",
    ),
}


def patch(source, old, new):
    ast.parse(source)
    if source.count(new) == 1:
        return source
    if source.count(old) != 1:
        raise ValueError('Expected exactly one patch anchor; no changes made.')
    updated = source.replace(old, new)
    ast.parse(updated)
    return updated


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    changes = []
    try:
        for name, (old, new) in PATCHES.items():
            path = Path(name)
            original = path.read_text(encoding='utf-8')
            updated = patch(original, old, new)
            if updated != original:
                backup = path.with_suffix('.py.pre_loop_metrics')
                if backup.exists():
                    raise ValueError(f'Backup already exists: {backup}; inspect before continuing.')
                changes.append((path, backup, original, updated))
        if args.check:
            print('Compatible. No files changed.')
            return 0
        for path, backup, original, updated in changes:
            with backup.open('x', encoding='utf-8') as file:
                file.write(original)
                file.flush()
                os.fsync(file.fileno())
            fd, tmp = tempfile.mkstemp(prefix='.loop-metrics-', dir=path.parent)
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
            print(f'Updated {path}; backup: {backup}')
        if not changes:
            print('Loop metrics already enabled.')
        return 0
    except (OSError, ValueError, SyntaxError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    raise SystemExit(main())
