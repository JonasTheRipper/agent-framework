"""Initialize and inspect task execution state; no LLM or workspace execution."""
import argparse
import json
from pathlib import Path
import sys

from run_planning import load_config
from orchestration.task_state import TaskStateStore, read_json


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument('--init', type=Path, metavar='PLAN')
    group.add_argument('--status', action='store_true')
    group.add_argument('--next', action='store_true')
    p.add_argument('--state', type=Path, required=True)
    p.add_argument('--max-attempts', type=int, default=None)
    args = p.parse_args(argv)
    if args.max_attempts is not None and not args.init:
        p.error('--max-attempts is only used during initialization')
    store = TaskStateStore(args.state)
    try:
        if args.init:
            _, limits = load_config()
            store.initialize(read_json(args.init), limits,
                             max_attempts=2 if args.max_attempts is None else args.max_attempts)
            print('Initialized:', args.state)
        state, scheduler = store.inspect()
        if args.next:
            task_id = scheduler.next_ready()
            task = next((t for t in scheduler.plan.tasks if t.id == task_id), None)
            print(json.dumps(task.to_dict() if task else None, ensure_ascii=False, indent=2))
            return 0
        print(f'Project: {scheduler.plan.project} | Plan: {state["plan"]["plan_id"]}')
        print(f'Completed: {scheduler.completed} | Next: {scheduler.next_ready() or "none"}')
        titles = {t.id: t.title for t in scheduler.plan.tasks}
        for task in scheduler.snapshot():
            print(f'{task.id:8} {task.status:10} attempts={task.attempts}/{scheduler.max_attempts} {titles[task.id]}')
            if task.status in ('running','verifying','failed'):
                print(f'  attempt_id={task.attempt_id}')
            if task.failure:
                print(f'  failure={task.failure}')
        print('Inspection only; no task executed or verified.')
        return 0
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        print(f'Task scheduler failed: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
