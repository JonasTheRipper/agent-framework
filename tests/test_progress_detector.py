"""Progress policies and real budget/observability adapters; simulated model/tools."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from enable_progress_detector import instrument
from orchestration.progress_detector import ProgressConfig, ProgressDetector, ProgressStalledError
from orchestration.supervisor_budget import BudgetContext


def call(tool='edit_file', **args):
    return {'id': 'tool-id', 'type': 'function', 'function': {
        'name': tool, 'arguments': json.dumps(args)}}


def result(**data):
    return {'role': 'tool', 'tool_call_id': 'tool-id', 'content': json.dumps(data)}


def fail_edit():
    return result(returncode=1, stderr='Filesystem error: old_content must match exactly once.\n')


def cargo_error(ident='u6', line=265, project='crate', time=1):
    return call('cargo_check', project=project), result(returncode=101, stderr=(
        f'Checking {project}\nerror[E0425]: cannot find type `{ident}` in this scope\n'
        f'   --> src/lib.rs:{line}:54\n    |\nhelp: a builtin type with a similar name exists\n'
        f'error: could not compile `{project}` due to 1 previous error\nFinished in {time}s\n'))


def detector(**kwargs):
    d = ProgressDetector(ProgressConfig(**kwargs))
    d.reset('implementation_repair')
    return d


def same_edit(d):
    d.observe(call(path='crate/src/lib.rs', old_content='u6', new_content='u64'), fail_edit())


def test_exact_failure_warns_then_stops_before_next_inference():
    d = detector()
    for i in range(5):
        same_edit(d)
        notices = d.before_model()
        if i < 2:
            assert notices == []
        elif i == 2:
            assert any(n['kind'] == 'exact_failure' and n['observations'] == 3 for n in notices)
    same_edit(d)
    with pytest.raises(ProgressStalledError, match='exact_failure'):
        d.before_model()


def test_batch_cannot_stop_before_first_warning():
    d = detector()
    for _ in range(6):
        same_edit(d)
    assert d.before_model()
    assert d.before_model() == []
    same_edit(d)
    with pytest.raises(ProgressStalledError):
        d.before_model()


def test_variants_of_failed_edits_warn_but_do_not_stop():
    d = detector()
    for i in range(8):
        d.observe(call(path='crate/src/lib.rs', old_content=f'typo{i}', new_content='u64'), fail_edit())
        notices = d.before_model()
        if i == 2:
            assert [n['kind'] for n in notices] == ['edit_failure']
            assert notices[0]['stop_after'] is None


def test_successful_edit_clears_failed_edit_history():
    d = detector()
    for _ in range(5):
        same_edit(d)
        d.before_model()
    d.observe(call(path='crate/src/lib.rs', old_content='u6', new_content='u64'), result(returncode=0))
    assert d.before_model() == []
    same_edit(d)
    assert d.before_model() == []


def test_compiler_diagnostic_survives_edits_and_build_timing_changes():
    d = detector()
    for i in range(5):
        d.observe(*cargo_error(time=i))
        notices = d.before_model()
        if i == 2:
            assert any(n['kind'] == 'compiler_diagnostic' for n in notices)
        d.observe(call('write_file', path='crate/src/lib.rs', content=f'fn f{i}() {{}}'), result(returncode=0))
    d.observe(*cargo_error(time=5))
    with pytest.raises(ProgressStalledError, match='compiler_diagnostic'):
        d.before_model()


def test_changing_typo_same_location_warns_only():
    d = detector()
    for i in range(8):
        d.observe(*cargo_error(ident=f'u{i}', time=i))
        notices = d.before_model()
        if i == 2:
            assert [n['kind'] for n in notices] == ['compiler_hotspot']
            assert notices[0]['stop_after'] is None


def test_changing_source_location_is_not_same_diagnostic():
    d = detector()
    for i in range(8):
        d.observe(*cargo_error(line=100+i, time=i))
        assert d.before_model() == []


def test_project_scope_and_successful_cargo_reset():
    d = detector()
    for project in ('a', 'b', 'c'):
        for i in range(2):
            d.observe(*cargo_error(project=project, time=i))
            assert d.before_model() == []
    d.observe(call('cargo_check', project='a'), result(returncode=0))
    d.observe(*cargo_error(project='a', time=3))
    assert d.before_model() == []
    for i in range(2):
        d.observe(*cargo_error(project='a', time=i+4))
        notices = d.before_model()
    assert any(n['kind'] == 'compiler_diagnostic' for n in notices)


def test_reads_are_warning_only_and_successful_write_invalidates_them():
    d = detector()
    c = call('read_file', path='crate/src/lib.rs')
    r = result(returncode=0, stdout='unchanged private source')
    for i in range(8):
        d.observe(c, r)
        notices = d.before_model()
        if i == 2:
            assert notices[0]['kind'] == 'unchanged_read'
            assert notices[0]['stop_after'] is None
    d.observe(call('write_file', path='crate/src/lib.rs', content='new'), result(returncode=0))
    d.observe(c, r)
    assert d.before_model() == []


def test_line_noops_ignore_revisions_and_changed_edit_resets():
    d = detector()
    for i in range(8):
        d.observe(call('replace_lines', path='crate/src/lib.rs', start_line=2, end_line=2,
                       new_content='same', revision=i+1), result(accepted=True, changed=False))
        notices = d.before_model()
        if i == 2:
            assert [n['kind'] for n in notices] == ['unchanged_edit']
    d.observe(call('replace_lines', path='crate/src/lib.rs', start_line=2, end_line=2,
                   new_content='new', revision=9), result(accepted=True, changed=True))
    assert d.before_model() == []


def test_failing_test_names_warn_not_stop_when_assertion_changes():
    d = detector()
    for i in range(8):
        d.observe(call('cargo_test', project='crate'), result(returncode=101,
                  stdout=f'test check ... FAILED\nleft: {i}\nright: 10\n',
                  stderr='error: test failed, to rerun pass `--test t`\n'))
        notices = d.before_model()
        if i == 2:
            assert [n['kind'] for n in notices] == ['test_failure']


def test_unknown_results_and_report_or_research_tools_are_ignored():
    d = detector()
    for i in range(8):
        d.observe(call('request_research', question='public question'), result(accepted=False))
        d.observe(call('submit_test_report', project='crate'), result(accepted=False))
        d.observe(call('edit_file', path='crate/src/lib.rs'), {'content': 'invalid json'})
        d.observe(call('read_file', path='crate/src/lib.rs'), result(some='unknown'))
        d.observe({'function':{'name':'edit_file', 'arguments':'bad json'}}, fail_edit())
        assert d.before_model() == []
    assert not d.tracks


def test_window_expires_and_phase_reset_clears_counters():
    d = detector(warn_after=2, stop_after=3, window=4)
    same_edit(d)
    for _ in range(4):
        d.observe(call('request_research'), result(accepted=True))
    same_edit(d)
    assert d.before_model() == []
    same_edit(d)
    assert d.before_model()
    d.reset('review')
    same_edit(d)
    assert d.before_model() == []


def test_disabled_and_warn_only_modes():
    d = detector(enabled=False)
    for _ in range(8):
        same_edit(d)
        assert d.before_model() == []
    d = detector(stop_after=None)
    for _ in range(8):
        same_edit(d)
        d.before_model()


@pytest.mark.parametrize('kwargs', [dict(enabled='false'), dict(warn_after=1),
    dict(stop_after=3), dict(window=2), dict(stop_after=25), dict(window=201),
    dict(stop_after=True)])
def test_invalid_config(kwargs):
    with pytest.raises(ValueError):
        ProgressConfig(**kwargs)


def test_yaml_config_and_unknown_key(tmp_path):
    p = tmp_path/'progress.yaml'
    assert ProgressConfig.load(p) == ProgressConfig()
    p.write_text('progress:\n  warn_after: 2\n  stop_after: null\n  window: 12\n')
    assert ProgressConfig.load(p) == ProgressConfig(warn_after=2, stop_after=None, window=12)
    p.write_text('progress:\n  warn_afr: 2\n')
    with pytest.raises(ValueError, match='Unknown'):
        ProgressConfig.load(p)


class Agent:
    def __init__(self, backend, tool_registry, config):
        self.backend, self.tool_registry = backend, tool_registry


class Backend:
    def __init__(self):
        self.messages = []
    def generate(self, messages, tools=None):
        self.messages.append(copy.deepcopy(messages))
        return SimpleNamespace(usage={'total_tokens':10, 'completion_tokens':2},
                               finish_reason='tool_calls', timings={})


class Registry:
    def __init__(self):
        self.calls = []
    def execute_tool_call(self, c):
        self.calls.append(c)
        return fail_edit()
    def get_schemas(self):
        return [{'type':'function','function':{'name':'edit_file'}}]


def test_real_budget_wrappers_observability_no_extra_calls_and_no_leak(tmp_path):
    from observability.run_logger import RunLogger
    from observability.instrumentation import ObservedBackend, ObservedToolRegistry
    logger = RunLogger()
    logger.bind(tmp_path,'implementation_repair_running')
    ctx = BudgetContext(logger)
    ctx.begin('implementation_repair', {'implementation_repairs_remaining':1})
    raw_backend, raw_registry = Backend(), Registry()
    agent = ctx.agent(Agent, backend=ObservedBackend(raw_backend, logger),
                      tool_registry=ObservedToolRegistry(raw_registry, logger),
                      config={'max_iterations':30,'max_tool_calls':60,'max_total_tokens':1000})
    messages = [{'role':'user','content':'private task secret'}, {'role':'tool','content':'private tool output'}]
    orig = copy.deepcopy(messages)
    c = call(path='private/path.rs', old_content='private source', new_content='u64')
    for i in range(5):
        assert agent.tool_registry.execute_tool_call(c) == fail_edit()
        agent.backend.generate(messages, tools=agent.tool_registry.get_schemas())
    assert messages == orig
    assert len(raw_backend.messages) == 5
    assert 'progress_warnings' in raw_backend.messages[2][-1]['content']
    assert 'implementation_repairs_remaining' in raw_backend.messages[2][-1]['content']
    agent.tool_registry.execute_tool_call(c)
    with pytest.raises(ProgressStalledError):
        agent.backend.generate(messages)
    assert len(raw_backend.messages) == 5 and len(raw_registry.calls) == 6
    assert ctx.counts['iterations'] == 5 and ctx.counts['tool_calls'] == 6
    ctx.begin('review', {})
    agent.backend.generate(messages)
    assert len(raw_backend.messages) == 6
    assert 'progress_warnings' not in raw_backend.messages[-1][-1]['content']
    logger.close()
    log = (tmp_path/'events.jsonl').read_text()
    for private in ('private task secret','private tool output','private/path.rs','private source', 'old_content must match'):
        assert private not in log
    assert 'agent_progress_warning' in log and 'agent_progress_stop' in log
    assert 'agent_budget_status' in log


def test_installer_is_idempotent_and_rejects_unexpected_source():
    path = Path(__file__).resolve().parents[1]/'orchestration/supervisor_budget.py'
    installed = path.read_text()
    assert instrument(installed) == installed
    with pytest.raises(ValueError):
        instrument('class BudgetContext: pass\n')
    with pytest.raises(ValueError):
        instrument(installed.replace('self.progress.reset(phase)', 'pass'))


def test_supervisor_pauses_and_resume_spends_new_review_slot(tmp_path, monkeypatch):
    from orchestration.checkpoint_manager import CheckpointManager
    from orchestration.supervisor import Supervisor
    from orchestration.workspace_manager import WorkspaceManager
    from reports.test_report import CargoTestRun, TestReport
    dev, testing = tmp_path/'dev', tmp_path/'testing'
    dev.mkdir(); testing.mkdir()
    monkeypatch.setattr(Path, 'is_mount', lambda p: p in (dev, testing))
    (dev/'crate'/'src').mkdir(parents=True)
    (dev/'crate'/'Cargo.toml').write_text('[package]\nname="crate"\nversion="0.1.0"\n')
    (dev/'crate'/'src'/'lib.rs').write_text('pub fn example() {}\n')
    cp = CheckpointManager(tmp_path/'runs')
    ctx = BudgetContext()
    raw_backend, raw_registry = Backend(), Registry()
    agent = ctx.agent(Agent, backend=raw_backend, tool_registry=raw_registry,
                      config={'max_iterations':30,'max_tool_calls':60})

    class Tester:
        calls = 0
        def run_report(self, task):
            self.calls += 1
            project = task.split('directory ', 1)[1].split('. ', 1)[0]
            if self.calls == 1:
                for _ in range(6):
                    agent.tool_registry.execute_tool_call(call('read_file', path=project+'/src/lib.rs'))
                    agent.backend.generate([{'role':'user','content':'review task'}])
                pytest.fail('A repeated failure must not return success')
            assert ctx.progress.tracks == {}
            return TestReport(project=project, summary='complete', test_runs=(CargoTestRun(
                status='passed', returncode=0, passed=2, failed=0, ignored=0,
                timed_out=False, output_limit_exceeded=False, error_output=''),), findings=())

    tester = Tester()
    sup = Supervisor(None, tester, WorkspaceManager(dev, testing), checkpoint_manager=cp,
                     max_implementation_repairs=1, max_test_repairs=1, max_review_rounds=3,
                     budget_context=ctx)
    first = sup.run('crate', None, 'review task')
    assert first.status == 'inconclusive' and 'Progress stalled' in first.reason
    run_id = next(p.name for p in cp.root.iterdir() if p.is_dir())
    saved = cp.load(run_id)
    assert saved['phase'] == 'paused' and saved['review_attempts'] == 1
    assert saved['rounds'] == []
    resumed = sup.run('crate', None, 'review task', resume_id=run_id)
    assert resumed.status == 'passed' and resumed.review_attempts == 2
    assert cp.load(run_id)['phase'] == 'finished'
