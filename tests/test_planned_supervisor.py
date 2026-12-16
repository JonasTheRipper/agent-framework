import json
from pathlib import Path
from types import SimpleNamespace
import sys
import pytest
from orchestration.planned_supervisor import PlannedSupervisor, TaskStateError
from orchestration.task_verification import review, validate_submission
from orchestration.task_state import TaskStateStore
from run_planning import save_new
from run_planned_worker import configure_launcher, finished_checkpoint, code
from run_planned_supervisor import ProcessWorker, check_mounts
from test_task_context import proposal, LIMITS


@pytest.fixture
def store(tmp_path):
    s=TaskStateStore(tmp_path/'state.json');s.initialize(proposal(),LIMITS);return s


class Worker:
    def __init__(self):self.calls=[];self.fail=None
    def execute(self,task,context,attempt):
        self.calls.append((task.id,context))
        if self.fail=='execute':raise RuntimeError('execution error')
        if self.fail=='interrupt':raise KeyboardInterrupt
        return {'result':task.id}
    def verify(self,task,context,execution,attempt):
        assert context.stage=='verification' and execution['result']==task.id
        if self.fail=='verify':raise RuntimeError('verification error')
        return {'summary':'Verified '+task.id,'verification_ref':'proof:'+task.id,'criteria':[{'criterion':c,'passed':True,'evidence':'actual observed test'} for c in task.acceptance_criteria],'artifact_refs':['review:'+task.id]}


def test_full_sequential_flow(store,tmp_path):
    w=Worker();runner=PlannedSupervisor(store,tmp_path/'attempts',w)
    assert runner.run()=='completed'
    assert [t for t,_ in w.calls]==['T1','T2','T3','T4']
    assert w.calls[1][1].dependency_ids==('T1',)
    assert 'Verified T1' in w.calls[1][1].prompt
    assert 'Verified T2' not in w.calls[2][1].prompt
    assert len(w.calls[2][1].messages('system'))==2
    assert len(list((tmp_path/'attempts').glob('*/*/attestation.json')))==4


@pytest.mark.parametrize('phase',['execute','verify'])
def test_failure_blocks_next(store,tmp_path,phase):
    w=Worker();w.fail=phase
    r=PlannedSupervisor(store,tmp_path/'attempts',w)
    assert r.run()=='paused'
    assert store.inspect()[1].status('T1')=='failed'
    assert r.run()=='paused' and len(w.calls)==1


def test_interrupt_no_automatic_replay(store,tmp_path):
    w=Worker();w.fail='interrupt';r=PlannedSupervisor(store,tmp_path/'attempts',w)
    with pytest.raises(KeyboardInterrupt):r.run()
    assert store.inspect()[1].status('T1')=='running'
    with pytest.raises(TaskStateError,match='Active interrupted'):r.run()
    assert len(w.calls)==1


def test_explicit_retry_new_context(store,tmp_path):
    w=Worker();w.fail='verify';r=PlannedSupervisor(store,tmp_path/'attempts',w)
    assert r.run()=='paused'
    v=store.inspect()[1].snapshot()[0]
    store.transition('retry',task_id=v.id,attempt_id=v.attempt_id)
    w.fail=None
    assert r.run(max_tasks=1)=='paused'
    assert w.calls[0][1].attempt_id!=w.calls[1][1].attempt_id
    assert 'verification error' not in w.calls[1][1].prompt
    assert store.inspect()[1].status('T1')=='completed'


def test_one_task_pause_and_resume(store,tmp_path):
    w=Worker();r=PlannedSupervisor(store,tmp_path/'attempts',w)
    assert r.run(max_tasks=1)=='paused'
    assert r.run()=='completed'
    assert len(w.calls)==4


def test_invalid_attestation_never_completes(store,tmp_path):
    class Bad(Worker):
        def verify(self,*args):return {'summary':'model claims success'}
    assert PlannedSupervisor(store,tmp_path/'attempts',Bad()).run()=='paused'
    assert store.inspect()[1].status('T1')=='failed'


