"""Install budget orchestration without replacing customized launcher prompts."""
import argparse
import ast
import os
from pathlib import Path
import tempfile

MARKER = '# supervisor-budgets:v1'


def replace(source, old, new, count=1):
    if source.count(old) != count:
        raise ValueError(f'Unexpected source: expected {count} occurrence(s) of {old!r}; no changes written.')
    return source.replace(old, new)


def instrument_supervisor(source):
    ast.parse(source)
    if MARKER in source:
        if 'self.repair_limits = RepairLimits(' not in source or 'begin_budget("review")' not in source:
            raise ValueError('Partial supervisor budget installation detected.')
        return source
    changes = [
        ('from typing import TYPE_CHECKING', 'from typing import TYPE_CHECKING\nfrom .supervisor_budget import RepairLimits\n' + MARKER),
        ('workspace_manager: WorkspaceManager, max_repairs: int = 2,',
         'workspace_manager: WorkspaceManager, max_repairs: int | None = None,'),
        ('        if max_repairs < 0 or min_tests < 1:',
         '        if max_repairs is None:\n'
         '            if type(max_implementation_repairs) is int and type(max_test_repairs) is int:\n'
         '                max_repairs = max_implementation_repairs + max_test_repairs\n'
         '            else:\n                max_repairs = 2\n'
         '        if type(max_repairs) is not int or max_repairs < 0 or min_tests < 1:'),
        ('mode: str = "maintenance", test_generator=None):',
         'mode: str = "maintenance", test_generator=None, *,\n                 max_implementation_repairs=None, max_test_repairs=None,\n                 max_review_rounds=None, budget_context=None):'),
        ('        self.max_repairs = max_repairs',
         '        self.repair_limits = RepairLimits(max_repairs, max_implementation_repairs,\n'
         '                                          max_test_repairs, max_review_rounds)\n'
         '        self.budget_context = budget_context\n        self.max_repairs = max_repairs'),
        ('        if self.git_manager is not None:\n            settings.update',
         '        settings.update(self.repair_limits.settings())\n        if self.git_manager is not None:\n            settings.update'),
        ('    git_events: tuple[dict, ...] = ()',
         '    git_events: tuple[dict, ...] = ()\n    review_attempts: int = 0\n    budget_status: dict | None = None'),
        ('        test_repairs = 0\n', '        test_repairs = 0\n        review_attempts = 0\n'),
        ('            test_repairs = state["test_repairs"]',
         '            test_repairs = state["test_repairs"]\n'
         '            review_attempts = state.get("review_attempts", len(state["rounds"]))\n'
         '            if (type(review_attempts) is not int or review_attempts < len(state["rounds"])\n'
         '                    or type(repairs) is not int or type(test_repairs) is not int\n'
         '                    or not 0 <= test_repairs <= repairs):\n'
         '                raise ValueError("Invalid checkpoint budget counters.")\n'
         '            if self.repair_limits.split and (("review_attempts" not in state\n'
         '                    and (state["phase"] != "review_pending" or repairs or state["rounds"]))\n'
         '                    or review_attempts > self.repair_limits.reviews\n'
         '                    or repairs - test_repairs > self.repair_limits.implementation\n'
         '                    or test_repairs > self.repair_limits.test):\n'
         '                raise ValueError("Invalid split budget checkpoint.")'),
        ('tuple(rounds), repairs, test_repairs, test_candidate, tuple(git_events))',
         'tuple(rounds), repairs, test_repairs, test_candidate, tuple(git_events),\n'
         '                                        review_attempts, self.repair_limits.status(repairs, test_repairs, review_attempts, len(rounds)))'),
        ('test_repairs, test_candidate, tuple(git_events))\n\n        def capture',
         'test_repairs, test_candidate, tuple(git_events), review_attempts, budget_status())\n\n        def capture'),
        ('        def checkpoint(phase, *, active_snapshot=None, status=None, reason=None):',
         '        def budget_status():\n'
         '            return self.repair_limits.status(repairs, test_repairs, review_attempts, len(rounds))\n\n'
         '        def begin_budget(phase):\n'
         '            if self.budget_context is not None:\n'
         '                self.budget_context.begin(phase, budget_status())\n\n'
         '        def review_available():\n'
         '            return not self.repair_limits.split or review_attempts < self.repair_limits.reviews\n\n'
         '        def checkpoint(phase, *, active_snapshot=None, status=None, reason=None):'),
        ('state.update(phase=phase, repairs=repairs, test_repairs=test_repairs,',
         'state.update(phase=phase, repairs=repairs, test_repairs=test_repairs,\n'
         '                         review_attempts=review_attempts, budget_status=budget_status(),'),
        ('                self.developer.run(\n', '                begin_budget("initial_development")\n                self.developer.run(\n'),
        ('                self.test_generator(candidate, task)', '                begin_budget("test_generation")\n                self.test_generator(candidate, task)'),
        ('        while True:\n            number = len(rounds) + 1',
         '        while True:\n            if not review_available():\n'
         '                return finish("review_limit", "Maximum review attempts reached.")\n'
         '            number = len(rounds) + 1'),
        ('            print(f"\\n=== Review {number} (repairs {repairs}/{self.max_repairs}) ===", flush=True)',
         '            if self.repair_limits.split:\n'
         '                print(f"\\n=== Review {number} (attempt {review_attempts + 1}/{self.repair_limits.reviews}; "\n'
         '                      f"implementation repairs {repairs - test_repairs}/{self.repair_limits.implementation}; "\n'
         '                      f"test repairs {test_repairs}/{self.repair_limits.test}) ===", flush=True)\n'
         '            else:\n'
         '                print(f"\\n=== Review {number} (repairs {repairs}/{self.max_repairs}) ===", flush=True)'),
        ('            checkpoint("review_running", active_snapshot=snapshot.project)',
         '            review_attempts += 1\n            checkpoint("review_running", active_snapshot=snapshot.project)\n'
         '            begin_budget("review")'),
        ('            if repairs >= self.max_repairs:\n                return finish("repair_limit", "Maximum repair attempts reached.")',
         '            if not self.repair_limits.split and repairs >= self.max_repairs:\n'
         '                return finish("repair_limit", "Maximum repair attempts reached.")'),
        ('            if categories in ({"test_defect"}, {"test_defect", "implementation_defect"}):\n',
         '            if categories in ({"test_defect"}, {"test_defect", "implementation_defect"}):\n'
         '                denied = self.repair_limits.denial("test", repairs, test_repairs)\n'
         '                if denied:\n                    return finish("repair_limit", denied)\n'
         '                if not review_available():\n'
         '                    return finish("review_limit", "No review slot remains to verify a test repair.")\n'),
        ('                    self.test_repairer(candidate, repair_task)',
         '                    begin_budget("test_repair")\n                    self.test_repairer(candidate, repair_task)'),
        ('            print(f"\\n=== Repair {repairs + 1}/{self.max_repairs} ===", flush=True)',
         '            denied = self.repair_limits.denial("implementation", repairs, test_repairs)\n'
         '            if denied:\n                return finish("repair_limit", denied)\n'
         '            if not review_available():\n'
         '                return finish("review_limit", "No review slot remains to verify an implementation repair.")\n'
         '            print(f"\\n=== Implementation repair {repairs - test_repairs + 1} ===", flush=True)'),
        ('                self.developer.run(repair_task)',
         '                begin_budget("implementation_repair")\n                self.developer.run(repair_task)'),
    ]
    for old, new in changes:
        source = replace(source, old, new)
    ast.parse(source)
    return source


