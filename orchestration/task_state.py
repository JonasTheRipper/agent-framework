"""Atomic, locked local task state. Linux host only; trusted host-owned state directory."""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import tempfile
from uuid import uuid4
import re

from orchestration.task_plan import PlanLimits
from agents.planning_agent import PlanningLimits
from run_planning import validate_envelope
from orchestration.task_scheduler import TaskScheduler, TaskStateError, require

MAX_BYTES = 16_000_000


def now():
    return datetime.now(timezone.utc).isoformat()


def canonical(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')


def digest(data):
    return hashlib.sha256(canonical(data)).hexdigest()


def read_json(path):
    def unique(pairs):
        d = {}
        for k, v in pairs:
            require(k not in d, 'Duplicate JSON key')
            d[k] = v
        return d
    with Path(path).open('rb') as f:
        raw = f.read(MAX_BYTES+1)
    require(len(raw) <= MAX_BYTES, 'State file too large')
    return json.loads(raw, object_pairs_hook=unique, parse_constant=lambda x: (_ for _ in ()).throw(TaskStateError('Nonfinite JSON')))


class TaskStateStore:
    def __init__(self, path):
        self.path = Path(path).absolute()
        self.lock_path = self.path.with_name(self.path.name + '.lock')

    @contextmanager
    def _lock(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def _write(self, state, *, create=False):
        raw = json.dumps(state, ensure_ascii=False, indent=2, allow_nan=False).encode('utf-8') + b'\n'
        require(len(raw) <= MAX_BYTES, 'State file too large')
        fd, tmp = tempfile.mkstemp(prefix='.task-state-', dir=self.path.parent)
        try:
            with os.fdopen(fd, 'wb') as f:
                f.write(raw); f.flush(); os.fsync(f.fileno())
            if create:
                os.link(tmp, self.path)
            else:
                os.replace(tmp, self.path)
            dfd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def initialize(self, envelope, limits, max_attempts=2):
        plan = validate_envelope(envelope, limits)
        pid = envelope.get('plan_id')
        require(isinstance(pid, str) and re.fullmatch('[a-f0-9]{32}', pid), 'Invalid plan ID')
        TaskScheduler(plan, max_attempts)
        state = {'schema_version': 1, 'state_id': uuid4().hex, 'created_at': now(),
                 'plan': envelope, 'plan_sha256': digest(envelope),
                 'host_limits': {'plan': vars(limits[0]), 'planning': vars(limits[1])},
                 'max_attempts': max_attempts, 'events': []}
        with self._lock():
            self._write(state, create=True)
        return state

    def _load(self):
        require(not self.path.is_symlink(), 'State must not be a symlink')
        s = read_json(self.path)
        require(isinstance(s, dict) and set(s) == {'schema_version','state_id','created_at','plan','plan_sha256','host_limits','max_attempts','events'}, 'Invalid state schema')
        require(type(s['schema_version']) is int and s['schema_version'] == 1, 'Unsupported state version')
        require(digest(s['plan']) == s['plan_sha256'], 'Plan checksum mismatch')
        limits = (PlanLimits(**s['host_limits']['plan']), PlanningLimits(**s['host_limits']['planning']))
        plan = validate_envelope(s['plan'], limits)
        require(isinstance(s['events'], list) and len(s['events']) <= len(plan.tasks)*25, 'Invalid event count')
        scheduler = TaskScheduler(plan, s['max_attempts'], s['events'])
        return s, scheduler

    def inspect(self):
        with self._lock():
            return self._load()

    def transition(self, action, *, task_id=None, attempt_id=None, result=None, reason=None):
        """Trusted executor API. No model output should directly call complete/retry."""
        with self._lock():
            s, scheduler = self._load()
            if action == 'start':
                require(task_id is None and attempt_id is None, 'Start selects next task automatically')
                task_id = scheduler.next_ready()
                require(task_id is not None, 'No executable task; inspect state')
                attempt_id = uuid4().hex
            event = {'action': action, 'task_id': task_id, 'attempt_id': attempt_id, 'at': now()}
            if action == 'complete': event['result'] = result
            if action == 'fail': event['reason'] = reason
            scheduler.apply(event)
            s['events'].append(event)
            self._write(s)
            return event

    def retry_with_extension(self, task_id, attempt_id, new_max):
        """Explicit host-only recovery. Preserve all events; back up original state.

        Extends the state-wide attempt cap by exactly one, up to five.
        The exhausted failed task is atomically released for a new attempt.
        """
        with self._lock():
            s, scheduler = self._load()
            require(type(new_max) is int and new_max == scheduler.max_attempts + 1 and new_max <= 5,
                    'Extend attempt limit by exactly one (maximum five)')
            v = next((v for v in scheduler.snapshot() if v.id == task_id), None)
            require(v is not None and v.status == 'failed' and v.attempt_id == attempt_id
                    and v.attempts == scheduler.max_attempts and not scheduler.active(),
                    'Only an exhausted inactive failed task can extend attempts')
            event = {'action':'retry','task_id':task_id,'attempt_id':attempt_id,'at':now()}
            updated = TaskScheduler(scheduler.plan, new_max, s['events'])
            updated.apply(event)
            backup = self.path.with_name(self.path.name + '.before-attempt-extension-' + uuid4().hex + '.json')
            TaskStateStore(backup)._write(s, create=True)
            s['max_attempts'] = new_max
            s['events'].append(event)
            self._write(s)
            return backup
