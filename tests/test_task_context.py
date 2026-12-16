import json
from uuid import uuid4
import pytest
from agents.planning_agent import PlanningLimits
from orchestration.task_plan import PlanLimits, TaskPlan
from orchestration.task_state import TaskStateStore
from orchestration.task_context import TaskContextBuilder, TaskContextError, TaskContextLimits, GUIDANCE
from run_planning import task_digest
import run_task_context

LIMITS = (PlanLimits(), PlanningLimits())
ORIGINAL = 'Build a library. No dependencies. Preserve all requirements. Unicode: ä 🐍.'


def proposal():
    tasks = []
    for i, deps, kind in [(1, [], 'research'), (2, ['T1'], 'implementation'),
                          (3, ['T1'], 'implementation'), (4, ['T2', 'T3'], 'integration')]:
        tasks.append(dict(id=f'T{i}', title=f'Task {i}', kind=kind, objective=f'Do work {i}',
                          dependencies=deps, file_hints=[f'src/t{i}.rs'],
                          acceptance_criteria=[f'Criterion {i}.1', f'Criterion {i}.2'], completion_tokens=4000))
    p = TaskPlan.from_dict('scheduling', {'summary': 'Plan overview', 'tasks': tasks}, LIMITS[0])
    return dict(schema_version=1, plan_id=uuid4().hex, project=p.project, original_task=ORIGINAL,
                original_task_sha256=task_digest(ORIGINAL), status='proposed', plan=p.to_dict(),
                topological_order=list(p.topological_order()), planned_completion_tokens=p.planned_completion_tokens)


@pytest.fixture
def store(tmp_path):
    s = TaskStateStore(tmp_path/'state.json')
    s.initialize(proposal(), LIMITS)
    return s


def args(event):
    return {k: event[k] for k in ('task_id', 'attempt_id')}


def finish(store, event=None, evidence='Observed test results', summary=None):
    event = store.transition('start') if event is None else event
    task = next(t for t in store.inspect()[1].plan.tasks if t.id == event['task_id'])
    store.transition('verify', **args(event))
    store.transition('complete', **args(event), result={
        'summary': summary or f'Handoff {task.id}', 'verification_ref': f'review:{task.id}',
        'artifact_refs': [f'commit:{task.id}', f'src/{task.id.lower()}.rs'],
        'criteria': [{'criterion': c, 'passed': True, 'evidence': evidence} for c in task.acceptance_criteria]})


def payload(context):
    assert context.prompt.startswith(GUIDANCE)
    return json.loads(context.prompt[len(GUIDANCE):])


def test_preview_is_read_only(store):
    before = store.path.read_bytes()
    c = TaskContextBuilder().build_next(store)
    assert c.preview and c.attempt_id is None and c.task_id == 'T1'
    assert c.dependency_ids == () and payload(c)['completed_dependencies'] == []
    assert payload(c)['original_project_requirements'] == ORIGINAL
    assert payload(c)['current_task']['completion_tokens'] == 4000
    assert payload(c)['current_task']['file_hints'] == ['src/t1.rs']
    assert store.path.read_bytes() == before
    with pytest.raises(TaskContextError): c.messages('System')


def test_active_fresh_messages(store):
    event = store.transition('start')
    c = TaskContextBuilder().build_active(store, **args(event))
    m = c.messages('Trusted developer prompt')
    assert m == [{'role': 'system', 'content': 'Trusted developer prompt'}, {'role': 'user', 'content': c.prompt}]
    m.append({'role': 'tool', 'content': 'Old error'})
    m[1]['content'] = 'Changed'
    assert len(c.messages('System')) == 2
    assert c.messages('System')[1]['content'] == c.prompt
    with pytest.raises(TaskContextError): c.messages(' ')


def test_direct_dependency_handoff(store):
    finish(store)
    c = TaskContextBuilder().build_next(store)
    d = payload(c)['completed_dependencies'][0]
    assert c.task_id == 'T2' and c.dependency_ids == ('T1',)
    assert d['summary'] == 'Handoff T1' and d['relationship'] == 'direct'
    assert d['verification_ref'] == 'review:T1' and d['artifact_refs'] == ['commit:T1', 'src/t1.rs']
    assert len(d['criterion_evidence']) == 2 and c.omitted_evidence_count == 0


def test_unrelated_completed_sibling_excluded(store):
    finish(store); finish(store, summary='UNRELATED_SIBLING_MARKER')
    c = TaskContextBuilder().build_next(store)
    assert c.task_id == 'T3' and c.dependency_ids == ('T1',)
    assert 'UNRELATED_SIBLING_MARKER' not in c.prompt
    assert 'Task 4' not in c.prompt


