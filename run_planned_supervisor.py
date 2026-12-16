"""Run a validated plan sequentially, with fresh subprocesses and durable attempts.
Existing run_supervisor.py remains unchanged. Linux, dedicated mounts required.
"""
import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
from orchestration.planned_supervisor import PlannedSupervisor, require, read_result
from orchestration.task_state import TaskStateStore, read_json
from run_planning import load_config, save_new

ROOT=Path(__file__).resolve().parent


def check_mounts(dev,test,storage,*,empty=False):
    dev,test=[Path(p).resolve(strict=True) for p in (dev,test)]
    for path in (dev,test):
        require(path.is_dir() and path.is_mount(),f'Dedicated mounted filesystem required: {path}')
        require(os.access(path,os.W_OK|os.X_OK),f'Workspace is not writable: {path}')
        for host in (ROOT,Path(storage).resolve()):
            require(not host.is_relative_to(path) and not path.is_relative_to(host),'Workspace overlaps host storage')
        if empty:
            require(all(p.name=='lost+found' and p.is_dir() and not p.is_symlink() for p in path.iterdir()),f'New workspace must be empty: {path}')
    require(not dev.is_relative_to(test) and not test.is_relative_to(dev) and dev.stat().st_dev!=test.stat().st_dev,'Use distinct nonnested filesystems for development and testing')
    return dev,test


def check_compatibility():
    import inspect
    import run_supervisor,run_research
    from backends.qwen_backend import QwenBackend
    from observability.run_logger import RunLogger
    from orchestration.research_coordinator import compact_report
    from tools.rust_tools import RustTools
    from orchestration.supervisor_budget import FIELDS
    require(callable(run_supervisor.main) and callable(run_supervisor.load_config),'Missing supervisor launcher interface')
    require('review' in inspect.signature(run_supervisor.make_registry).parameters,'Unsupported registry interface')
    require(all(hasattr(run_supervisor,x) for x in ('WorkspaceManager','GitManager','ObservedCheckpointManager')),'Install Development, Git and Observability updates first')
    require('checkpoints' in inspect.signature(run_research.run).parameters,'Unsupported research launcher')
    require(tuple(FIELDS)==('max_implementation_repairs','max_test_repairs','max_review_rounds'),'Unsupported supervisor budgets')
    # Ensure exact child CLI options exist; --help has no agent side effects.
    proc=subprocess.run([sys.executable,str(ROOT/'run_supervisor.py'),'--help'],cwd=ROOT,capture_output=True,text=True,timeout=30)
    require(proc.returncode==0 and all(x in proc.stdout for x in ('--runs-dir','--versions-dir','--task-file','--mode','--max-implementation-repairs','--max-test-repairs','--max-review-rounds','--previous-review')),'Unsupported supervisor CLI; install prior updates')
    print('Existing launcher interfaces available (no inference executed).')


@contextmanager
def exclusive():
    # Cooperate with the ordinary launcher using its default root; pass this
    # descriptor to workers so a surviving worker retains the lease on parent kill.
    root=ROOT/'runs';root.mkdir(exist_ok=True)
    fd=os.open(root/'.lock',os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW,0o600)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield fd
    finally: os.close(fd)


def workspace_claims(dev, test, state_id, *, create=False, check_available=False, root=None):
    """Host-owned reservation; called only under the global executor lock."""
    import hashlib
    root=ROOT/'task_workspace_claims' if root is None else Path(root)
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    paths=[root/(hashlib.sha256(str(p).encode()).hexdigest()+'.json') for p in (dev,test)]
    if create or check_available:
        require(all(not p.exists() and not p.is_symlink() for p in paths),'Workspace already reserved by another planned run')
        if check_available: return
        for path,mount in zip(paths,(dev,test)):
            save_new(path,{'workspace':str(mount),'state_id':state_id})
    else:
        for path,mount in zip(paths,(dev,test)):
            require(read_result(path)=={'workspace':str(mount),'state_id':state_id},'Workspace ownership mismatch; inspect host reservation')


def resolve_task_budget(spec, scheduler, configured_cap):
    """Explicit, one-attempt override; the immutable plan is untouched."""
    task_id, sep, number = spec.partition('=')
    require(sep and number.isascii() and number.isdecimal() and len(number)<=5,
            '--task-budget requires TASK_ID=INTEGER')
    require(scheduler.next_ready()==task_id and not scheduler.active(),
            'Budget override must target the next ready task')
    task=next(t for t in scheduler.plan.tasks if t.id==task_id)
    require(task.kind in ('implementation','integration'), 'Override only supported for code tasks')
    amount=int(number)
    require(type(configured_cap) is int and task.completion_tokens<amount<=min(configured_cap,60000),
            'Override must exceed planned tokens and remain within configured cap (at most 60000)')
    return {'task_id':task_id,'planned':task.completion_tokens,'effective':amount,'configured_cap':configured_cap}


