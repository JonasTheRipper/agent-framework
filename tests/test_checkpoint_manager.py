"""Checkpoint persistence and restart tests; no Qwen or Podman needed."""
import json
from pathlib import Path

import pytest

from orchestration.checkpoint_manager import CheckpointManager
from orchestration.supervisor import Supervisor
from orchestration.workspace_manager import WorkspaceManager
from reports.test_report import CargoTestRun, Finding, TestReport as Report


@pytest.fixture
def manager(tmp_path, monkeypatch):
    dev, test = tmp_path / 'dev', tmp_path / 'test'
    dev.mkdir()
    test.mkdir()
    monkeypatch.setattr(Path, 'is_mount', lambda self: self in (dev, test))
    (dev / 'stack/src').mkdir(parents=True)
    (dev / 'stack/Cargo.toml').write_text('[package]\nname="stack"\nversion="0.1.0"')
    (dev / 'stack/src/lib.rs').write_text('original')
    (test / 'seed/tests').mkdir(parents=True)
    (test / 'seed/tests/independent_tests.rs').write_text('original test')
    return WorkspaceManager(dev, test)


def make_report(project, category=None):
    failed = category is not None
    run = CargoTestRun(status='failed' if failed else 'passed',
                       returncode=101 if failed else 0,
                       passed=36 if failed else 37, failed=int(failed), ignored=0,
                       timed_out=False, output_limit_exceeded=False, error_output='')
    findings = (Finding(title='Failure', severity='medium', description='defect',
                        evidence='test output', recommendation='fix', verified=True,
                        category=category),) if failed else ()
    return Report(project=project, summary='review', test_runs=(run,), findings=findings)


class FakeQA:
    def __init__(self, *outcomes):
        self.outcomes = iter(outcomes)
        self.calls = []

    def run_report(self, task):
        project = task.split('directory ', 1)[1].split('. ', 1)[0]
        self.calls.append(project)
        outcome = next(self.outcomes)
        if isinstance(outcome, BaseException):
            raise outcome
        return make_report(project, outcome)


class Developer:
    def __init__(self, error=None):
        self.calls = []
        self.error = error

    def run(self, task):
        self.calls.append(task)
        if self.error:
            raise self.error


def run_id(checkpoints):
    return next(p.name for p in checkpoints.root.iterdir() if p.is_dir())


def build(checkpoints, manager, tester, developer=None, repair=None, limit=2):
    return Supervisor(developer or Developer(), tester, manager, max_repairs=limit,
                      min_tests=37, test_repairer=repair, checkpoint_manager=checkpoints)


def start(sup, resume_id=None):
    return sup.run('stack', 'seed', 'verify', resume_id=resume_id)


def test_create_load_and_atomic_update(tmp_path):
    cp = CheckpointManager(tmp_path / 'runs')
    state = cp.create({'previous_review': 'seed'}, 'test')
    assert cp.load(state['run_id']) == state
    state['phase'] = 'review_running'
    cp.save(state)
    assert cp.load(state['run_id'])['phase'] == 'review_running'
    assert not list((cp.root / state['run_id']).glob('.checkpoint-*'))


def test_invalid_run_id(tmp_path):
    cp = CheckpointManager(tmp_path / 'runs')
    with pytest.raises(ValueError):
        cp.load('../escape')


def test_failed_save_keeps_previous_checkpoint(tmp_path, monkeypatch):
    cp = CheckpointManager(tmp_path / 'runs')
    state = cp.create({'previous_review': 'seed'}, 'test')
    before = cp.load(state['run_id'])
    def fail(*args):
        raise OSError('simulated replace failure')
    monkeypatch.setattr('orchestration.checkpoint_manager.os.replace', fail)
    state['phase'] = 'review_running'
    with pytest.raises(OSError):
        cp.save(state)
    assert cp.load(state['run_id']) == before


def test_exclusive_lock(tmp_path):
    cp = CheckpointManager(tmp_path / 'runs')
    with cp.exclusive():
        with pytest.raises(RuntimeError, match='Another supervisor'):
            with cp.exclusive():
                pass


