"""Generate or validate a plan without running a developer or modifying a workspace."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from uuid import uuid4

from agents.planning_agent import PlanningAgent, PlanningLimits, PlanningFailed
from orchestration.task_plan import PlanLimits, TaskPlan, PlanValidationError, _project, _text

ROOT = Path(__file__).resolve().parent


def load_json(path, limit=2_000_000):
    with path.open('rb') as f:
        raw = f.read(limit+1)
    if len(raw) > limit:
        raise ValueError('Input file too large')
    return json.loads(raw)


def task_digest(task):
    return hashlib.sha256(task.encode('utf-8')).hexdigest()


def envelope(plan, task, agent, backend_name):
    return {'schema_version': 1, 'plan_id': uuid4().hex,
            'created_at': datetime.now(timezone.utc).isoformat(),
            'project': plan.project, 'original_task': task,
            'original_task_sha256': task_digest(task), 'backend': backend_name,
            'plan_limits': agent.plan_limits.to_dict(), 'plan': plan.to_dict(),
            'topological_order': list(plan.topological_order()),
            'planned_completion_tokens': plan.planned_completion_tokens,
            'planning_metrics': agent.metrics(), 'status': 'proposed'}


def validate_envelope(data, limits):
    # Validate against current host limits, not limits supplied by an imported plan.
    if not isinstance(data, dict) or type(data.get('schema_version')) is not int or data['schema_version'] != 1:
        raise PlanValidationError('Unsupported plan schema')
    task = _text(data.get('original_task'), 'original task', limits[1].max_task_chars)
    if task_digest(task) != data.get('original_task_sha256'):
        raise PlanValidationError('Original task checksum mismatch')
    if data.get('status') != 'proposed':
        raise PlanValidationError('Only proposed plans are supported in v1')
    plan = TaskPlan.from_dict(data.get('project'), data.get('plan'), limits[0])
    if (list(plan.topological_order()) != data.get('topological_order') or
            plan.planned_completion_tokens != data.get('planned_completion_tokens')):
        raise PlanValidationError('Derived plan metadata mismatch')
    return plan


def save_new(path, data):
    """Publish a complete file exclusively; never overwrite another plan."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.plan-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.link(tmp, path)  # Atomic, fails if destination already exists (Linux).
    finally:
        os.unlink(tmp)


def load_config():
    import yaml
    with (ROOT/'config/planning.yaml').open(encoding='utf-8') as f:
        config = yaml.safe_load(f)['planning']
    return config, (PlanLimits(**config['plan_limits']), PlanningLimits(**config['planning_limits']))


def make_backend(name):
    import yaml
    from backends.qwen_backend import QwenBackend
    with (ROOT/'config/backends.yaml').open(encoding='utf-8') as f:
        config = dict(yaml.safe_load(f)['backends'][name])
    # No automatic loop retries for the dedicated planning backend: keep the
    # request count and completion budget legible. Existing backend unchanged.
    config['max_generation_retries'] = 0
    return QwenBackend(config)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--task-file', type=Path)
    group.add_argument('--task')
    group.add_argument('--validate', type=Path)
    parser.add_argument('--project')
    parser.add_argument('-o', '--output', type=Path)
    args = parser.parse_args(argv)
    agent = None
    try:
        config, limits = load_config()
        if args.validate:
            if args.project or args.output:
                parser.error('--validate cannot be combined with --project or --output')
            plan = validate_envelope(load_json(args.validate), limits)
            print('Valid proposed plan:', plan.project)
            print('Order:', ' -> '.join(plan.topological_order()))
            return 0
        if not args.project:
            parser.error('--project is required for planning')
        project = _project(args.project)
        if args.task_file:
            with args.task_file.open('r', encoding='utf-8') as f:
                task = f.read(limits[1].max_task_chars+1)
        else:
            task = args.task
        task = _text(task, 'Original task', limits[1].max_task_chars)
        path = args.output or ROOT/'plans'/f'{project}_{uuid4().hex[:12]}.json'
        if path.exists() or path.is_symlink():
            raise FileExistsError(f'Output already exists: {path}')
        agent = PlanningAgent(make_backend(config['backend']), plan_limits=limits[0], planning_limits=limits[1])
        plan = agent.create_plan(project, task)
        data = envelope(plan, task, agent, config['backend'])
        save_new(path, data)
        print('\n=== Validated proposed plan ===')
        for task_id in plan.topological_order():
            item = next(t for t in plan.tasks if t.id == task_id)
            print(f'{item.id}: {item.title} | dependencies: {", ".join(item.dependencies) or "none"} | '
                  f'proposed completion tokens: {item.completion_tokens}')
        print(f'Planned completion tokens: {plan.planned_completion_tokens}')
        print(f'Plan saved: {path}')
        print('No tasks executed. Structural validation does not establish semantic correctness.')
        return 0
    except (OSError, ValueError, KeyError, TypeError, PlanningFailed, ImportError) as exc:
        print(f'Planning failed: {exc}', file=sys.stderr)
        if agent is not None:
            print(json.dumps(agent.metrics(), ensure_ascii=False), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('Planning interrupted; no unfinished proposal is published.', file=sys.stderr)
        return 130


if __name__ == '__main__':
    raise SystemExit(main())