class ProcessWorker:
    def __init__(self,store,manifest,fd,budget_override=None):
        self.store=store; self.manifest=manifest; self.fd=fd
        self.budget_override=budget_override

    def _invoke(self,mode,attempt):
        rc=subprocess.run([sys.executable,'-u',str(ROOT/'run_planned_worker.py'),mode,str(attempt)],cwd=ROOT,pass_fds=(self.fd,)).returncode
        require(rc==0,f'{mode} worker exited {rc}; inspect {attempt}')
        return read_result(attempt/('worker_execution.json' if mode=='execute' else 'worker_attestation.json'))

    def execute(self,task,context,attempt):
        _,scheduler=self.store.inspect()
        prior=None
        # All completed code tasks contribute their cumulative independent tests,
        # including unrelated siblings: the serial workspace is cumulative.
        for view in scheduler.snapshot():
            if view.status=='completed':
                for ref in view.result['artifact_refs']:
                    if ref.startswith('review:'): prior=ref.split(':',1)[1]
        req={**self.manifest,'task':task.to_dict(),'previous_review':prior}
        if self.budget_override is not None:
            require(self.budget_override['task_id']==task.id,'Budget override task mismatch')
            req['completion_budget_override']=self.budget_override
            print(f"Task {task.id} completion budget: {self.budget_override['planned']} planned -> {self.budget_override['effective']} authorized",flush=True)
        if task.kind=='research':
            previous_links=[]
            for previous in attempt.parent.iterdir():
                link=previous/'research_link.json'
                if previous!=attempt and link.is_file():
                    previous_links.append(read_result(link)['run_id'])
            require(len(set(previous_links))<=1,'Ambiguous prior research child; inspect before retry')
            req['previous_research_run']=previous_links[0] if previous_links else None
            first=next(t.id for t in scheduler.plan.tasks if t.kind=='research')
            req['research_filename']='research.md' if task.id==first else f'research_{task.id}.md'
        save_new(attempt/'request.json',req)
        return self._invoke('execute',attempt)

    def verify(self,task,context,execution,attempt):
        return self._invoke('verify',attempt)