def submission(criteria, ids=('r',),passed=True):
    return {'summary':'Reviewed','criteria':[{'criterion':c,'passed':passed,'evidence':'checked','receipt_ids':list(ids)} for c in criteria]}


def test_verify_receipt_validation():
    c=('Criterion',);receipts={'r':{'name':'read_file','success':True}}
    assert validate_submission(submission(c),c,receipts,False)[1][0]['passed']
    with pytest.raises(TaskStateError,match='cargo test'):validate_submission(submission(c),c,receipts,True)
    with pytest.raises(TaskStateError,match='receipt'):validate_submission(submission(c,('invented',)),c,receipts,False)
    with pytest.raises(TaskStateError,match='not verified'):validate_submission(submission(c,passed=False),c,receipts,False)
    with pytest.raises(TaskStateError,match='receipt'):validate_submission(submission(c),c,{'r':{'name':'read_file','success':False}},False)


def call(id,name,args):return {'id':id,'type':'function','function':{'name':name,'arguments':json.dumps(args)}}


class Backend:
    def __init__(self,batches):self.batches=iter(batches);self.max_tokens=8192;self.seen=[]
    def generate(self,messages,tools):
        self.seen.append((len(messages),self.max_tokens)); calls=next(self.batches)
        return SimpleNamespace(message={'role':'assistant','tool_calls':calls},finish_reason='tool_calls',usage={'completion_tokens':20,'total_tokens':100})


class Registry:
    def get_schemas(self):return [{'function':{'name':n}} for n in ('read_file','cargo_test','write_file')]
    def execute_tool_call(self,c):return {'role':'tool','tool_call_id':c['id'],'content':json.dumps({'returncode':0,'stdout':'test result: ok. 1 passed; 0 failed; 0 ignored' if c['function']['name']=='cargo_test' else 'source'})}


def verification_inputs(store):
    e=store.transition('start');store.transition('verify',task_id=e['task_id'],attempt_id=e['attempt_id'])
    from orchestration.task_context import TaskContextBuilder
    c=TaskContextBuilder().build_active(store,task_id=e['task_id'],attempt_id=e['attempt_id'],stage='verification');t=store.inspect()[1].plan.tasks[0]
    return c,t


def test_verifier_actual_test_and_fresh_history(store):
    c,t=verification_inputs(store)
    b=Backend([[call('r','cargo_test',{'project':'snap'})],[call('s','submit_task_verification',submission(t.acceptance_criteria))]])
    out=review(b,Registry(),c,t,'snap',require_tests=True,max_completion=100)
    assert out['receipts']['r']['passed']==1 and out['completion_tokens']==40
    assert b.seen==[(2,100),(4,80)] and b.max_tokens==8192


@pytest.mark.parametrize('name,args',[
    ('cargo_test',{'project':'other'}),('read_file',{'path':'other/src/lib.rs'}),
    ('read_file',{'path':'snap/../other'}),('read_file',{'path':'/snap/lib.rs'}),
    ('list_files',{}),('list_files',{'path':'.'}),('read_file',{'path':'docs/research.md'})])
def test_verifier_scope(store,name,args):
    c,t=verification_inputs(store)
    class Tracking(Registry):
        def __init__(self):self.executed=[]
        def execute_tool_call(self,c):
            self.executed.append(c['id']);return super().execute_tool_call(c)
    registry=Tracking()
    b=Backend([[call('bad',name,args)],[call('r','cargo_test',{'project':'snap'})],[call('s','submit_task_verification',submission(t.acceptance_criteria))]])
    out=review(b,registry,c,t,'snap',require_tests=True)
    assert registry.executed==['r']
    assert out['receipts']['bad']['scope_rejected'] and not out['receipts']['bad']['success']
    assert out['receipts']['r']['success']


def test_verifier_repeated_scope_errors_stop(store):
    c,t=verification_inputs(store)
    b=Backend([[call(str(i),'read_file',{'path':'other/private'})] for i in range(3)])
    class Never(Registry):
        def execute_tool_call(self,c):raise AssertionError('Forbidden tool dispatched')
    with pytest.raises(TaskStateError,match='scope rejected three times'):review(b,Never(),c,t,'snap',require_tests=False)