def test_transitive_closure_and_deterministic_order(store):
    for _ in range(3): finish(store)
    b = TaskContextBuilder()
    c = b.build_next(store)
    assert c == b.build_next(store)
    assert c.task_id == 'T4' and c.dependency_ids == ('T1', 'T2', 'T3')
    ds = payload(c)['completed_dependencies']
    assert [d['relationship'] for d in ds] == ['transitive','direct','direct']


def test_old_failed_attempt_not_in_new_context(store):
    e = store.transition('start')
    store.transition('fail', **args(e), reason='PRIVATE_OLD_COMPILER_ERROR')
    with pytest.raises(TaskContextError): TaskContextBuilder().build_next(store)
    store.transition('retry', **args(e))
    e2 = store.transition('start')
    with pytest.raises(TaskContextError): TaskContextBuilder().build_active(store, **args(e))
    c = TaskContextBuilder().build_active(store, **args(e2))
    assert 'PRIVATE_OLD_COMPILER_ERROR' not in c.prompt
    assert payload(c)['attempt_number'] == 2


def test_stage_matches_active_state(store):
    e = store.transition('start'); b = TaskContextBuilder()
    with pytest.raises(TaskContextError): b.build_active(store, **args(e), stage='verification')
    with pytest.raises(TaskContextError): b.build_active(store, task_id='T2', attempt_id=e['attempt_id'])
    with pytest.raises(TaskContextError): b.build_next(store)
    store.transition('verify', **args(e))
    with pytest.raises(TaskContextError): b.build_active(store, **args(e))
    c = b.build_active(store, **args(e), stage='verification')
    assert payload(c)['stage'] == 'verification'
    assert c.messages('Trusted verifier prompt')[0]['content'] == 'Trusted verifier prompt'


def test_complete_no_next(store):
    for _ in range(4): finish(store)
    with pytest.raises(TaskContextError): TaskContextBuilder().build_next(store)


def test_budget_preserves_full_required_data(store):
    finish(store, evidence='🐍' * 1500)
    full = TaskContextBuilder().build_next(store)
    cap = full.prompt_bytes - 5000
    bounded = TaskContextBuilder(TaskContextLimits(cap)).build_next(store)
    assert bounded.prompt_bytes <= cap
    assert bounded.prompt_bytes == len(bounded.prompt.encode('utf-8'))
    p, q = payload(full), payload(bounded)
    assert p['original_project_requirements'] == q['original_project_requirements'] == ORIGINAL
    assert p['current_task'] == q['current_task']
    for k in ('summary', 'verification_ref', 'artifact_refs'):
        assert p['completed_dependencies'][0][k] == q['completed_dependencies'][0][k]
    assert bounded.omitted_evidence_count >= 1
    assert all(item['evidence'] == '🐍'*1500 for item in q['completed_dependencies'][0]['criterion_evidence'])


def test_evidence_priority_direct_before_transitive(store):
    for i in range(3): finish(store, evidence='E' * 1000)
    full = TaskContextBuilder().build_next(store)
    cap = full.prompt_bytes - 2000
    c = TaskContextBuilder(TaskContextLimits(cap)).build_next(store)
    ds = payload(c)['completed_dependencies']
    assert all(d['omitted_criterion_evidence'] == 0 for d in ds if d['relationship'] == 'direct')
    assert ds[0]['omitted_criterion_evidence'] > 0


def test_mandatory_overflow_fails_closed(store):
    finish(store, summary='ä'*4000)
    with pytest.raises(TaskContextError, match='Mandatory task context'):
        TaskContextBuilder(TaskContextLimits(6000)).build_next(store)


@pytest.mark.parametrize('bad', [True, 0, 262145, 1.5, '65536'])
def test_invalid_limits(bad):
    with pytest.raises(TaskContextError): TaskContextLimits(bad)


def test_cli(store, capsys):
    assert run_task_context.main(['--state', str(store.path)]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data['preview'] is True and data['task_id'] == 'T1'
    e = store.transition('start')
    assert run_task_context.main(['--state', str(store.path), '--active-task', 'T1',
                                  '--attempt-id', e['attempt_id'], '--prompt-only']) == 0
    assert capsys.readouterr().out.startswith(GUIDANCE)
    assert run_task_context.main(['--state', str(store.path)]) == 1
    assert 'No next executable task' in capsys.readouterr().err


def test_cli_missing_state_does_not_create_directory(tmp_path, capsys):
    path = tmp_path/'missing'/'state.json'
    assert run_task_context.main(['--state', str(path)]) == 1
    assert not path.parent.exists()
    assert 'State file does not exist' in capsys.readouterr().err