def instrument_launcher(source):
    ast.parse(source)
    if MARKER in source:
        if 'budget_context=budget_context' not in source or source.count('budget_context.agent(') != 4:
            raise ValueError('Partial launcher budget installation detected.')
        return source
    if 'ObservedCheckpointManager' not in source or 'with_research_tool(' not in source:
        raise ValueError('Install observability and research integration first.')
    changes = [
        ('from orchestration.supervisor import Supervisor',
         'from orchestration.supervisor import Supervisor\n'
         'from orchestration.supervisor_budget import (\n'
         '    FIELDS, BudgetContext, add_arguments, configure_new, restore_arguments,\n)\n' + MARKER),
        ('    args = parser.parse_args()', '    add_arguments(parser)\n    args = parser.parse_args()'),
        ('args.versions_dir, args.auto_rollback, args.mode, args.task_file\n',
         'args.versions_dir, args.auto_rollback, args.mode, args.task_file,\n'
         '                *(getattr(args, key) for key in FIELDS)\n'),
        ('            task = state["task"]', '            restore_arguments(args, state["settings"])\n            task = state["task"]'),
        ('            args.max_repairs = 2 if args.max_repairs is None else args.max_repairs',
         '            try:\n                configure_new(args)\n'
         '            except (OSError, ValueError, yaml.YAMLError) as error:\n'
         '                parser.error(str(error))'),
        ('    developer = DeveloperAgent(', '    budget_context = BudgetContext(checkpoints.logger)\n    developer = budget_context.agent(DeveloperAgent,'),
        ('    tester = TestingAgent(', '    tester = budget_context.agent(TestingAgent,'),
        ('ToolAgent(backend=backend,', 'budget_context.agent(ToolAgent, backend=backend,', 2),
        ('mode=args.mode, test_generator=generate_tests)',
         'mode=args.mode, test_generator=generate_tests,\n'
         '                            max_implementation_repairs=args.max_implementation_repairs,\n'
         '                            max_test_repairs=args.max_test_repairs,\n'
         '                            max_review_rounds=args.max_review_rounds,\n'
         '                            budget_context=budget_context)'),
        ('        "test_repairs": result.test_repairs,',
         '        "test_repairs": result.test_repairs,\n'
         '        "implementation_repairs": result.repairs - result.test_repairs,\n'
         '        "review_attempts": result.review_attempts,\n'
         '        "budget_status": result.budget_status,'),
    ]
    for change in changes:
        source = replace(source, *change)
    ast.parse(source)
    return source


