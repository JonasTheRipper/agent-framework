"""Immutable, validated planning contract. No task execution or state changes."""
from dataclasses import dataclass
import re
from pathlib import PurePosixPath


class PlanValidationError(ValueError):
    """The proposed plan is not safe to accept as a structured plan."""


def _require(condition, message):
    if not condition:
        raise PlanValidationError(message)


def _integer(value, name, minimum, maximum):
    _require(type(value) is int and minimum <= value <= maximum,
             f'{name} must be an integer in [{minimum}, {maximum}]')
    return value


def _text(value, name, limit):
    _require(isinstance(value, str) and 0 < len(value.strip()) <= limit
             and len(value) <= limit and '\x00' not in value,
             f'{name} must be nonempty text of at most {limit} characters')
    return value.strip()


def _keys(value, keys, name):
    _require(isinstance(value, dict) and set(value) == set(keys),
             f'{name} must contain exactly: {", ".join(keys)}')


def _strings(value, name, maximum, item_limit, minimum=0):
    _require(isinstance(value, list) and minimum <= len(value) <= maximum,
             f'{name} must have {minimum}..{maximum} entries')
    result = tuple(_text(v, name, item_limit) for v in value)
    _require(len(set(result)) == len(result), f'{name} contains duplicates')
    return result


def _project(value):
    _require(isinstance(value, str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,63}', value),
             'Invalid project name')
    return value


def _path(value):
    # These are advisory paths relative to the project, never filesystem commands.
    p = PurePosixPath(value)
    _require(not p.is_absolute() and p.as_posix() == value and
             all(re.fullmatch(r'[A-Za-z0-9_.-]+', part) and part not in
                 ('.', '..', '.git', '.cargo', 'target') for part in p.parts)
             and value not in ('.', '..'),
             'File hints must be canonical project-relative paths; no traversal or reserved directories')
    return value


@dataclass(frozen=True)
class PlanLimits:
    max_tasks: int = 12
    min_task_completion_tokens: int = 1000
    max_task_completion_tokens: int = 15000
    max_planned_completion_tokens: int = 100000

    def __post_init__(self):
        _integer(self.max_tasks, 'max_tasks', 2, 32)
        _integer(self.min_task_completion_tokens, 'min_task_completion_tokens', 1, 1000000)
        _integer(self.max_task_completion_tokens, 'max_task_completion_tokens',
                 self.min_task_completion_tokens, 1000000)
        _integer(self.max_planned_completion_tokens, 'max_planned_completion_tokens',
                 2*self.min_task_completion_tokens, 10000000)

    def to_dict(self):
        return dict(vars(self))


TASK_KEYS = ('id', 'title', 'kind', 'objective', 'dependencies', 'file_hints',
             'acceptance_criteria', 'completion_tokens')
PLAN_KEYS = ('summary', 'tasks')
KINDS = ('research', 'implementation', 'integration')


@dataclass(frozen=True)
class PlannedTask:
    id: str
    title: str
    kind: str
    objective: str
    dependencies: tuple[str, ...]
    file_hints: tuple[str, ...]
    acceptance_criteria: tuple[str, ...]
    completion_tokens: int

    @classmethod
    def from_dict(cls, data, limits):
        _keys(data, TASK_KEYS, 'Task')
        task_id = _text(data['id'], 'Task id', 16)
        _require(re.fullmatch(r'T[1-9][0-9]{0,5}', task_id), 'Task id must look like T1')
        kind = data['kind']
        _require(isinstance(kind, str) and kind in KINDS, 'Unknown task kind')
        return cls(task_id, _text(data['title'], 'title', 120), kind,
                   _text(data['objective'], 'objective', 2500),
                   _strings(data['dependencies'], 'dependencies', limits.max_tasks, 16),
                   tuple(_path(p) for p in _strings(data['file_hints'], 'file_hints', 16, 200)),
                   _strings(data['acceptance_criteria'], 'acceptance_criteria', 12, 400, 1),
                   _integer(data['completion_tokens'], 'completion_tokens',
                            limits.min_task_completion_tokens, limits.max_task_completion_tokens))

    def to_dict(self):
        data = dict(vars(self))
        for name in ('dependencies', 'file_hints', 'acceptance_criteria'):
            data[name] = list(data[name])
        return data


