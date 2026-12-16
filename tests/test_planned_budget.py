import json
from types import SimpleNamespace
import pytest
from orchestration.task_state import TaskStateStore
from orchestration.task_scheduler import TaskStateError
from run_planned_supervisor import resolve_task_budget, ProcessWorker, main
from run_planned_worker import configure_launcher
from test_task_context import proposal, LIMITS, finish

@pytest.fixture
def ready(tmp_path):
    s=TaskStateStore(tmp_path/'state.json');s.initialize(proposal(),LIMITS);finish(s);return s

def test_override_preserves_plan(ready):
    before=ready.path.read_bytes()
    _,sc=ready.inspect()
    assert resolve_task_budget('T2=12000',sc,60000)==dict(task_id='T2',planned=4000,effective=12000,configured_cap=60000)
    assert ready.path.read_bytes()==before

@pytest.mark.parametrize('spec,cap',[('T2=60001',100000),('T2=12000',10000),('T2=4000',60000),('T3=12000',60000),('T2=-1',60000),('T2=NaN',60000),('T2',60000)])
def test_reject_invalid(ready,spec,cap):
    with pytest.raises(TaskStateError):resolve_task_budget(spec,ready.inspect()[1],cap)

def test_request_persists_override(ready,tmp_path,monkeypatch):
    sc=ready.inspect()[1];override=resolve_task_budget('T2=12000',sc,60000)
    task=next(t for t in sc.plan.tasks if t.id=='T2')
    attempt=tmp_path/'attempt';attempt.mkdir()
    w=ProcessWorker(ready,{},0,override)
    monkeypatch.setattr(w,'_invoke',lambda mode,path:json.loads((path/'request.json').read_text()))
    req=w.execute(task,None,attempt)
    assert req['task']['completion_tokens']==4000 and req['completion_budget_override']==override

def test_launcher_override(ready):
    sc=ready.inspect()[1];task=next(t for t in sc.plan.tasks if t.id=='T2')
    cfg={'agents':{'agents':{'rust_developer':{'max_completion_tokens':60000}}}}
    class W: PROJECT_ENTRIES=('src',)
    class G: PROJECT_ENTRIES=('src',)
    fake=SimpleNamespace(load_config=cfg.__getitem__,WorkspaceManager=W,GitManager=G)
    req={'task':task.to_dict(),'completion_budget_override':resolve_task_budget('T2=12000',sc,60000)}
    scope=configure_launcher(fake,req)
    assert scope('agents')['agents']['rust_developer']['max_completion_tokens']==12000
    assert cfg['agents']['agents']['rust_developer']['max_completion_tokens']==60000
    cfg['agents']['agents']['rust_developer']['max_completion_tokens']=10000
    with pytest.raises(TaskStateError):scope('agents')

def test_cli_requires_confirmation():
    assert main(['--run','--task-budget','T2=12000','--max-tasks','1'])==1
    assert main(['--status','--task-budget','T2=12000','--yes'])==1
