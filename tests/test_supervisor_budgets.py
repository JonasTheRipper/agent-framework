"""Budget policy and resume tests; no model, network or Podman required."""
import argparse
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from enable_supervisor_budgets import instrument_launcher, instrument_supervisor
from orchestration.checkpoint_manager import CheckpointManager
from orchestration.supervisor import Supervisor
from orchestration.supervisor_budget import (
    FIELDS, BudgetContext, RepairLimits, add_arguments, configure_new, restore_arguments,
)
from orchestration.workspace_manager import WorkspaceManager
from reports.test_report import CargoTestRun, Finding, TestReport as Report


@pytest.fixture
def setup(tmp_path, monkeypatch):
    dev, test = tmp_path / 'dev', tmp_path / 'test'
    dev.mkdir(); test.mkdir()
    monkeypatch.setattr(Path, 'is_mount', lambda p: p in (dev, test))
    (dev / 'stack/src').mkdir(parents=True)
    (dev / 'stack/Cargo.toml').write_text('[package]\nname="stack"\nversion="0.1.0"\n')
    (dev / 'stack/src/lib.rs').write_text('implementation')
    (test / 'seed/tests').mkdir(parents=True)
    (test / 'seed/tests/independent_tests.rs').write_text('#[test] fn original() {}\n')
    return WorkspaceManager(dev, test), CheckpointManager(tmp_path / 'runs')


class QA:
    def __init__(self, *outcomes):
        self.outcomes = iter(outcomes)
        self.calls = 0

    def run_report(self, task):
        self.calls += 1
        project = task.split('directory ', 1)[1].split('. ', 1)[0]
        outcome = next(self.outcomes)
        if isinstance(outcome, BaseException):
            raise outcome
        cats = outcome if isinstance(outcome, tuple) else (outcome,) if outcome else ()
        failed = bool(cats)
        run = CargoTestRun(status='failed' if failed else 'passed',
                           returncode=101 if failed else 0, passed=5, failed=int(failed),
                           ignored=0, timed_out=False, output_limit_exceeded=False, error_output='')
        return Report(project=project, summary='review', test_runs=(run,), findings=tuple(
            Finding(title='Defect', severity='medium', description='defect', evidence='source',
                    recommendation='repair', verified=True, category=c) for c in cats))


class Developer:
    def __init__(self, error=None):
        self.calls = 0
        self.error = error

    def run(self, task):
        self.calls += 1
        if self.error:
            raise self.error


def repair(snapshot, task):
    p = snapshot.path / 'tests/independent_tests.rs'
    p.write_text(p.read_text() + '// repair\n')


def build(setup, qa, dev=None, i=3, t=2, r=6, context=None, repairer=repair):
    manager, cp = setup
    return Supervisor(dev or Developer(), qa, manager, checkpoint_manager=cp,
                      test_repairer=repairer, max_implementation_repairs=i,
                      max_test_repairs=t, max_review_rounds=r, budget_context=context)


def run(sup, resume_id=None):
    return sup.run('stack', 'seed', 'verify', resume_id=resume_id)


def saved(setup):
    cp = setup[1]
    return cp.load(next(p.name for p in cp.root.iterdir() if p.is_dir()))


I, T = 'implementation_defect', 'test_defect'


def test_independent_budgets_and_all_six_reviews(setup):
    dev, qa = Developer(), QA(I, I, I, T, T, None)
    result = run(build(setup, qa, dev))
    assert result.status == 'passed'
    assert result.repairs == 5 and result.test_repairs == 2 and dev.calls == 3
    assert result.review_attempts == qa.calls == 6
    assert result.budget_status['review_rounds_remaining'] == 0
    assert saved(setup)['settings']['max_repairs'] == 5
    assert saved(setup)['budget_status'] == result.budget_status


