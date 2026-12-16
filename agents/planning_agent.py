"""Bounded, tool-less planner except for a single structured plan submission."""
from dataclasses import dataclass
import json
import time
from orchestration.task_plan import (PlanLimits, TaskPlan, PlanValidationError,
                                     plan_tool_schema, _integer, _project, _text)


SYSTEM_PROMPT = '''You are the PlanningAgent for a local Rust software development framework.
Produce a small, dependency-aware plan, not implementation code. Use submit_plan exactly once per response.
The host will validate the plan; you have no filesystem, network or execution tools.
Preserve the user's full project requirements and constraints. The original task will be provided to workers as well.
Split work into independently verifiable vertical increments with concrete deliverables and acceptance criteria.
Avoid tiny tasks that only add overhead. Aim for 4–8 tasks on substantial projects, fewer for simple ones.
Each implementation task should leave the repository buildable and testable, including any needed scaffolding.
Use research tasks only where needed/requested; prefer one shared research task rather than duplicate research.
Dependencies must reflect actual prerequisites. File hints are project-relative suggestions, not write permissions.
Include a single final integration task transitively depending on all other tasks, checking project-wide requirements.
Every task must have observable acceptance criteria (tests, expected behavior, or research evidence).
Use estimated completion-token allocations within the host limits. Do not assume unused budget can be reused.
Do not add shell commands to execute or invent evidence about an existing project. Do not claim tasks are done.
If the host rejects a proposal, submit a corrected complete plan, not a patch.'''


@dataclass(frozen=True)
class PlanningLimits:
    max_attempts: int = 3
    max_request_tokens: int = 6144
    max_completion_tokens: int = 16000
    max_task_chars: int = 24000

    def __post_init__(self):
        _integer(self.max_attempts, 'max_attempts', 1, 10)
        _integer(self.max_request_tokens, 'max_request_tokens', 1, 32768)
        _integer(self.max_completion_tokens, 'max_completion_tokens', 1, 100000)
        _integer(self.max_task_chars, 'max_task_chars', 1, 100000)


class PlanningFailed(RuntimeError):
    pass


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise PlanValidationError('Duplicate JSON object key in proposal')
        result[key] = value
    return result


def _reject_constant(_):
    raise PlanValidationError('Non-finite JSON number in proposal')


def _extract(response):
    if getattr(response, 'finish_reason', None) != 'tool_calls':
        raise PlanValidationError('A complete submit_plan tool call is required (not prose or truncated output)')
    msg = getattr(response, 'message', None)
    calls = msg.get('tool_calls') if isinstance(msg, dict) else None
    if not isinstance(calls, list) or len(calls) != 1:
        raise PlanValidationError('Exactly one submit_plan tool call is required')
    call = calls[0]
    fn = call.get('function') if isinstance(call, dict) else None
    if not isinstance(fn, dict) or fn.get('name') != 'submit_plan':
        raise PlanValidationError('Only submit_plan is permitted')
    args = fn.get('arguments')
    if not isinstance(args, str) or len(args) > 160000:
        raise PlanValidationError('Plan arguments missing or too large')
    try:
        return json.loads(args, object_pairs_hook=_unique_pairs, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise PlanValidationError('Invalid plan JSON: '+str(exc)[:180]) from exc


def _count(usage, key):
    value = usage.get(key) if isinstance(usage, dict) else None
    return value if type(value) is int and value >= 0 else None


class PlanningAgent:
    """Use a dedicated backend instance: max_tokens is temporarily clamped."""
    def __init__(self, backend, *, plan_limits=None, planning_limits=None):
        self.backend = backend
        self.plan_limits = plan_limits or PlanLimits()
        self.planning_limits = planning_limits or PlanningLimits()
        self.attempts = []
        self.charged_completion_tokens = 0

    def create_plan(self, project, task):
        _project(project)
        task = _text(task, 'Original task', self.planning_limits.max_task_chars)
        self.attempts = []
        self.charged_completion_tokens = 0
        original = getattr(self.backend, 'max_tokens', None)
        if type(original) is not int or original < 1:
            raise PlanningFailed('Backend must expose a positive max_tokens limit')
        limits = self.planning_limits
        base = [{'role': 'system', 'content': SYSTEM_PROMPT},
                {'role': 'user', 'content': json.dumps({'project': project,
                    'original_task': task, 'plan_limits': self.plan_limits.to_dict()}, ensure_ascii=False)}]
        last_error = None
        for attempt in range(1, limits.max_attempts+1):
            cap = min(original, limits.max_request_tokens,
                      limits.max_completion_tokens-self.charged_completion_tokens)
            if cap < 1:
                break
            # Rebuild the context on every attempt. Do not retain rejected large arguments or reasoning.
            messages = [dict(m) for m in base]
            if last_error:
                messages[1]['content'] += '\n\nHost validation feedback from previous attempt: '+last_error
            started = time.monotonic()
            self.backend.max_tokens = cap
            try:
                response = self.backend.generate(messages=messages, tools=[plan_tool_schema(self.plan_limits)])
            except Exception as exc:
                # Backend failure: token usage unknown; charge reserved allowance and stop.
                self.charged_completion_tokens += cap
                self.attempts.append({'attempt': attempt, 'request_max_tokens': cap,
                    'seconds': time.monotonic()-started, 'status': 'backend_error',
                    'exception_type': type(exc).__name__, 'charged_completion_tokens': cap})
                raise PlanningFailed('Planning backend failed: '+type(exc).__name__) from exc
            finally:
                self.backend.max_tokens = original
            usage = getattr(response, 'usage', None)
            completion = _count(usage, 'completion_tokens')
            charge = completion if completion is not None else cap
            self.charged_completion_tokens += charge
            record = {'attempt': attempt, 'request_max_tokens': cap,
                      'seconds': time.monotonic()-started, 'status': 'rejected',
                      'finish_reason': getattr(response, 'finish_reason', None),
                      'prompt_tokens': _count(usage, 'prompt_tokens'),
                      'completion_tokens': completion, 'total_tokens': _count(usage, 'total_tokens'),
                      'charged_completion_tokens': charge}
            self.attempts.append(record)
            if self.charged_completion_tokens > limits.max_completion_tokens or (completion is not None and completion > cap):
                record['error'] = 'Backend exceeded requested completion budget'
                raise PlanningFailed(record['error'])
            try:
                plan = TaskPlan.from_dict(project, _extract(response), self.plan_limits)
            except PlanValidationError as exc:
                last_error = str(exc)[:500]
                record['error'] = last_error
                continue
            record['status'] = 'accepted'
            return plan
        raise PlanningFailed('No valid plan within planning budget: '+(last_error or 'completion budget exhausted'))

    def metrics(self):
        return {'attempts': list(self.attempts),
                'charged_completion_tokens': self.charged_completion_tokens,
                'max_completion_tokens': self.planning_limits.max_completion_tokens,
                'note': 'Successful response usage; missing completion usage charged at requested cap. '
                        'Backend-internal discarded generations are not included.'}