def status(store):
    state,scheduler=store.inspect()
    print(f'Project: {scheduler.plan.project} | State: {state["state_id"]}')
    for v in scheduler.snapshot():
        print(f'{v.id}: {v.status} ({v.attempts}/{scheduler.max_attempts})'+(f' {v.failure}' if v.failure else ''))
    print(f'Completed: {scheduler.completed} | Next: {scheduler.next_ready()}')


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    g=p.add_mutually_exclusive_group(required=True)
    g.add_argument('--check',action='store_true');g.add_argument('--init',type=Path,metavar='PLAN');g.add_argument('--run',action='store_true');g.add_argument('--status',action='store_true');g.add_argument('--retry',metavar='TASK_ID');g.add_argument('--fail-interrupted',metavar='TASK_ID')
    p.add_argument('--state',type=Path);p.add_argument('--developer-workspace',type=Path);p.add_argument('--testing-workspace',type=Path)
    p.add_argument('--allow-public-research',action='store_true');p.add_argument('--use-research-cache',action='store_true')
    p.add_argument('--min-tests',type=int);p.add_argument('--verification-tokens',type=int);p.add_argument('--max-attempts',type=int);p.add_argument('--max-tasks',type=int);p.add_argument('--yes',action='store_true')
    p.add_argument('--extend-attempts',type=int,help='With --retry --yes: explicitly raise the state-wide attempt cap by one, up to five, for an exhausted failed task')
    p.add_argument('--task-budget',metavar='TASK_ID=TOKENS',help='One code-task attempt only; requires --run --max-tasks 1 --yes')
    args=p.parse_args(argv)
    try:
        require(args.task_budget is None or args.run and args.max_tasks==1 and args.yes, '--task-budget requires --run --max-tasks 1 --yes')
        require(args.extend_attempts is None or args.retry and args.yes,'--extend-attempts requires --retry TASK --yes')
        if args.check:
            check_compatibility();return 0
        require(args.state is not None,'--state required')
        store=TaskStateStore(args.state); work=store.path.with_name(store.path.stem+'.execution').resolve();manifest_path=work/'manifest.json'
        require(args.init or not any(v is not None for v in (args.developer_workspace,args.testing_workspace,args.min_tests,args.verification_tokens,args.max_attempts)) and not args.allow_public_research and not args.use_research_cache,'Execution settings are fixed at initialization')
        require(args.max_tasks is None or args.run and args.max_tasks>0,'--max-tasks requires --run and positive value')
        if args.status:
            status(store);return 0
        with exclusive() as fd:
            if args.init:
                check_compatibility()
                require(args.developer_workspace is not None and args.testing_workspace is not None,'Both dedicated workspaces required')
                require(not store.path.exists() and not store.path.is_symlink() and not work.exists(),'Use a new state and execution directory')
                dev,test=check_mounts(args.developer_workspace,args.testing_workspace,work,empty=True)
                require(not store.path.resolve().is_relative_to(dev) and not store.path.resolve().is_relative_to(test),'State must be outside workspaces')
                min_tests=20 if args.min_tests is None else args.min_tests
                verify_tokens=16000 if args.verification_tokens is None else args.verification_tokens
                require(1<=min_tests<=10000 and 1000<=verify_tokens<=60000,'Invalid verification limits')
                _,limits=load_config();envelope=read_json(args.init)
                from run_planning import validate_envelope
                plan=validate_envelope(envelope,limits)
                require(args.allow_public_research or all(t.kind!='research' for t in plan.tasks),'Review research objectives, then explicitly permit public research')
                workspace_claims(dev,test,None,check_available=True)
                work.mkdir(parents=True,mode=0o700,exist_ok=False)
                state=store.initialize(envelope,limits,max_attempts=2 if args.max_attempts is None else args.max_attempts)
                workspace_claims(dev,test,state['state_id'],create=True)
                save_new(manifest_path,{'schema_version':1,'state_id':state['state_id'],'plan_sha256':state['plan_sha256'],'project':plan.project,
                    'developer_workspace':str(dev),'testing_workspace':str(test),'developer_device':dev.stat().st_dev,'testing_device':test.stat().st_dev,
                    'versions':str(work/'versions'),'min_tests':min_tests,'verification_tokens':verify_tokens,
                    'allow_public_research':args.allow_public_research,'use_research_cache':args.use_research_cache})
                status(store);return 0
            manifest=read_result(manifest_path);state,scheduler=store.inspect()
            require(manifest.get('schema_version')==1 and manifest['state_id']==state['state_id'] and manifest['plan_sha256']==state['plan_sha256'] and manifest['project']==scheduler.plan.project,'Execution manifest does not match state')
            dev,test=check_mounts(manifest['developer_workspace'],manifest['testing_workspace'],work)
            workspace_claims(dev,test,state['state_id'])
            # st_dev may legitimately change after reboot. Refuse rather than
            # silently accept a replacement filesystem; operator must inspect.
            require(dev.stat().st_dev==manifest['developer_device'] and test.stat().st_dev==manifest['testing_device'],'Workspace device changed; inspect mounts before any state changes')
            if args.retry or args.fail_interrupted:
                require(args.yes,'Inspect partial files and child checkpoints first; then confirm with --yes')
                task_id=args.retry or args.fail_interrupted
                v=next((v for v in scheduler.snapshot() if v.id==task_id),None)
                require(v is not None,'Unknown task')
                if args.retry:
                    if args.extend_attempts is not None:
                        backup=store.retry_with_extension(task_id,v.attempt_id,args.extend_attempts)
                        print(f'State-wide attempt cap extended to {args.extend_attempts}; original state backed up at {backup}')
                    else:
                        store.transition('retry',task_id=task_id,attempt_id=v.attempt_id)
                else:
                    store.transition('fail',task_id=task_id,attempt_id=v.attempt_id,reason='Operator confirmed interrupted attempt stopped; partial files retained')
                status(store);return 0
            check_compatibility()
            override=None
            if args.task_budget is not None:
                import run_supervisor as launcher
                cap=launcher.load_config('agents')['agents']['rust_developer']['max_completion_tokens']
                override=resolve_task_budget(args.task_budget,scheduler,cap)
            result=PlannedSupervisor(store,work/'attempts',ProcessWorker(store,manifest,fd,override)).run(max_tasks=args.max_tasks)
            status(store)
            return 0 if result=='completed' or args.max_tasks is not None and not any(v.status=='failed' for v in store.inspect()[1].snapshot()) else 2
    except KeyboardInterrupt:
        print('Interrupted. Inspect active attempt and worker state before explicit recovery.',file=sys.stderr);return 130
    except (OSError,ValueError,TypeError,KeyError,RuntimeError,ImportError) as e:
        print(f'Planned supervisor stopped: {e}',file=sys.stderr);return 1

if __name__=='__main__': raise SystemExit(main())