def test_verifier_write_still_forbidden(store):
    c,t=verification_inputs(store);b=Backend([[call('r','write_file',{'path':'snap/lib.rs'})]])
    with pytest.raises(TaskStateError,match='Unexpected'):review(b,Registry(),c,t,'snap',require_tests=True)


def test_scope_rejection_cannot_attest(store):
    c,t=verification_inputs(store)
    b=Backend([[call('bad','read_file',{'path':'other/lib.rs'})],[call('s','submit_task_verification',submission(t.acceptance_criteria,('bad',)))]])
    with pytest.raises(TaskStateError,match='receipt'):review(b,Registry(),c,t,'snap',require_tests=False)


def test_verifier_rejects_mixed_submission(store):
    c,t=verification_inputs(store);b=Backend([[call('r','cargo_test',{'project':'snap'}),call('s','submit_task_verification',submission(t.acceptance_criteria))]])
    with pytest.raises(TaskStateError,match='separately'):review(b,Registry(),c,t,'snap',require_tests=True)


def test_verifier_truncation(store):
    c,t=verification_inputs(store)
    b=SimpleNamespace(max_tokens=1000,generate=lambda **kw:SimpleNamespace(usage={'completion_tokens':50,'total_tokens':100},finish_reason='length',message={}))
    with pytest.raises(TaskStateError,match='complete'):review(b,Registry(),c,t,'snap',require_tests=True)


def test_config_override_no_original_mutation():
    cfg={'sandboxes':{'sandboxes':{'rust':{'workspace':'old'},'rust_testing':{'workspace':'old-test'}}},'agents':{'agents':{'rust_developer':{'max_completion_tokens':60000}}},'backends':{'backends':{'qwen':{'max_generation_retries':1}}}}
    class W:PROJECT_ENTRIES=('src',)
    class G:PROJECT_ENTRIES=('src',)
    fake=SimpleNamespace(load_config=cfg.__getitem__,WorkspaceManager=W,GitManager=G)
    scope=configure_launcher(fake,{'developer_workspace':'new','testing_workspace':'new-test','task':{'completion_tokens':6000}})
    assert scope('agents')['agents']['rust_developer']['max_completion_tokens']==6000
    assert cfg['agents']['agents']['rust_developer']['max_completion_tokens']==60000
    assert scope('sandboxes')['sandboxes']['rust']['workspace']=='new'
    assert scope('backends')['backends']['qwen']['max_generation_retries']==0
    assert 'docs' in W.PROJECT_ENTRIES and 'README.md' in G.PROJECT_ENTRIES


def cp_data():
    return {'settings':{'project':'scheduling'},'status':'passed','phase':'finished','run_id':'r','rounds':[{'snapshot':'snap','report':{'status':'passed','test_runs':[{'status':'passed','returncode':0,'passed':5,'failed':0,'ignored':0,'timed_out':False,'output_limit_exceeded':False}]}}],'git_events':[{'event':'checkpoint','commit':'abc'}]}


def test_checkpoint_evidence(tmp_path):
    p=tmp_path/'r'/'checkpoint.json';save_new(p,cp_data())
    assert finished_checkpoint(tmp_path,'scheduling')['tests_passed']==5


@pytest.mark.parametrize('change',[{'passed':0},{'ignored':1},{'returncode':101},{'timed_out':True}])
def test_checkpoint_rejects_incomplete_evidence(tmp_path,change):
    cp=cp_data();cp['rounds'][0]['report']['test_runs'][0].update(change)
    save_new(tmp_path/'r'/'checkpoint.json',cp)
    with pytest.raises(TaskStateError):finished_checkpoint(tmp_path,'scheduling')


