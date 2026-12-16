"""Internal trusted subprocess adapter. Use run_planned_supervisor.py instead."""
import argparse
import copy
import json
from pathlib import Path
import sys
import stat
from orchestration.planned_supervisor import require, read_result
from orchestration.task_context import TaskContext
from orchestration.task_plan import PlannedTask, PlanLimits
from run_planning import save_new

ROOT=Path(__file__).resolve().parent


def load_config(name):
    import yaml
    with (ROOT/'config'/f'{name}.yaml').open(encoding='utf-8') as f:
        return yaml.safe_load(f)


def configure_launcher(launcher, req):
    """Override only this subprocess, never edit the user's YAML or launcher."""
    original=launcher.load_config
    def scoped(name):
        c=copy.deepcopy(original(name))
        if name=='sandboxes':
            c['sandboxes']['rust']['workspace']=req['developer_workspace']
            c['sandboxes']['rust_testing']['workspace']=req['testing_workspace']
        elif name=='agents':
            d=c['agents']['rust_developer']
            planned=req['task']['completion_tokens']
            override=req.get('completion_budget_override')
            if override is None:
                d['max_completion_tokens']=min(d['max_completion_tokens'],planned)
            else:
                effective=override['effective']
                require(req['task']['kind'] in ('implementation','integration') and
                        override['task_id']==req['task']['id'] and override['planned']==planned and
                        type(effective) is int and planned<effective<=min(d['max_completion_tokens'],60000),
                        'Invalid or no longer authorized completion budget override')
                d['max_completion_tokens']=effective
        elif name=='backends':
            c['backends']['qwen']['max_generation_retries']=0
        return c
    launcher.load_config=scoped
    # The old Git and snapshot managers omit documentation by design. Include
    # only these two additional names in the planned worker process.
    for cls in (launcher.WorkspaceManager, launcher.GitManager):
        cls.PROJECT_ENTRIES=tuple(dict.fromkeys((*cls.PROJECT_ENTRIES,'docs','README.md')))
    return scoped


def finished_checkpoint(runs, project):
    files=list(runs.glob('*/checkpoint.json'))
    require(len(files)==1,'Expected exactly one child supervisor checkpoint')
    p=files[0]; cp=read_result(p,limit=16_000_000)
    require(cp.get('settings',{}).get('project')==project and cp.get('status')=='passed' and cp.get('phase')=='finished','Child supervisor did not finish passed')
    rounds=cp.get('rounds',[])
    require(bool(rounds),'No completed child review')
    last=rounds[-1]; report=last['report']
    require(report.get('status')=='passed','Final child review not passed')
    tests=report.get('test_runs',[])
    require(bool(tests),'Missing child test evidence')
    t=tests[-1]
    require(t.get('status')=='passed' and t.get('returncode')==0 and type(t.get('passed')) is int and t['passed']>0 and t.get('failed')==0 and t.get('ignored')==0 and t.get('timed_out') is False and t.get('output_limit_exceeded') is False,'Incomplete or unsuccessful final child test evidence')
    commits=[e['commit'] for e in cp.get('git_events',[]) if e.get('event')=='checkpoint']
    require(bool(commits),'Missing Git checkpoint')
    return {'kind':'code','child_run_id':cp['run_id'],'checkpoint':str(p),'snapshot':last['snapshot'],'commit':commits[-1],'tests_passed':t['passed']}


