"""Sequential executor for the existing immutable task plan and state store.
Only trusted host workers return attestations. No model can transition state.
"""
from pathlib import Path
import json
from orchestration.task_context import TaskContextBuilder
from orchestration.task_scheduler import TaskStateError
from run_planning import save_new


def require(ok, message):
    if not ok:
        raise TaskStateError(message)


def identity(event):
    return {k: event[k] for k in ('task_id', 'attempt_id')}


def read_result(path, limit=2_000_000):
    with Path(path).open('rb') as f:
        raw = f.read(limit + 1)
    require(len(raw) <= limit, 'Worker evidence too large')
    return json.loads(raw)


class PlannedSupervisor:
    """The caller holds an executor lock for the entire invocation.

    Workers run synchronously. An interrupted attempt stays active; a host must
    inspect it before explicitly failing/retrying. No automatic replay of edits.
    """
    def __init__(self, store, work_root, worker, builder=None):
        self.store = store
        self.work_root = Path(work_root).resolve()
        self.worker = worker
        self.builder = builder or TaskContextBuilder()

    def run(self, *, max_tasks=None):
        if max_tasks is not None:
            require(type(max_tasks) is int and max_tasks > 0, 'Invalid task count')
        count = 0
        while max_tasks is None or count < max_tasks:
            state, scheduler = self.store.inspect()
            if scheduler.completed:
                return 'completed'
            require(not scheduler.active(), 'Active interrupted attempt: inspect before retrying')
            if scheduler.next_ready() is None:
                return 'paused'
            # Preview first to reject an oversized context without spending an attempt.
            self.builder.build_next(self.store)
            event = self.store.transition('start')
            ids = identity(event)
            try:
                task = next(t for t in scheduler.plan.tasks if t.id == event['task_id'])
                attempt = self.work_root / task.id / event['attempt_id']
                attempt.mkdir(parents=True, mode=0o700, exist_ok=False)
                context = self.builder.build_active(self.store, **ids)
                save_new(attempt/'execution_context.json', context.to_dict())
                # Adapter must finish all execution and stop its containers before returning.
                execution = self.worker.execute(task, context, attempt)
                require(isinstance(execution, dict), 'Invalid worker result')
                save_new(attempt/'execution.json', execution)
                self.store.transition('verify', **ids)
                verify = self.builder.build_active(self.store, **ids, stage='verification')
                save_new(attempt/'verification_context.json', verify.to_dict())
                attestation = self.worker.verify(task, verify, execution, attempt)
                # The state store checks every criterion, exact order, and attempt ID.
                save_new(attempt/'attestation.json', attestation)
                self.store.transition('complete', **ids, result=attestation)
                count += 1
                print(f'Completed {task.id}: {task.title}', flush=True)
            except Exception as error:
                reason = f'{type(error).__name__}: {error}'.replace('\x00', '')[:3500]
                self.store.transition('fail', **ids, reason=reason)
                print(f'Paused at {event["task_id"]}: {reason}', flush=True)
                return 'paused'
            # KeyboardInterrupt/SystemExit are intentionally not caught here.
            # No next task can start with an ambiguous active attempt.
        return 'completed' if self.store.inspect()[1].completed else 'paused'
