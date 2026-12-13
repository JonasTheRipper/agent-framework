"""Append-only JSONL and atomically replaced summaries. One supervisor lock per run root."""
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .metrics import aggregate


class RunLogger:
    def __init__(self):
        self.directory = None
        self.phase = 'unknown'
        self.session = uuid4().hex
        self.started = None
        self.disabled = False
        self.events = []

    def _warn(self, error):
        self.disabled = True
        print(f'Observability disabled: {type(error).__name__}: {error}', file=sys.stderr, flush=True)

    def bind(self, directory, phase='unknown'):
        if self.disabled:
            return
        directory = Path(directory)
        if self.directory is not None:
            if self.directory != directory:
                raise RuntimeError('Logger already bound to another run.')
            return
        self.directory = directory
        self.phase = phase
        try:
            path = directory / 'events.jsonl'
            if path.exists():
                # Recover only a partial final record left by an interrupted write.
                with path.open('r+b') as file:
                    raw = file.read()
                    if raw and not raw.endswith(b'\n'):
                        end = raw.rfind(b'\n') + 1
                        file.seek(end)
                        file.truncate()
                        file.flush()
                        os.fsync(file.fileno())
                        raw = raw[:end]
                        print('Observability: discarded incomplete final event.', file=sys.stderr)
                self.events = [json.loads(line) for line in raw.splitlines()]
            self.started = time.monotonic()
            self.emit('session_start')
        except (OSError, ValueError, TypeError) as error:
            self._warn(error)

    def emit(self, kind, **data):
        if self.directory is None or self.disabled:
            return
        event = {'schema_version': 1, 'timestamp': datetime.now(timezone.utc).isoformat(),
                 'session': self.session, 'phase': self.phase, 'type': kind, 'data': data}
        try:
            line = (json.dumps(event, ensure_ascii=False, allow_nan=False) + '\n').encode()
            fd = os.open(self.directory / 'events.jsonl', os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'ab') as file:
                file.write(line)
                file.flush()
                os.fsync(file.fileno())
            self.events.append(event)
        except (OSError, ValueError, TypeError) as error:
            self._warn(error)

    def checkpoint(self, state):
        self.phase = state['phase']
        self.emit('checkpoint', phase=self.phase, status=state.get('status'),
                  repairs=state.get('repairs', 0), test_repairs=state.get('test_repairs', 0),
                  reviews=len(state.get('rounds', [])),
                  rollbacks=sum(e.get('event') == 'rollback' for e in state.get('git_events', [])))
        self.refresh()

    def refresh(self):
        if self.directory is None or self.disabled:
            return
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(prefix='.metrics-', dir=self.directory)
            with os.fdopen(fd, 'w', encoding='utf-8') as file:
                json.dump(aggregate(self.events), file, indent=2, allow_nan=False)
                file.write('\n')
                file.flush()
                os.fsync(file.fileno())
            os.replace(tmp, self.directory / 'metrics.json')
        except (OSError, ValueError, TypeError, KeyError) as error:
            self._warn(error)
        finally:
            if tmp and os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    def close(self):
        if self.started is not None:
            self.emit('session_end', seconds=round(time.monotonic() - self.started, 6))
            self.started = None
            self.refresh()