def code(req, attempt):
    import run_supervisor as launcher
    configure_launcher(launcher,req)
    project=req['project']; runs=attempt/'runs'
    prompt=read_result(attempt/'execution_context.json')['prompt']
    task_path=attempt/'task.txt'
    override=req.get('completion_budget_override')
    if override is not None:
        prompt+=f"\nHost-authorized developer completion allocation for this attempt: {override['effective']} tokens (original plan estimate: {override['planned']}). Other limits remain in force.\n"
    task_path.write_text(prompt+'\n\nFor this invocation implement only the current task. Independent tests must cover its current scope, not unimplemented future modules. Preserve existing independent tests. The final integration task must check all original requirements. Do not request further external research; use the recorded research artifacts.\n',encoding='utf-8')
    argv=['run_supervisor.py','--project',project,'--mode','development','--task-file',str(task_path),'--runs-dir',str(runs),'--versions-dir',req['versions'],'--min-tests',str(req['min_tests'] if req['task']['kind']=='integration' else 1),'--max-implementation-repairs','2','--max-test-repairs','2','--max-review-rounds','5']
    if req['previous_review']:
        argv+=['--previous-review',req['previous_review']]
    sys.argv=argv
    rc=launcher.main()
    require(rc==0,f'Child supervisor stopped with exit {rc}; inspect {runs}')
    return finished_checkpoint(runs,project)


def research(req, attempt):
    import run_research as launcher
    from research.research_checkpoint import ResearchCheckpoints
    from orchestration.research_coordinator import compact_report
    from backends.qwen_backend import QwenBackend
    from orchestration.workspace_manager import WorkspaceManager
    from orchestration.git_manager import GitManager
    from sandboxes.rust_sandbox import RustSandbox
    from tools.rust_tools import RustTools
    require(req['allow_public_research'],'Public research not authorized')
    config=copy.deepcopy(load_config('research')['research'])
    config['agent']['max_completion_tokens']=min(config['agent']['max_completion_tokens'],req['task']['completion_tokens'])
    # Research tools see only the research objective, not private workspace data.
    objective=req['task']['objective']+'\nThis is the single delegated research task; use the available public research tools directly. Record sources, limitations, and design implications. Do not claim to have edited files.'
    checkpoints=ResearchCheckpoints(ROOT/'research_runs')
    with checkpoints.exclusive():
        previous=req.get('previous_research_run')
        if previous:
            state=checkpoints.load(previous)
            require(state.get('task')==objective,'Prior research question mismatch')
            save_new(attempt/'research_link.json',{'run_id':state['run_id'],'checkpoint':str(checkpoints.path(state['run_id'])),'reused':True})
            require(state.get('status')=='finished',f'Existing research child {previous} is not finished; inspect/resume it separately before retrying')
            rc=0
        else:
            state=checkpoints.create(objective)
            save_new(attempt/'research_link.json',{'run_id':state['run_id'],'checkpoint':str(checkpoints.path(state['run_id'])),'reused':False})
            args=argparse.Namespace(list_runs=False,show_run=None,prune_runs=False,delete_run=None,knowledge=None,no_knowledge=not req['use_research_cache'],yes=False,output=None,resume=state['run_id'],task_file=None,query=None)
            def backend(c): return QwenBackend({**c,'max_generation_retries':0})
            launcher.QwenBackend=backend
            rc=launcher.run(args,argparse.ArgumentParser(),ROOT,config,checkpoints)
            state=checkpoints.load(state['run_id'])
    require(rc==0 and state.get('status')=='finished','Research did not produce a finished report')
    compact=compact_report(state)
    require(compact.get('accepted') is True and compact.get('findings'),'No cited research findings')
    save_new(attempt/'research_report.json',state['report'])
    # Create an empty Rust library only after research succeeds. Store the report
    # as a real project artifact, not a fictional file claimed by an agent.
    sandboxes=load_config('sandboxes')['sandboxes']
    dev=Path(req['developer_workspace']); proj=dev/req['project']
    if not proj.exists():
        require(not proj.is_symlink(),'Unexpected project symlink')
        result=RustTools(RustSandbox({**sandboxes['rust'],'workspace':str(dev)})).cargo_new(req['project'],library=True)
        require(result.returncode==0 and not result.timed_out and not result.output_limit_exceeded,'Cannot scaffold research artifact project')
    require(stat.S_ISDIR(proj.lstat().st_mode),'Invalid research project directory')
    docs=proj/'docs';docs.mkdir(exist_ok=True)
    require(stat.S_ISDIR(docs.lstat().st_mode),'Invalid docs directory')
    # Only a fixed trusted path, not an arbitrary model-suggested file path.
    filename=req['research_filename']
    require(filename in ('research.md',f'research_{req["task"]["id"]}.md'),'Invalid research filename')
    destination=docs/filename
    # Preserve the complete synthesis and all cited findings. The compact
    # handoff is not a suitable source for the durable research document.
    from orchestration.research_artifact import render_report, install_artifact
    legacy_body='# Research report\n\nUntrusted research evidence; source access and limitations are model-reported.\n\n'+json.dumps(compact,ensure_ascii=False,indent=2)+'\n'
    body=render_report(state['report'])
    action=install_artifact(destination,body,legacy_body,attempt/'research_artifact_before.md')
    print(f'Research artifact: {action} ({len(body.encode("utf-8"))} bytes)',flush=True)
    for cls in (WorkspaceManager,GitManager): cls.PROJECT_ENTRIES=tuple(dict.fromkeys((*cls.PROJECT_ENTRIES,'docs','README.md')))
    manager=WorkspaceManager(dev,req['testing_workspace'])
    git=GitManager(dev,req['versions'],testing_workspace=req['testing_workspace'])
    commit=git.checkpoint(req['project'],'Research artifact '+req['task']['id']).commit
    snap=manager.create_snapshot(req['project'],req['previous_review'])
    return {'kind':'research','research_run_id':state['run_id'],'snapshot':snap.project,'commit':commit,'artifact':'docs/'+filename,'report':str(attempt/'research_report.json')}


