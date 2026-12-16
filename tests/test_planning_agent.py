import copy
import json
from types import SimpleNamespace
import pytest
from agents.planning_agent import PlanningAgent, PlanningLimits, PlanningFailed
from orchestration.task_plan import TaskPlan, PlanLimits, PlanValidationError, plan_tool_schema
import run_planning


def sample():
    return {'summary': 'Build a library', 'tasks': [
        {'id': 'T1', 'title': 'Model', 'kind': 'implementation', 'objective': 'Build types',
         'dependencies': [], 'file_hints': ['src/model.rs'], 'acceptance_criteria': ['Types compile'], 'completion_tokens': 4000},
        {'id': 'T2', 'title': 'Solver', 'kind': 'implementation', 'objective': 'Build solver',
         'dependencies': ['T1'], 'file_hints': ['src/solver.rs'], 'acceptance_criteria': ['Known makespan is 6'], 'completion_tokens': 5000},
        {'id': 'T3', 'title': 'Review', 'kind': 'integration', 'objective': 'Run full integration review',
         'dependencies': ['T2'], 'file_hints': [], 'acceptance_criteria': ['All tests pass'], 'completion_tokens': 3000}]}


def parse(data=None, limits=None):
    return TaskPlan.from_dict('scheduling', sample() if data is None else data, limits or PlanLimits())


def test_valid_plan_roundtrip():
    p = parse()
    assert p.topological_order() == ('T1', 'T2', 'T3')
    assert p.planned_completion_tokens == 12000
    assert p.to_dict() == sample()


def test_unsorted_dag():
    d = sample(); d['tasks'].reverse()
    assert parse(d).topological_order() == ('T1', 'T2', 'T3')


@pytest.mark.parametrize('change', [
    lambda d: d['tasks'][0].update(id='T2'),
    lambda d: d['tasks'][0].update(dependencies=['T1']),
    lambda d: d['tasks'][0].update(dependencies=['T99']),
    lambda d: d['tasks'][0].update(dependencies=['T2']),
    lambda d: d['tasks'][2].update(dependencies=['T1']),
    lambda d: d['tasks'][2].update(kind='implementation'),
    lambda d: d['tasks'][0].update(kind='integration'),
    lambda d: d['tasks'][1].update(acceptance_criteria=[]),
    lambda d: d['tasks'][1].update(completion_tokens=True),
    lambda d: d['tasks'][1].update(completion_tokens=16000),
    lambda d: d['tasks'][1].update(extra='unrecognized'),
    lambda d: d['tasks'][1].update(dependencies=['T1','T1']),
    lambda d: d['tasks'][1].update(kind=[]),
    lambda d: d['tasks'][1].update(file_hints=['../outside']),
    lambda d: d['tasks'][1].update(file_hints=['/tmp/foo']),
    lambda d: d['tasks'][1].update(file_hints=['src//x.rs']),
    lambda d: d['tasks'][1].update(file_hints=['.git/config']),
    lambda d: d['tasks'][1].update(file_hints=['src\\x.rs']),
])
def test_reject_invalid(change):
    d = sample(); change(d)
    with pytest.raises(PlanValidationError): parse(d)


def test_global_plan_budget():
    with pytest.raises(PlanValidationError): parse(limits=PlanLimits(max_planned_completion_tokens=10000))


def test_max_tasks():
    with pytest.raises(PlanValidationError): parse(limits=PlanLimits(max_tasks=2))


def response(data=None, *, finish='tool_calls', count=1000, args=None, name='submit_plan'):
    return SimpleNamespace(finish_reason=finish, usage={'completion_tokens': count, 'prompt_tokens': 100, 'total_tokens': count+100} if count is not None else {},
        message={'tool_calls': [{'id':'call1', 'type':'function', 'function':{'name':name,'arguments':args if args is not None else json.dumps(data or sample())}}]})


class Backend:
    max_tokens = 8192
    def __init__(self, responses): self.responses = iter(responses); self.calls = []
    def generate(self, messages, tools):
        self.calls.append((copy.deepcopy(messages), tools, self.max_tokens))
        result = next(self.responses)
        if isinstance(result, Exception): raise result
        return result


def test_planner_tool_only_and_metrics():
    b = Backend([response()]); a = PlanningAgent(b)
    assert a.create_plan('scheduling','Implement scheduling').planned_completion_tokens == 12000
    assert b.calls[0][1] == [plan_tool_schema(PlanLimits())]
    assert b.calls[0][2] == 6144 and b.max_tokens == 8192
    assert a.metrics()['charged_completion_tokens'] == 1000
    assert a.metrics()['attempts'][0]['status'] == 'accepted'


def test_invalid_then_replan_fresh_context():
    d = sample(); d['tasks'][0]['dependencies'] = ['T2']
    b = Backend([response(d),response()]); a = PlanningAgent(b)
    a.create_plan('scheduling','Implement scheduling')
    assert len(b.calls[1][0]) == 2
    assert 'cycle' in b.calls[1][0][1]['content']
    assert a.metrics()['attempts'][0]['status'] == 'rejected'


@pytest.mark.parametrize('r', [response(finish='length'), response(name='write_file'), response(args='{"tasks":[],"tasks":[]}'), response(args='not json'), response(args='{"summary":NaN}')])
def test_reject_bad_response(r):
    b = Backend([r]); a = PlanningAgent(b, planning_limits=PlanningLimits(max_attempts=1))
    with pytest.raises(PlanningFailed): a.create_plan('scheduling','Task')
    assert b.max_tokens == 8192


def test_cap_remaining_and_unknown_usage():
    b = Backend([response(finish='length', count=None), response(count=1000)])
    a = PlanningAgent(b, planning_limits=PlanningLimits(max_request_tokens=4000,max_completion_tokens=5000))
    a.create_plan('scheduling','Task')
    assert [c[2] for c in b.calls] == [4000,1000]
    assert a.charged_completion_tokens == 5000


def test_over_budget_rejected():
    b = Backend([response(count=5001)]); a = PlanningAgent(b, planning_limits=PlanningLimits(max_completion_tokens=5000))
    with pytest.raises(PlanningFailed): a.create_plan('scheduling','Task')


def test_backend_exception_restores_cap():
    b = Backend([RuntimeError('network')]); a = PlanningAgent(b)
    with pytest.raises(PlanningFailed): a.create_plan('scheduling','Task')
    assert b.max_tokens == 8192 and a.charged_completion_tokens == 6144


def test_output_and_validation(tmp_path):
    a = PlanningAgent(Backend([response()])); p = a.create_plan('scheduling','Task')
    d = run_planning.envelope(p,'Task',a,'qwen')
    path = tmp_path/'plan.json'; run_planning.save_new(path,d)
    assert run_planning.validate_envelope(run_planning.load_json(path),(PlanLimits(),PlanningLimits())) == p
    with pytest.raises(FileExistsError): run_planning.save_new(path,d)
    d['original_task'] = 'Changed'
    with pytest.raises(PlanValidationError): run_planning.validate_envelope(d,(PlanLimits(),PlanningLimits()))


def test_cli_generate_validate(monkeypatch,tmp_path):
    monkeypatch.setattr(run_planning,'make_backend',lambda _: Backend([response()]))
    out = tmp_path/'plan.json'
    assert run_planning.main(['--project','scheduling','--task','Task','-o',str(out)]) == 0
    assert run_planning.main(['--validate',str(out)]) == 0
    assert run_planning.main(['--project','scheduling','--task','Task','-o',str(out)]) == 1