@dataclass(frozen=True)
class TaskPlan:
    project: str
    summary: str
    tasks: tuple[PlannedTask, ...]

    @classmethod
    def from_dict(cls, project, data, limits):
        _project(project)
        _keys(data, PLAN_KEYS, 'Plan')
        raw = data['tasks']
        _require(isinstance(raw, list) and 2 <= len(raw) <= limits.max_tasks,
                 f'Plan must contain 2..{limits.max_tasks} tasks')
        tasks = tuple(PlannedTask.from_dict(t, limits) for t in raw)
        plan = cls(project, _text(data['summary'], 'summary', 1600), tasks)
        _require(len({t.id for t in tasks}) == len(tasks), 'Duplicate task id')
        by_id = {t.id: t for t in tasks}
        for t in tasks:
            _require(t.id not in t.dependencies, f'{t.id} depends on itself')
            _require(all(d in by_id for d in t.dependencies), f'{t.id} has unknown dependency')
        plan.topological_order()  # rejects cycles before traversing ancestors
        finals = [t for t in tasks if t.kind == 'integration']
        _require(len(finals) == 1, 'Exactly one final integration task is required')
        _require(any(t.kind == 'implementation' for t in tasks), 'At least one implementation task is required')
        ancestors = set()
        stack = list(finals[0].dependencies)
        while stack:
            task_id = stack.pop()
            if task_id not in ancestors:
                ancestors.add(task_id)
                stack.extend(by_id[task_id].dependencies)
        _require(ancestors == set(by_id) - {finals[0].id},
                 'Final integration must transitively depend on every other task')
        _require(plan.planned_completion_tokens <= limits.max_planned_completion_tokens,
                 'Sum of proposed completion budgets exceeds plan limit')
        return plan

    def topological_order(self):
        """Stable order, using proposal order as tie breaker (no execution)."""
        remaining = list(self.tasks)
        done = set()
        result = []
        while remaining:
            next_task = next((t for t in remaining if set(t.dependencies) <= done), None)
            if next_task is None:
                raise PlanValidationError('Dependency cycle detected')
            remaining.remove(next_task)
            done.add(next_task.id)
            result.append(next_task.id)
        return tuple(result)

    @property
    def planned_completion_tokens(self):
        return sum(t.completion_tokens for t in self.tasks)

    def to_dict(self):
        return {'summary': self.summary, 'tasks': [t.to_dict() for t in self.tasks]}


def plan_tool_schema(limits):
    def string(n):
        return {'type': 'string', 'minLength': 1, 'maxLength': n}
    def array(n, item, minimum=0):
        return {'type': 'array', 'minItems': minimum, 'maxItems': n,
                'uniqueItems': True, 'items': item}
    task = {'type': 'object', 'additionalProperties': False, 'required': list(TASK_KEYS),
            'properties': {
                'id': {'type': 'string', 'pattern': '^T[1-9][0-9]{0,5}$'},
                'title': string(120), 'kind': {'type': 'string', 'enum': list(KINDS)},
                'objective': string(2500),
                'dependencies': array(limits.max_tasks, string(16)),
                'file_hints': array(16, string(200)),
                'acceptance_criteria': array(12, string(400), 1),
                'completion_tokens': {'type': 'integer', 'minimum': limits.min_task_completion_tokens,
                                      'maximum': limits.max_task_completion_tokens}}}
    return {'type': 'function', 'function': {'name': 'submit_plan',
            'description': 'Submit the complete proposed task DAG for host validation; do not execute tasks.',
            'parameters': {'type': 'object', 'additionalProperties': False, 'required': list(PLAN_KEYS),
                           'properties': {'summary': string(1600),
                                          'tasks': {'type': 'array', 'minItems': 2,
                                                    'maxItems': limits.max_tasks, 'items': task}}}}}