def test_child_cli_reuses_supervisor(tmp_path,monkeypatch):
    class W:PROJECT_ENTRIES=('src',)
    class G:PROJECT_ENTRIES=('src',)
    def main():
        argv=sys.argv
        assert '--mode' in argv and argv[argv.index('--mode')+1]=='development'
        assert argv[argv.index('--previous-review')+1]=='previous'
        assert '--enable-research' not in argv
        out=Path(argv[argv.index('--runs-dir')+1]);save_new(out/'r'/'checkpoint.json',cp_data());return 0
    monkeypatch.setitem(sys.modules,'run_supervisor',SimpleNamespace(load_config=lambda n:{},WorkspaceManager=W,GitManager=G,main=main))
    monkeypatch.setattr(sys,'argv',['test'])
    save_new(tmp_path/'execution_context.json',{'prompt':'CURRENT TASK ONLY'})
    req={'project':'scheduling','task':{'kind':'implementation','completion_tokens':6000},'versions':str(tmp_path/'versions'),'min_tests':20,'previous_review':'previous','developer_workspace':'dev','testing_workspace':'test'}
    assert code(req,tmp_path)['snapshot']=='snap'
    assert 'CURRENT TASK ONLY' in (tmp_path/'task.txt').read_text()


def test_nonmount_rejected(tmp_path):
    a=tmp_path/'a';b=tmp_path/'b';a.mkdir();b.mkdir()
    with pytest.raises(TaskStateError,match='mounted'):check_mounts(a,b,tmp_path/'store')


def test_research_retry_reuses_link(store,tmp_path,monkeypatch):
    t=store.inspect()[1].plan.tasks[0];a=tmp_path/'T1'/'new';a.mkdir(parents=True)
    save_new(a.parent/'old'/'research_link.json',{'run_id':'prior'})
    w=ProcessWorker(store,{'project':'scheduling'},0)
    monkeypatch.setattr(w,'_invoke',lambda mode,path:json.loads((path/'request.json').read_text()))
    req=w.execute(t,None,a)
    assert req['previous_research_run']=='prior' and req['research_filename']=='research.md'


def test_workspace_claims_are_exclusive(tmp_path):
    from run_planned_supervisor import workspace_claims
    dev=tmp_path/'dev';test=tmp_path/'test';claims=tmp_path/'claims'
    workspace_claims(dev,test,'a',create=True,root=claims)
    workspace_claims(dev,test,'a',root=claims)
    with pytest.raises(TaskStateError,match='reserved'):workspace_claims(dev,test,'b',create=True,root=claims)
    with pytest.raises(TaskStateError,match='ownership'):workspace_claims(dev,test,'b',root=claims)


def test_latest_test_must_pass():
    c=('Criterion',);receipts={'r':{'name':'cargo_test','success':True,'passed':3},'later':{'name':'cargo_test','success':False}}
    with pytest.raises(TaskStateError,match='latest'):validate_submission(submission(c),c,receipts,True)