def test_test_budget_cannot_be_borrowed_by_developer(setup):
    dev = Developer()
    result = run(build(setup, QA(I, I), dev, i=1, t=4))
    assert result.status == 'repair_limit' and 'implementation' in result.reason
    assert dev.calls == 1 and result.test_repairs == 0
    assert result.budget_status['test_repairs_remaining'] == 4


def test_implementation_budget_cannot_be_borrowed_by_test_repair(setup):
    result = run(build(setup, QA(T, T), i=4, t=1))
    assert result.status == 'repair_limit' and 'test repair' in result.reason
    assert result.repairs == result.test_repairs == 1
    assert result.budget_status['implementation_repairs_remaining'] == 4


def test_no_repair_without_remaining_verification_slot(setup):
    dev = Developer()
    result = run(build(setup, QA(I), dev, r=1))
    assert result.status == 'review_limit' and dev.calls == 0
    assert result.repairs == 0 and result.review_attempts == 1


def test_no_test_repair_without_remaining_review_slot(setup):
    result = run(build(setup, QA(T), r=1, repairer=lambda *_: pytest.fail('must not repair')))
    assert result.status == 'review_limit' and result.test_repairs == 0


def test_last_review_can_pass(setup):
    result = run(build(setup, QA(None), r=1))
    assert result.status == 'passed' and result.review_attempts == 1


def test_mixed_defects_test_first(setup):
    result = run(build(setup, QA((I,T), I, None), i=1, t=1, r=3))
    assert result.status == 'passed' and result.repairs == 2 and result.test_repairs == 1


def test_interrupted_review_consumes_slot_and_does_not_reset(setup):
    with pytest.raises(KeyboardInterrupt):
        run(build(setup, QA(KeyboardInterrupt()), r=2))
    state = saved(setup)
    assert state['review_attempts'] == 1 and not state['rounds']
    result = run(build(setup, QA(None), r=2), state['run_id'])
    assert result.status == 'passed' and result.review_attempts == 2 and len(result.rounds) == 1


def test_interrupted_last_review_does_not_start_another(setup):
    with pytest.raises(KeyboardInterrupt):
        run(build(setup, QA(KeyboardInterrupt()), r=1))
    qa = QA()
    result = run(build(setup, qa, r=1), saved(setup)['run_id'])
    assert result.status == 'review_limit' and qa.calls == 0


def test_interrupted_implementation_attempt_remains_charged(setup):
    with pytest.raises(KeyboardInterrupt):
        run(build(setup, QA(I), Developer(KeyboardInterrupt()), i=1, r=4))
    state = saved(setup)
    result = run(build(setup, QA(T, None), i=1, r=4), state['run_id'])
    assert result.status == 'passed' and result.repairs == 2 and result.test_repairs == 1


def test_changed_split_limits_cannot_be_resumed(setup):
    with pytest.raises(KeyboardInterrupt):
        run(build(setup, QA(KeyboardInterrupt())))
    with pytest.raises(ValueError, match='settings'):
        run(build(setup, QA(None), i=4), saved(setup)['run_id'])


def test_old_checkpoint_without_new_fields_resumes_legacy(setup):
    manager, cp = setup
    def legacy(qa):
        return Supervisor(Developer(), qa, manager, max_repairs=1, checkpoint_manager=cp, test_repairer=repair)
    with pytest.raises(KeyboardInterrupt):
        run(legacy(QA(KeyboardInterrupt())))
    state = saved(setup)
    state.pop('review_attempts'); state.pop('budget_status'); cp.save(state)
    result = run(legacy(QA(I, T)), state['run_id'])
    assert result.status == 'repair_limit' and result.repairs == 1 and result.test_repairs == 0
    assert result.budget_status['repair_budget_mode'] == 'shared'
    assert not set(FIELDS) & saved(setup)['settings'].keys()


def test_finished_split_checkpoint_returns_same_result(setup):
    result = run(build(setup, QA(None)))
    qa = QA()
    assert run(build(setup, qa), saved(setup)['run_id']) == result
    assert qa.calls == 0


