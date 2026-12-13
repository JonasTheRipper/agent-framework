"""Real Git plus simulated agents: no model or Podman needed."""
from pathlib import Path
import shutil

import pytest
from orchestration.checkpoint_manager import CheckpointManager
from orchestration.git_manager import GitManager
from orchestration.supervisor import Supervisor
from orchestration.workspace_manager import WorkspaceManager
from reports.test_report import CargoTestRun, Finding, TestReport as Report

pytestmark = pytest.mark.skipif(shutil.which('git') is None, reason='Git required')


@pytest.fixture
def setup(tmp_path, monkeypatch):
    dev, test = tmp_path / 'dev', tmp_path / 'test'
    dev.mkdir(); test.mkdir()
    original = Path.is_mount
    monkeypatch.setattr(Path, 'is_mount', lambda p: p in (dev, test) or original(p))
    source = dev / 'stack/src/lib.rs'
    source.parent.mkdir(parents=True)
    source.write_text('original')
    (dev / 'stack/Cargo.toml').write_text('[package]\nname="stack"\nversion="0.1.0"\n')
    (test / 'seed/tests').mkdir(parents=True)
    (test / 'seed/tests/independent_tests.rs').write_text('independent test')
    workspace = WorkspaceManager(dev, test)
    git = GitManager(dev, tmp_path / 'versions', testing_workspace=test)
    checkpoints = CheckpointManager(tmp_path / 'runs')
    return source, workspace, git, checkpoints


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
        passed, failed, category = outcome
        status = 'failed' if failed else 'passed'
        run = CargoTestRun(status=status, returncode=101 if failed else 0,
                           passed=passed, failed=failed, ignored=0,
                           timed_out=False, output_limit_exceeded=False, error_output='')
        findings = (Finding(title='Failure', severity='medium', description='defect',
                            evidence='test output', recommendation='fix', verified=True,
                            category=category),) if failed else ()
        return Report(project=project, summary='review', test_runs=(run,), findings=findings)


class Developer:
    def __init__(self, change=lambda: None):
        self.change = change
        self.calls = 0

    def run(self, task):
        self.calls += 1
        self.change()


def run(setup, tester, developer=None, *, rollback=False, resume=None, repair=None, limit=2):
    _, workspace, git, cp = setup
    sup = Supervisor(developer or Developer(), tester, workspace,
                     max_repairs=limit, min_tests=37, test_repairer=repair,
                     checkpoint_manager=cp, git_manager=git, auto_rollback=rollback)
    return sup.run('stack', 'seed', 'verify', resume_id=resume)


def state(setup):
    cp = setup[-1]
    return cp.load(next(p.name for p in cp.root.iterdir() if p.is_dir()))


FAIL = (36, 1, 'implementation_defect')
WORSE = (35, 2, 'implementation_defect')
PASS = (37, 0, None)


def test_first_review_records_commit(setup):
    result = run(setup, QA(PASS))
    assert result.status == 'passed'
    assert len(setup[2].history('stack').splitlines()) == 1
    assert any(e['event'] == 'review' for e in result.git_events)
    assert state(setup)['git_events'] == list(result.git_events)


def test_implementation_no_change_stops(setup):
    qa = QA(FAIL)
    dev = Developer()
    result = run(setup, qa, dev)
    assert result.status == 'needs_review' and 'no tracked change' in result.reason
    assert qa.calls == dev.calls == 1
    assert len(setup[2].history('stack').splitlines()) == 1


def test_successful_repair_records_two_versions(setup):
    result = run(setup, QA(FAIL, PASS), Developer(lambda: setup[0].write_text('fixed')))
    assert result.status == 'passed' and result.repairs == 1
    assert len(setup[2].history('stack').splitlines()) == 2
    assert setup[0].read_text() == 'fixed'
    assert state(setup)['pending_git'] is None


def test_regression_rolls_back_only_when_enabled(setup):
    result = run(setup, QA(FAIL, WORSE), Developer(lambda: setup[0].write_text('worse')), rollback=True)
    assert result.status == 'needs_review' and 'restored' in result.reason
    assert setup[0].read_text() == 'original'
    event = next(e for e in result.git_events if e['event'] == 'rollback')
    assert (Path(event['backup_path']) / 'src/lib.rs').read_text() == 'worse'
    assert event['restored_commit'] != event['rejected_commit']
    assert len(setup[2].history('stack').splitlines()) == 3


def test_regression_without_opt_in_keeps_candidate(setup):
    result = run(setup, QA(FAIL, WORSE), Developer(lambda: setup[0].write_text('worse')))
    assert result.status == 'needs_review' and 'disabled' in result.reason
    assert setup[0].read_text() == 'worse'
    assert not any(e['event'] == 'rollback' for e in result.git_events)


def test_incomparable_test_counts_no_rollback(setup):
    result = run(setup, QA(FAIL, (34, 2, 'implementation_defect')),
                 Developer(lambda: setup[0].write_text('candidate')), rollback=True, limit=1)
    assert result.status == 'repair_limit'
    assert setup[0].read_text() == 'candidate'


def test_changed_external_test_inputs_no_rollback(setup):
    def change():
        setup[0].write_text('candidate')
        path = setup[0].parent.parent / 'tests/new.rs'
        path.parent.mkdir()
        path.write_text('new test')
    result = run(setup, QA(FAIL, WORSE), Developer(change), rollback=True, limit=1)
    assert result.status == 'repair_limit'
    assert setup[0].read_text() == 'candidate'


def test_interrupted_repair_is_captured_and_retested(setup):
    def change():
        setup[0].write_text('partial')
        raise KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        run(setup, QA(FAIL), Developer(change), rollback=True)
    old = state(setup)
    assert old['pending_git']['after'] is None
    result = run(setup, QA(PASS), rollback=True, resume=old['run_id'])
    assert result.status == 'passed' and result.repairs == 1
    assert len(setup[2].history('stack').splitlines()) == 2
    assert setup[0].read_text() == 'partial'


def test_test_repair_does_not_change_developer_history(setup):
    def repair(snapshot, task):
        (snapshot.path / 'tests/independent_tests.rs').write_text('corrected test')
    result = run(setup, QA((36, 1, 'test_defect'), PASS), repair=repair)
    assert result.status == 'passed' and result.test_repairs == 1
    assert len(setup[2].history('stack').splitlines()) == 1
    assert setup[0].read_text() == 'original'


def test_interrupted_rollback_not_replayed(setup, monkeypatch):
    def interrupt(*args):
        raise KeyboardInterrupt()
    monkeypatch.setattr(setup[2], 'restore', interrupt)
    with pytest.raises(KeyboardInterrupt):
        run(setup, QA(FAIL, WORSE), Developer(lambda: setup[0].write_text('worse')), rollback=True)
    saved = state(setup)
    assert saved['pending_git']['rollback_started'] is True
    result = run(setup, QA(), rollback=True, resume=saved['run_id'])
    assert result.status == 'needs_review' and 'Interrupted rollback' in result.reason
    assert setup[0].read_text() == 'worse'


def test_legacy_checkpoint_still_resumes_without_git(setup):
    _, workspace, _, cp = setup
    legacy = Supervisor(Developer(), QA(PASS), workspace, min_tests=37, checkpoint_manager=cp)
    initial = legacy.run('stack', 'seed', 'verify')
    again = Supervisor(Developer(), QA(), workspace, min_tests=37, checkpoint_manager=cp)
    assert again.run('stack', 'seed', 'verify', resume_id=state(setup)['run_id']) == initial
