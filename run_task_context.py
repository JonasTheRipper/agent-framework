"""Preview a task context or inspect a claimed attempt without running an agent."""
import argparse
import json
from pathlib import Path
import sys
from orchestration.task_context import TaskContextBuilder, TaskContextLimits
from orchestration.task_state import TaskStateStore


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--state', type=Path, required=True)
    p.add_argument('--active-task')
    p.add_argument('--attempt-id')
    p.add_argument('--stage', choices=('execution', 'verification'), default='execution')
    p.add_argument('--max-prompt-bytes', type=int, default=65536)
    p.add_argument('--prompt-only', action='store_true')
    args = p.parse_args(argv)
    if bool(args.active_task) != bool(args.attempt_id):
        p.error('--active-task and --attempt-id must be supplied together')
    if not args.active_task and args.stage != 'execution':
        p.error('Verification requires an active attempt')
    try:
        if not args.state.is_file():
            raise ValueError('State file does not exist; initialize with run_task_scheduler.py first')
        store = TaskStateStore(args.state)
        builder = TaskContextBuilder(TaskContextLimits(args.max_prompt_bytes))
        context = (builder.build_active(store, task_id=args.active_task, attempt_id=args.attempt_id,
                                        stage=args.stage) if args.active_task else builder.build_next(store))
        print(context.prompt if args.prompt_only else json.dumps(context.to_dict(), ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, TypeError, KeyError, RecursionError) as exc:
        print(f'Task context failed: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