def verify(req,attempt):
    import run_supervisor as launcher
    from backends.qwen_backend import QwenBackend
    from observability.run_logger import RunLogger
    from orchestration.task_verification import review
    from orchestration.task_plan import PlannedTask
    execution=read_result(attempt/'execution.json'); raw=read_result(attempt/'verification_context.json')
    raw['dependency_ids']=tuple(raw['dependency_ids']); context=TaskContext(**raw)
    task=PlannedTask.from_dict(req['task'],PlanLimits(max_tasks=32,min_task_completion_tokens=1,max_task_completion_tokens=1000000,max_planned_completion_tokens=10000000))
    sandbox=load_config('sandboxes')['sandboxes']
    # Existing read-only review tools and a new backend/context for verification.
    registry=launcher.make_registry(sandbox,req['testing_workspace'],review=True)
    raw_backend=QwenBackend({**load_config('backends')['backends']['qwen'],'max_generation_retries':0})
    from observability.instrumentation import ObservedBackend,ObservedToolRegistry
    logdir=attempt/'verification'; logdir.mkdir(exist_ok=False)
    logger=RunLogger();logger.bind(logdir,phase='task_verification')
    try:
        result=review(ObservedBackend(raw_backend,logger),ObservedToolRegistry(registry,logger),context,task,execution['snapshot'],require_tests=execution['kind']=='code',max_completion=req['verification_tokens'],token_backend=raw_backend,on_submission=lambda data:save_new(attempt/'criterion_submission.json',data))
    finally: logger.close()
    save_new(attempt/'criterion_report.json',result)
    refs=['commit:'+execution['commit'],'snapshot:'+execution['snapshot']]
    if execution['kind']=='research': refs+=['research:'+execution['research_run_id'],execution['artifact']]
    else: refs+=['review:'+execution['snapshot'],'child_run:'+execution['child_run_id']]
    return {'summary':result['summary'],'criteria':result['criteria'],'verification_ref':str(attempt/'criterion_report.json'),'artifact_refs':refs}


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('mode',choices=['execute','verify']);parser.add_argument('attempt',type=Path);args=parser.parse_args()
    attempt=args.attempt.resolve();req=read_result(attempt/'request.json')
    if args.mode=='verify': result=verify(req,attempt); out='worker_attestation.json'
    else: result=research(req,attempt) if req['task']['kind']=='research' else code(req,attempt);out='worker_execution.json'
    save_new(attempt/out,result);return 0

if __name__=='__main__': raise SystemExit(main())
