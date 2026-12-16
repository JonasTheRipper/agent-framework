import copy
from concurrent.futures import ThreadPoolExecutor
import json
from uuid import uuid4
import pytest
from agents.planning_agent import PlanningLimits
from orchestration.task_plan import PlanLimits, TaskPlan
from orchestration.task_scheduler import TaskStateError
from orchestration.task_state import TaskStateStore, digest
from run_planning import task_digest
import run_task_scheduler

LIMITS = (PlanLimits(), PlanningLimits())


def proposal():
    tasks = []
    for i, deps, kind in [(1, [], 'research'), (2, ['T1'], 'implementation'),
                          (3, ['T1'], 'implementation'), (4, ['T2','T3'], 'integration')]:
        tasks.append(dict(id=f'T{i}', title=f'Task {i}', kind=kind, objective='Do work',
                          dependencies=deps, file_hints=[], acceptance_criteria=['Verified'], completion_tokens=4000))
    p = TaskPlan.from_dict('scheduling', {'summary':'Task plan','tasks':tasks}, LIMITS[0])
    return dict(schema_version=1, plan_id=uuid4().hex, project=p.project, original_task='Build a library',
                original_task_sha256=task_digest('Build a library'), status='proposed', plan=p.to_dict(),
                topological_order=list(p.topological_order()), planned_completion_tokens=p.planned_completion_tokens)


@pytest.fixture
def store(tmp_path):
    s = TaskStateStore(tmp_path/'state.json')
    s.initialize(proposal(), LIMITS)
    return s


def state(s): return s.inspect()[1]


def args(e): return {k:e[k] for k in ('task_id','attempt_id')}


def evidence():
    return dict(summary='Host attested result', verification_ref='fixture:review',
                criteria=[dict(criterion='Verified', passed=True, evidence='fixture evidence')], artifact_refs=['fixture:commit'])


def finish(s, e):
    s.transition('verify', **args(e))
    s.transition('complete', **args(e), result=evidence())


def test_init_and_dag(store):
    assert [t.status for t in state(store).snapshot()] == ['ready','pending','pending','pending']
    for task in ['T1','T2','T3','T4']:
        assert state(store).next_ready() == task
        e = store.transition('start')
        assert e['task_id'] == task
        assert state(store).next_ready() is None
        finish(store,e)
    assert state(store).completed
    assert state(store).next_ready() is None


def test_persistent_restart(store):
    e = store.transition('start')
    s = TaskStateStore(store.path)
    assert state(s).active() == 'T1'
    assert state(s).snapshot()[0].attempt_id == e['attempt_id']
    with pytest.raises(TaskStateError): s.transition('start')
    finish(s,e)
    assert state(TaskStateStore(s.path)).next_ready() == 'T2'


def test_fail_retry_stale_attempt(store):
    e = store.transition('start'); store.transition('fail', **args(e), reason='interrupted')
    assert state(store).status('T1') == 'failed'
    assert state(store).status('T4') == 'blocked'
    assert state(store).next_ready() is None
    store.transition('retry', **args(e)); e2 = store.transition('start')
    assert e2['attempt_id'] != e['attempt_id']
    with pytest.raises(TaskStateError): store.transition('verify', **args(e))
    finish(store,e2)
    assert state(store).snapshot()[0].attempts == 2


def test_retry_limit(store):
    for i in range(2):
        e = store.transition('start'); store.transition('fail', **args(e), reason='failed')
        if i == 0: store.transition('retry', **args(e))
    with pytest.raises(TaskStateError): store.transition('retry', **args(e))
    assert state(store).next_ready() is None


def test_complete_requires_verifying(store):
    e = store.transition('start')
    before = store.path.read_bytes()
    with pytest.raises(TaskStateError): store.transition('complete', **args(e), result=evidence())
    assert store.path.read_bytes() == before


@pytest.mark.parametrize('mutate', [lambda e:e.update(criteria=[]), lambda e:e['criteria'][0].update(passed=False),
    lambda e:e['criteria'][0].update(passed=1), lambda e:e['criteria'][0].update(criterion='Other'),
    lambda e:e['criteria'][0].update(evidence=''), lambda e:e.update(verification_ref=''),
    lambda e:e.update(artifact_refs='not a list'), lambda e:e.update(summary=''), lambda e:e.update(extra=True)])
def test_bad_attestation(store, mutate):
    e = store.transition('start'); store.transition('verify', **args(e))
    data = evidence(); mutate(data)
    before = store.path.read_bytes()
    with pytest.raises(TaskStateError): store.transition('complete', **args(e), result=data)
    assert store.path.read_bytes() == before


def test_result_isolated(store):
    e=store.transition('start'); finish(store,e)
    s=state(store); s.snapshot()[0].result['summary']='changed'
    assert s.snapshot()[0].result['summary']=='Host attested result'


def test_no_overwrite(store):
    before=store.path.read_bytes()
    with pytest.raises(FileExistsError): store.initialize(proposal(), LIMITS)
    assert before==store.path.read_bytes()


def test_invalid_plan_rejected(tmp_path):
    p=proposal(); p['plan']['tasks'][0]['dependencies']=['T4']
    s=TaskStateStore(tmp_path/'state.json')
    with pytest.raises(ValueError): s.initialize(p,LIMITS)
    assert not s.path.exists()


def test_plan_mutation_detected(store):
    d=json.loads(store.path.read_text()); d['plan']['plan']['summary']='different'
    store.path.write_text(json.dumps(d))
    with pytest.raises(TaskStateError,match='checksum'): store.inspect()


def test_illegal_history_rejected(store):
    d=json.loads(store.path.read_text()); d['events']=[dict(action='start',task_id='T4',attempt_id=uuid4().hex,at='now')]
    store.path.write_text(json.dumps(d))
    with pytest.raises(TaskStateError): store.inspect()


def test_failed_atomic_publish(store, monkeypatch):
    before=store.path.read_bytes()
    def fail(*a): raise OSError('simulated publish failure')
    monkeypatch.setattr('orchestration.task_state.os.replace',fail)
    with pytest.raises(OSError): store.transition('start')
    assert store.path.read_bytes()==before
    assert not list(store.path.parent.glob('.task-state-*'))


def test_concurrent_claim(store):
    def claim(_):
        try: return TaskStateStore(store.path).transition('start')
        except TaskStateError: return None
    with ThreadPoolExecutor(max_workers=8) as pool:
        results=list(pool.map(claim,range(8)))
    assert sum(x is not None for x in results)==1
    assert state(store).snapshot()[0].attempts==1


def test_cli(tmp_path, monkeypatch, capsys):
    plan=tmp_path/'plan.json'; plan.write_text(json.dumps(proposal()))
    path=tmp_path/'state.json'
    monkeypatch.setattr(run_task_scheduler,'load_config',lambda: ({},LIMITS))
    assert run_task_scheduler.main(['--init',str(plan),'--state',str(path)])==0
    assert 'T1' in capsys.readouterr().out
    assert run_task_scheduler.main(['--next','--state',str(path)])==0
    assert json.loads(capsys.readouterr().out)['id']=='T1'
    assert state(TaskStateStore(path)).active() is None