def parse(*args):
    p = argparse.ArgumentParser()
    p.add_argument('--max-repairs', type=int)
    add_arguments(p)
    return p.parse_args(args)


def test_yaml_defaults_and_override(tmp_path):
    p = tmp_path / 'supervisor.yaml'
    p.write_text('supervisor:\n  max_implementation_repairs: 3\n  max_test_repairs: 2\n  max_review_rounds: 6\n')
    args = parse('--max-test-repairs', '4')
    configure_new(args, p)
    assert (args.max_repairs, args.max_implementation_repairs, args.max_test_repairs, args.max_review_rounds) == (7,3,4,6)


def test_legacy_cli_and_resume_ignore_current_yaml(tmp_path):
    args = parse('--max-repairs','2')
    configure_new(args, tmp_path / 'absent')
    assert args.max_repairs == 2 and args.max_review_rounds is None
    args = parse()
    restore_arguments(args, {'max_repairs': 5, **RepairLimits(5,3,2,6).settings()})
    assert args.max_review_rounds == 6
    restore_arguments(args, {'max_repairs': 2})
    assert args.max_review_rounds is None


def test_invalid_or_mixed_config_rejected(tmp_path):
    with pytest.raises(ValueError, match='combine'):
        configure_new(parse('--max-repairs','2','--max-test-repairs','2'))
    p = tmp_path / 'supervisor.yaml'
    p.write_text('supervisor:\n  max_implementation_repairs: 3\n  max_test_repairs: true\n  max_review_rounds: 6\n')
    with pytest.raises(ValueError, match='max_test_repairs'):
        configure_new(parse(),p)
    p.write_text('supervisor:\n  max_implementation_repairs: 3\n  max_test_repairs: 2\n  max_review_rounds: 0\n')
    with pytest.raises(ValueError, match='max_review_rounds'):
        configure_new(parse(),p)


class Backend:
    def __init__(self): self.messages = []
    def generate(self, messages, tools=None):
        self.messages.append(messages)
        return SimpleNamespace(usage={'total_tokens': 90, 'completion_tokens': 9})


class Registry:
    def __init__(self): self.calls = []
    def register(self, tool): self.calls.append(tool)
    def execute_tool_call(self, call): return {'role':'tool','content':'unchanged'}


class Agent:
    def __init__(self, backend, tool_registry, config):
        self.backend, self.tool_registry, self.config = backend, tool_registry, config


def test_budget_injection_counts_and_phase_reset():
    context = BudgetContext()
    backend, registry = Backend(), Registry()
    config = dict(max_iterations=5, max_tool_calls=4, max_total_tokens=100, max_completion_tokens=20)
    agent = context.agent(Agent, backend=backend, tool_registry=registry, config=config)
    context.begin('review', {'review_rounds_remaining': 1})
    messages = [{'role':'user','content':'task'}, {'role':'assistant','tool_calls':[]}, {'role':'tool','content':'answer'}]
    original = copy.deepcopy(messages)
    agent.backend.generate(messages)
    assert messages == original and backend.messages[0][-1]['content'].startswith('answer\n\nFRAMEWORK_BUDGET')
    assert agent.tool_registry.execute_tool_call({})['content'] == 'unchanged'
    agent.tool_registry.register('a'); assert registry.calls == ['a']
    status = context.status(config)
    assert status['remaining'] == dict(iterations=4,tool_calls=3,total_tokens=10,completion_tokens=11)
    assert status['urgency'] == 'critical'
    context.begin('test_repair', {'test_repairs_remaining':0})
    assert context.status(config)['remaining']['total_tokens'] == 100
    assert context.status(config)['phase'] == 'test_repair'


def test_unknown_usage_not_falsely_reported_as_zero():
    ctx = BudgetContext(); ctx.begin('review', {})
    ctx.response(SimpleNamespace(usage={}))
    assert ctx.status({'max_total_tokens':100})['remaining']['total_tokens'] is None


