"""Development mode with real Git and simulated agents."""
from pathlib import Path
import shutil

import pytest
from orchestration.supervisor import Supervisor
from orchestration.review_seed import latest_review_seed
from orchestration.workspace_manager import WorkspaceManager
from orchestration.checkpoint_manager import CheckpointManager
from orchestration.git_manager import GitManager
from reports.test_report import CargoTestRun, Finding, TestReport as Report

pytestmark = pytest.mark.skipif(shutil.which('git') is None, reason='Git required')


@pytest.fixture
def setup(tmp_path, monkeypatch):
    dev, test = tmp_path / 'dev', tmp_path / 'test'
    dev.mkdir(); test.mkdir()
    monkeypatch.setattr(Path, 'is_mount', lambda path: path in (dev, test))
    return WorkspaceManager(dev, test), GitManager(dev, tmp_path / 'versions', testing_workspace=test), CheckpointManager(tmp_path / 'runs')


def make_crate(manager):
    root = manager.developer_workspace / 'stack'
    (root / 'src').mkdir(parents=True, exist_ok=True)
    (root / 'Cargo.toml').write_text('[package]\nname="stack"\nversion="0.1.0"\n')
    (root / 'src/lib.rs').write_text('implementation')


def make_seed(manager):
    path = manager.testing_workspace / 'seed/tests'
    path.mkdir(parents=True)
    (path / 'independent_tests.rs').write_text('#[test] fn old() {}\n')


class Developer:
    def __init__(self, action=lambda: None):
        self.action = action
        self.tasks = []

    def run(self, task):
        self.tasks.append(task)
        self.action()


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
        passed, failed, categories = outcome
        run = CargoTestRun(status='failed' if failed else 'passed',
                           returncode=101 if failed else 0, passed=passed, failed=failed,
                           ignored=0, timed_out=False, output_limit_exceeded=False, error_output='')
        return Report(project=project, summary='review', test_runs=(run,), findings=tuple(
            Finding(title='Defect', severity='high', description='defect', evidence='source',
                    recommendation='repair', verified=True, category=c) for c in categories))


PASS = (2, 0, [])


def generate(snapshot, task):
    path = snapshot.path / 'tests/independent_tests.rs'
    path.parent.mkdir(exist_ok=True)
    with path.open('a') as file:
        file.write('\n#[test] fn feature() {}\n')


def build(setup, dev, qa, generator=generate, repair=None, mode='development'):
    manager, git, cp = setup
    return Supervisor(dev, qa, manager, min_tests=1, max_repairs=2,
                      checkpoint_manager=cp, git_manager=git, mode=mode,
                      test_generator=generator, test_repairer=repair)


def saved(setup):
    cp = setup[-1]
    return cp.load(next(p.name for p in cp.root.iterdir() if p.is_dir()))


def test_new_project_initial_development_then_tests(setup):
    dev = Developer(lambda: make_crate(setup[0]))
    qa = QA(PASS)
    result = build(setup, dev, qa).run('stack', None, 'new feature')
    assert result.status == 'passed' and result.repairs == 0
    assert len(dev.tasks) == qa.calls == 1
    assert 'new feature' in dev.tasks[0]
    assert saved(setup)['settings']['mode'] == 'development'
    assert saved(setup)['generation_done']
    assert 'feature' in (result.rounds[-1].snapshot.path / 'tests/independent_tests.rs').read_text()
    assert len(setup[1].history('stack').splitlines()) == 1


def test_existing_project_retains_old_tests(setup):
    make_crate(setup[0]); make_seed(setup[0])
    root = setup[0].developer_workspace / 'stack/src/lib.rs'
    dev = Developer(lambda: root.write_text('feature implementation'))
    result = build(setup, dev, QA(PASS)).run('stack', 'seed', 'extend')
    assert result.status == 'passed'
    text = (result.rounds[-1].snapshot.path / 'tests/independent_tests.rs').read_text()
    assert 'fn old()' in text and 'fn feature()' in text
    assert len(setup[1].history('stack').splitlines()) == 2
    assert latest_review_seed(setup[-1], setup[0], 'stack') == result.rounds[-1].snapshot.project


def test_generation_cannot_replace_existing_tests(setup):
    make_crate(setup[0]); make_seed(setup[0])
    def overwrite(snapshot, task):
        (snapshot.path / 'tests/independent_tests.rs').write_text('#[test] fn replacement() {}')
    qa = QA()
    result = build(setup, Developer(), qa, overwrite).run('stack', 'seed', 'extend')
    assert result.status == 'needs_review' and qa.calls == 0
    assert saved(setup)['review_seed'] == 'seed'


def test_generation_must_add_test(setup):
    make_crate(setup[0]); make_seed(setup[0])
    result = build(setup, Developer(), QA(), lambda *_: None).run('stack', 'seed', 'extend')
    assert result.status == 'needs_review'
    assert not saved(setup)['generation_done']


def test_interrupted_initial_development_resumes(setup):
    def interrupt():
        make_crate(setup[0]); raise KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        build(setup, Developer(interrupt), QA()).run('stack', None, 'extend')
    state = saved(setup)
    assert state['phase'] == 'development_running'
    dev = Developer()
    result = build(setup, dev, QA(PASS)).run('stack', None, 'extend', resume_id=state['run_id'])
    assert result.status == 'passed' and len(dev.tasks) == 1


def test_interrupted_generation_does_not_repeat_development(setup):
    make_crate(setup[0]); make_seed(setup[0])
    def interrupt(snapshot, task):
        generate(snapshot, task); raise KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        build(setup, Developer(), QA(), interrupt).run('stack', 'seed', 'extend')
    state = saved(setup)
    assert state['phase'] == 'test_generation_running' and state['development_done']
    dev = Developer()
    result = build(setup, dev, QA(PASS)).run('stack', 'seed', 'extend', resume_id=state['run_id'])
    assert result.status == 'passed' and not dev.tasks
    assert (result.rounds[-1].snapshot.path / 'tests/independent_tests.rs').read_text().count('fn feature()') == 1


def test_mixed_defects_repair_tests_first(setup):
    make_crate(setup[0]); make_seed(setup[0])
    events = []
    def repair(snapshot, task):
        events.append('test')
        (snapshot.path / 'tests/independent_tests.rs').write_text('corrected')
    def implementation():
        events.append('implementation')
        (setup[0].developer_workspace / 'stack/src/lib.rs').write_text('fixed')
    qa = QA((1, 1, ['implementation_defect', 'test_defect']), (1, 1, ['implementation_defect']), PASS)
    result = build(setup, Developer(implementation), qa, repair=repair, mode='maintenance').run('stack', 'seed', 'verify')
    assert result.status == 'passed' and result.repairs == 2
    assert events == ['test', 'implementation']


def test_passing_tests_with_missing_feature_do_not_finish(setup):
    make_crate(setup[0]); make_seed(setup[0])
    source = setup[0].developer_workspace / 'stack/src/lib.rs'
    def change():
        source.write_text(source.read_text() + ' next')
    result = build(setup, Developer(change), QA((2, 0, ['implementation_defect']), PASS)).run('stack', 'seed', 'extend')
    assert result.status == 'passed' and result.repairs == 1


def test_seed_tampering_is_rejected(setup):
    make_crate(setup[0]); make_seed(setup[0])
    result = build(setup, Developer(), QA(PASS)).run('stack', 'seed', 'extend')
    (result.rounds[-1].snapshot.path / 'tests/independent_tests.rs').write_text('changed')
    with pytest.raises(ValueError, match='changed'):
        latest_review_seed(setup[-1], setup[0], 'stack')