def test_completed_run_is_not_replayed(tmp_path, manager):
    cp = CheckpointManager(tmp_path / 'runs')
    result = start(build(cp, manager, FakeQA(None)))
    assert result.status == 'passed'
    tester = FakeQA()
    resumed = start(build(cp, manager, tester), run_id(cp))
    assert resumed == result
    assert not tester.calls


def test_interrupted_review_restarts_fresh(tmp_path, manager):
    cp = CheckpointManager(tmp_path / 'runs')
    tester = FakeQA(KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        start(build(cp, manager, tester))
    key = run_id(cp)
    assert cp.load(key)['phase'] == 'review_running'
    new = FakeQA(None)
    result = start(build(cp, manager, new), key)
    assert result.status == 'passed' and result.repairs == 0
    assert new.calls[0] != tester.calls[0]


def test_interrupted_developer_attempt_is_counted(tmp_path, manager):
    cp = CheckpointManager(tmp_path / 'runs')
    with pytest.raises(KeyboardInterrupt):
        start(build(cp, manager, FakeQA('implementation_defect'), Developer(KeyboardInterrupt())))
    key = run_id(cp)
    state = cp.load(key)
    assert state['phase'] == 'implementation_repair_running' and state['repairs'] == 1
    dev = Developer()
    result = start(build(cp, manager, FakeQA(None), dev), key)
    assert result.status == 'passed' and result.repairs == 1
    assert len(result.rounds) == 2 and not dev.calls


def test_interrupted_test_candidate_is_not_promoted(tmp_path, manager):
    cp = CheckpointManager(tmp_path / 'runs')
    def repair(snapshot, task):
        (snapshot.path / 'tests/independent_tests.rs').write_text('partial change')
        raise KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        start(build(cp, manager, FakeQA('test_defect'), repair=repair))
    key = run_id(cp)
    state = cp.load(key)
    assert state['phase'] == 'test_repair_running'
    assert state['review_seed'] == 'seed' and state['test_repairs'] == 1
    result = start(build(cp, manager, FakeQA(None)), key)
    assert (result.rounds[-1].snapshot.path / 'tests/independent_tests.rs').read_text() == 'original test'
    assert result.test_repairs == 1


def test_completed_test_repair_survives_interrupted_review(tmp_path, manager):
    cp = CheckpointManager(tmp_path / 'runs')
    def repair(snapshot, task):
        (snapshot.path / 'tests/independent_tests.rs').write_text('fixed test')
    with pytest.raises(KeyboardInterrupt):
        start(build(cp, manager, FakeQA('test_defect', KeyboardInterrupt()), repair=repair))
    key = run_id(cp)
    state = cp.load(key)
    assert state['review_seed'] == state['test_candidate']
    result = start(build(cp, manager, FakeQA(None)), key)
    assert (result.rounds[-1].snapshot.path / 'tests/independent_tests.rs').read_text() == 'fixed test'
    assert result.repairs == 1


def test_runtime_error_can_be_resumed(tmp_path, manager):
    cp = CheckpointManager(tmp_path / 'runs')
    result = start(build(cp, manager, FakeQA(RuntimeError('Token budget reached'))))
    key = run_id(cp)
    assert result.status == 'inconclusive' and cp.load(key)['phase'] == 'paused'
    assert start(build(cp, manager, FakeQA(None)), key).status == 'passed'


def test_resume_preserves_repair_limit(tmp_path, manager):
    cp = CheckpointManager(tmp_path / 'runs')
    start(build(cp, manager, FakeQA('implementation_defect'), Developer(RuntimeError('budget')), limit=1))
    dev = Developer()
    result = start(build(cp, manager, FakeQA('implementation_defect'), dev, limit=1), run_id(cp))
    assert result.status == 'repair_limit' and not dev.calls


def test_changed_settings_are_rejected(tmp_path, manager):
    cp = CheckpointManager(tmp_path / 'runs')
    start(build(cp, manager, FakeQA(None)))
    with pytest.raises(ValueError, match='settings'):
        start(build(cp, manager, FakeQA(), limit=3), run_id(cp))