def test_supervisor_context_contains_reserved_attempts(setup):
    class Recorder(BudgetContext):
        def __init__(self): super().__init__(); self.records=[]
        def begin(self,phase,status):
            super().begin(phase,status); self.records.append((phase,status))
    context = Recorder()
    result = run(build(setup, QA(I,T,None), i=1,t=1,r=3,context=context))
    assert result.status == 'passed'
    assert [p for p,_ in context.records] == ['review','implementation_repair','review','test_repair','review']
    assert context.records[1][1]['implementation_repairs_remaining'] == 0
    assert context.records[3][1]['test_repairs_remaining'] == 0
    assert context.records[-1][1]['review_rounds_remaining'] == 0


def test_installer_is_idempotent_and_preserves_research():
    root = Path(__file__).resolve().parents[1]
    launcher = (root/'run_supervisor.py').read_text()
    supervisor = (root/'orchestration/supervisor.py').read_text()
    assert 'with_research_tool(' in launcher
    assert 'budget_context.agent(' in launcher
    assert instrument_launcher(launcher) == launcher
    assert instrument_supervisor(supervisor) == supervisor
    with pytest.raises(ValueError):
        instrument_launcher('def main(): pass\n')


def test_initial_development_and_test_generation_have_separate_contexts(setup, tmp_path):
    import shutil
    if shutil.which('git') is None:
        pytest.skip('Git required')
    from orchestration.git_manager import GitManager
    manager, cp = setup
    git = GitManager(manager.developer_workspace, tmp_path/'versions', testing_workspace=manager.testing_workspace)
    context = BudgetContext()
    phases = []
    class Dev:
        def run(self, task):
            phases.append(context.phase)
            context.counts['iterations'] = 7
            (manager.developer_workspace/'stack/src/lib.rs').write_text('new feature')
    def gen(snapshot, task):
        phases.append(context.phase)
        assert context.counts['iterations'] == 0
        p = snapshot.path/'tests/independent_tests.rs'
        p.write_text(p.read_text()+'\n#[test] fn new_feature() {}\n')
    class Review(QA):
        def run_report(self, task):
            phases.append(context.phase)
            assert context.counts['iterations'] == 0
            return super().run_report(task)
    sup = Supervisor(Dev(), Review(None), manager, checkpoint_manager=cp,
                     git_manager=git, mode='development', test_generator=gen,
                     max_implementation_repairs=3, max_test_repairs=2,
                     max_review_rounds=6, budget_context=context)
    result = run(sup)
    assert result.status == 'passed' and phases == ['initial_development','test_generation','review']
    assert result.repairs == 0 and result.review_attempts == 1


def test_observability_wrappers_and_budget_events_coexist(tmp_path):
    from observability.run_logger import RunLogger
    from observability.instrumentation import ObservedBackend, ObservedToolRegistry
    logger = RunLogger()
    logger.bind(tmp_path,'review_running')
    context = BudgetContext(logger)
    context.begin('review', {'review_rounds_remaining': 2})
    backend = Backend()
    agent = context.agent(Agent, backend=ObservedBackend(backend, logger),
                          tool_registry=ObservedToolRegistry(Registry(), logger),
                          config={'max_total_tokens':100})
    messages = [{'role':'user','content':'private task content'}]
    agent.backend.generate(messages)
    agent.tool_registry.execute_tool_call({'function':{'name':'read_file'}})
    agent.backend.generate(messages)
    logger.close()
    data = (tmp_path/'events.jsonl').read_text()
    events = [json.loads(line) for line in data.splitlines()]
    statuses = [e['data'] for e in events if e['type']=='agent_budget_status']
    assert len(statuses) == 2 and statuses[1]['remaining']['total_tokens'] == 10
    assert statuses[1]['phase'] == 'review'
    assert any(e['type']=='model_response' for e in events)
    assert any(e['type']=='tool_result' for e in events)
    assert 'private task content' not in data