def test_research_worker_artifact_and_retry(tmp_path,monkeypatch):
    from contextlib import nullcontext
    import run_planned_worker as worker
    states={};calls=[]
    class CP:
        def __init__(self,root):self.root=root
        def exclusive(self):return nullcontext()
        def create(self,task):
            s={'run_id':'r','task':task,'status':'running'};states['r']=s;return s
        def path(self,id):return self.root/id/'checkpoint.json'
        def load(self,id):return states[id]
    def run(args,parser,root,config,checkpoints):
        calls.append(config['agent']['max_completion_tokens']); states['r'].update(status='finished',report={'summary':'Research\n\nDESIGN DECISIONS: Preserve the incumbent.', 'findings':[{'claim':'source-backed','source_ids':['S1'],'confidence':'medium'}], 'sources':[{'source_id':'S1','title':'Example','url':'https://example.org','access':'snippet'}], 'limitations':[]});return 0
    class W:
        PROJECT_ENTRIES=('src',)
        def __init__(self,*args):pass
        def create_snapshot(self,*args):return SimpleNamespace(project='snapshot')
    class G:
        PROJECT_ENTRIES=('src',)
        def __init__(self,*args,**kwargs):pass
        def checkpoint(self,*args):return SimpleNamespace(commit='commit')
    class Sandbox:
        def __init__(self,c):self.workspace=Path(c['workspace'])
    class Rust:
        def __init__(self,s):self.s=s
        def cargo_new(self,project,library=False):
            p=self.s.workspace/project;p.mkdir();(p/'Cargo.toml').write_text('crate');return SimpleNamespace(returncode=0,timed_out=False,output_limit_exceeded=False)
    def mod(name,**kwargs):monkeypatch.setitem(sys.modules,name,SimpleNamespace(**kwargs))
    mod('run_research',run=run);mod('research.research_checkpoint',ResearchCheckpoints=CP)
    mod('orchestration.research_coordinator',compact_report=lambda s:{'accepted':True,'findings':[{'claim':'source-backed'}]})
    mod('backends.qwen_backend',QwenBackend=lambda c:None);mod('orchestration.workspace_manager',WorkspaceManager=W);mod('orchestration.git_manager',GitManager=G)
    mod('sandboxes.rust_sandbox',RustSandbox=Sandbox);mod('tools.rust_tools',RustTools=Rust)
    monkeypatch.setattr(worker,'ROOT',tmp_path)
    monkeypatch.setattr(worker,'load_config',lambda n:{'research':{'agent':{'max_completion_tokens':18000}}} if n=='research' else {'sandboxes':{'rust':{}}})
    dev=tmp_path/'dev';dev.mkdir();a=tmp_path/'a';a.mkdir();b=tmp_path/'b';b.mkdir()
    req={'allow_public_research':True,'use_research_cache':False,'task':{'id':'T1','objective':'Research task','completion_tokens':4000},'project':'p','developer_workspace':str(dev),'testing_workspace':str(tmp_path/'test'),'versions':str(tmp_path/'versions'),'previous_review':None,'research_filename':'research.md','previous_research_run':None}
    out=worker.research(req,a);assert out['artifact']=='docs/research.md';assert calls==[4000]
    path=dev/'p/docs/research.md';before=path.read_bytes()
    req['previous_research_run']='r';out2=worker.research(req,b);assert calls==[4000] and path.read_bytes()==before and out2['research_run_id']=='r'
    assert b'Design decisions' in before
    legacy='# Research report\n\nUntrusted research evidence; source access and limitations are model-reported.\n\n'+json.dumps({'accepted':True,'findings':[{'claim':'source-backed'}]},ensure_ascii=False,indent=2)+'\n'
    path.write_text(legacy,encoding='utf-8');c=tmp_path/'c';c.mkdir()
    worker.research(req,c)
    assert calls==[4000] and path.read_bytes()==before and (c/'research_artifact_before.md').read_text()==legacy


def exhaust_task(store):
    for i in range(2):
        e=store.transition('start');ids={k:e[k] for k in ('task_id','attempt_id')}
        store.transition('fail',**ids,reason='test failure')
        if i==0:store.transition('retry',**ids)
    return ids


def test_explicit_extension_preserves_history_and_backup(store):
    ids=exhaust_task(store);old,_=store.inspect()
    with pytest.raises(TaskStateError,match='limit'):store.transition('retry',**ids)
    backup=store.retry_with_extension(**ids,new_max=3)
    assert json.loads(backup.read_text())==old
    new,sched=store.inspect()
    assert new['events'][:-1]==old['events'] and new['plan_sha256']==old['plan_sha256']
    assert sched.max_attempts==3 and sched.next_ready()=='T1'
    assert sched.snapshot()[0].attempts==2
    e=store.transition('start');assert e['attempt_id']!=ids['attempt_id']
    assert store.inspect()[1].snapshot()[0].attempts==3


def test_extension_rejects_nonexhausted_or_bad_increment(store):
    e=store.transition('start');ids={k:e[k] for k in ('task_id','attempt_id')}
    store.transition('fail',**ids,reason='test failure')
    before,_=store.inspect()
    with pytest.raises(TaskStateError,match='exhausted'):store.retry_with_extension(**ids,new_max=3)
    with pytest.raises(TaskStateError,match='exactly one'):store.retry_with_extension(**ids,new_max=4)
    assert store.inspect()[0]==before


def test_extension_rejects_stale_attempt(store):
    ids=exhaust_task(store)
    with pytest.raises(TaskStateError,match='exhausted'):store.retry_with_extension('T1','0'*32,3)
    assert store.inspect()[1].max_attempts==2