def atomic_write(path, data):
    fd, tmp = tempfile.mkstemp(prefix='.supervisor-budget-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as file:
            file.write(data)
            file.flush(); os.fsync(file.fileno())
        os.chmod(tmp, path.stat().st_mode & 0o777)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp): os.unlink(tmp)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    try:
        pending = []
        for path, transform in ((Path('orchestration/supervisor.py'), instrument_supervisor),
                                (Path('run_supervisor.py'), instrument_launcher)):
            original = path.read_text(encoding='utf-8')
            updated = transform(original)
            if original != updated:
                backup = path.with_suffix('.py.pre_supervisor_budgets')
                if backup.exists():
                    raise ValueError(f'Backup already exists: {backup}; inspect before retrying.')
                pending.append((path, original, updated, backup))
        if not pending:
            print('Supervisor budgets already enabled.'); return 0
        if len(pending) != 2:
            raise ValueError('Partial installation detected; restore both original files first.')
        if args.check:
            print('Both source files compatible; no files changed.'); return 0
        for path, original, updated, backup in pending:
            with backup.open('x', encoding='utf-8') as file:
                file.write(original); file.flush(); os.fsync(file.fileno())
        written = []
        try:
            for path, original, updated, backup in pending:
                atomic_write(path, updated); written.append((path, original))
        except BaseException:
            for path, original in reversed(written): atomic_write(path, original)
            raise
        print('Supervisor budgets enabled; originals saved as *.py.pre_supervisor_budgets.')
        return 0
    except (OSError, ValueError, SyntaxError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    raise SystemExit(main())
