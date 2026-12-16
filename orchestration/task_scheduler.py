"""Deterministic sequential scheduler. Trusted host transitions only, no agent execution."""
from dataclasses import dataclass
from uuid import uuid4
import re


class TaskStateError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise TaskStateError(message)


def bounded_text(value, name, maximum=4000):
    require(isinstance(value, str) and 0 < len(value.strip()) <= maximum
            and len(value) <= maximum and '\x00' not in value, f'Invalid {name}')
    return value.strip()


def attempt_id(value):
    require(isinstance(value, str) and re.fullmatch('[a-f0-9]{32}', value), 'Invalid attempt ID')
    return value


@dataclass(frozen=True)
class TaskView:
    id: str
    status: str
    attempts: int
    attempt_id: str | None
    result: dict | None
    failure: str | None


class TaskScheduler:
    """Replayable transitions; callers must serialize writes via TaskStateStore.

    Verification is a trusted host attestation, NOT proof obtained by this class.
    READY/BLOCKED are derived; failed tasks require an explicit retry.
    """
    def __init__(self, plan, max_attempts=2, events=()):
        require(type(max_attempts) is int and 1 <= max_attempts <= 5, 'max_attempts must be 1..5')
        self.plan = plan
        self.max_attempts = max_attempts
        self._tasks = {t.id: t for t in plan.tasks}
        self._order = plan.topological_order()
        self._states = {t.id: {'status': 'pending', 'attempts': 0, 'attempt_id': None,
                               'result': None, 'failure': None} for t in plan.tasks}
        self._seen_attempts = set()
        for event in events:
            self.apply(event)

    def status(self, task_id):
        require(isinstance(task_id, str) and task_id in self._states, 'Unknown task')
        s = self._states[task_id]['status']
        if s == 'pending':
            deps = self._tasks[task_id].dependencies
            if all(self._states[d]['status'] == 'completed' for d in deps):
                return 'ready'
            if any(self.status(d) in ('failed', 'blocked') for d in deps):
                return 'blocked'
        return s

    def active(self):
        return next((t for t in self._order if self.status(t) in ('running', 'verifying')), None)

    def next_ready(self):
        # Fail closed: no independent work while a failure awaits operator decision.
        if self.active() or any(self.status(t) == 'failed' for t in self._order):
            return None
        return next((t for t in self._order if self.status(t) == 'ready'), None)

    def snapshot(self):
        import copy
        return [TaskView(t, self.status(t), self._states[t]['attempts'],
                         self._states[t]['attempt_id'], copy.deepcopy(self._states[t]['result']),
                         self._states[t]['failure']) for t in self._order]

    @property
    def completed(self):
        return all(self.status(t) == 'completed' for t in self._order)

    def apply(self, event):
        require(isinstance(event, dict), 'Invalid event')
        action = event.get('action')
        fields = {'start': set(), 'verify': set(), 'complete': {'result'},
                  'fail': {'reason'}, 'retry': set()}
        require(isinstance(action, str) and action in fields, 'Unknown transition')
        require(set(event) == {'action', 'task_id', 'attempt_id', 'at'} | fields[action], 'Invalid event fields')
        bounded_text(event['at'], 'timestamp', 64)
        t = event['task_id']; current = self.status(t); aid = attempt_id(event['attempt_id'])
        state = self._states[t]
        if action == 'start':
            require(self.next_ready() == t, 'Task is not the next executable task')
            require(state['attempts'] < self.max_attempts, 'Attempt limit reached')
            require(aid not in self._seen_attempts, 'Attempt ID already used')
            self._seen_attempts.add(aid)
            state.update(status='running', attempts=state['attempts']+1, attempt_id=aid,
                         failure=None, result=None)
            return
        require(state['attempt_id'] == aid, 'Stale or incorrect attempt ID')
        if action == 'verify':
            require(current == 'running', 'Only running tasks can enter verification')
            state['status'] = 'verifying'
        elif action == 'complete':
            require(current == 'verifying', 'Verification required before completion')
            state.update(status='completed', result=self._validate_result(t, event['result']))
        elif action == 'fail':
            require(current in ('running', 'verifying'), 'Only active tasks can fail')
            state.update(status='failed', failure=bounded_text(event['reason'], 'failure reason'))
        elif action == 'retry':
            require(current == 'failed' and not self.active(), 'Only failed inactive tasks can retry')
            require(state['attempts'] < self.max_attempts, 'Attempt limit reached')
            state.update(status='pending', attempt_id=None, result=None, failure=None)

    def _validate_result(self, task_id, result):
        require(isinstance(result, dict) and set(result) == {'summary', 'verification_ref', 'criteria', 'artifact_refs'},
                'Completion requires summary, verification_ref, criteria and artifact_refs')
        summary = bounded_text(result['summary'], 'summary')
        ref = bounded_text(result['verification_ref'], 'verification reference', 512)
        criteria = result['criteria']; required = self._tasks[task_id].acceptance_criteria
        require(isinstance(criteria, list) and len(criteria) == len(required), 'All acceptance criteria must be attested')
        cleaned = []
        for expected, item in zip(required, criteria):
            require(isinstance(item, dict) and set(item) == {'criterion', 'passed', 'evidence'}, 'Invalid criterion evidence')
            require(item['criterion'] == expected and item['passed'] is True, 'Every criterion must pass in plan order')
            cleaned.append({'criterion': expected, 'passed': True, 'evidence': bounded_text(item['evidence'], 'evidence', 2000)})
        refs = result['artifact_refs']
        require(isinstance(refs, list) and len(refs) <= 64, 'Invalid artifact references')
        return {'summary': summary, 'verification_ref': ref, 'criteria': cleaned,
                'artifact_refs': [bounded_text(r, 'artifact reference', 512) for r in refs]}
