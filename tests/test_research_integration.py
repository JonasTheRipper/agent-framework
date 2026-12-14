import json
from pathlib import Path
from types import SimpleNamespace
import pytest
from orchestration.research_coordinator import (ResearchCoordinator, compact_report,
    research_developer_config, with_research_tool, StandaloneResearchRunner)
from enable_research_integration import instrument


def report(status='finished'):
    return {'status': status, 'report': {'summary': 'Summary', 'findings': [
        {'claim':'An evidence-backed example', 'source_ids':['S1'], 'confidence':'high'}],
        'sources':[{'source_id':'S1','title':'Example','url':'https://arxiv.org/abs/1234.56789',
                    'access':'pdf','sections':[{'page':5,'text':'evidence'}]}], 'limitations':[]}}


class Logger:
    def __init__(self, path): self.directory=path; self.events=[]
    def emit(self, kind, **data): self.events.append((kind,data))


class Runner:
    def __init__(self): self.calls=[]; self.states={}
    def __call__(self, question, on_created):
        self.calls.append(question); key=str(len(self.calls)); on_created(key)
        state=report(); self.states[key]=state; return state
    def load(self, run_id): return self.states[run_id]


def test_limit_and_deduplication_across_resume(tmp_path):
    logger=Logger(tmp_path); runner=Runner()
    c=ResearchCoordinator(logger,runner,1)
    answer=c.request('How does action chunking work?')
    assert answer['accepted'] and answer['research_requests_remaining']==0
    assert answer['research_run_id']=='1'
    c=ResearchCoordinator(logger,runner)
    answer=c.request('  how DOES action chunking work?  ')
    assert answer['accepted'] and answer['reused_request']
    assert not c.request('What is temporal ensembling?')['accepted']
    assert len(runner.calls)==1
    assert json.loads((tmp_path/'research_requests.json').read_text())['limit']==1
    assert any(e[0]=='research_request_link' for e in logger.events)


def test_failed_attempt_consumes_budget(tmp_path):
    def fail(q, created): raise RuntimeError('secret details')
    c=ResearchCoordinator(Logger(tmp_path),fail,1)
    a=c.request('What is an action horizon?')
    assert not a['accepted'] and 'secret details' not in str(a)
    assert a['research_requests_remaining']==0
    assert not c.request('What is flow matching?')['accepted']


def test_interrupt_preserves_link_and_recovers_finished_child(tmp_path):
    runner=Runner()
    class Interrupted(Runner):
        def __call__(self,q,created):
            created('1'); self.states['1']=report(); raise KeyboardInterrupt
    runner=Interrupted(); logger=Logger(tmp_path)
    with pytest.raises(KeyboardInterrupt): ResearchCoordinator(logger,runner,1).request('What is flow matching?')
    a=ResearchCoordinator(logger,runner).request('What is flow matching?')
    assert a['accepted'] and a['reused_request'] and a['research_requests_remaining']==0


def test_interrupt_does_not_restart_child(tmp_path):
    class Interrupted(Runner):
        def __call__(self,q,created):
            created('1'); self.states['1']={'status':'paused'}; raise KeyboardInterrupt
    runner=Interrupted(); logger=Logger(tmp_path)
    with pytest.raises(KeyboardInterrupt): ResearchCoordinator(logger,runner,1).request('What is flow matching?')
    a=ResearchCoordinator(logger,runner).request('What is flow matching?')
    assert not a['accepted'] and a['status']=='interrupted'


def test_partial_report_and_unknown_source():
    state=report('partial'); a=compact_report(state)
    assert a['accepted'] and a['status']=='partial' and a['sources'][0]['read_pages']==[5]
    state['report']['findings'][0]['source_ids']=['S99']
    assert not compact_report(state)['accepted']


def test_bounded_report():
    state=report(); state['report']['summary']='x'*100000
    state['report']['findings'][0]['claim']='😀'*100000
    state['report']['sources'][0]['sections'][0]['text']='a'*100000
    a=compact_report(state)
    assert len(json.dumps(a,ensure_ascii=False).encode())<=18000
    assert a['accepted']


def test_recursion_blocked(tmp_path):
    logger=Logger(tmp_path)
    def runner(q, created):
        assert not c.request('Recursive research request')['accepted']
        created('1'); return report()
    c=ResearchCoordinator(logger,runner)
    assert c.request('What is flow matching?')['accepted']


def test_changed_limit_rejected(tmp_path):
    logger=Logger(tmp_path); runner=Runner()
    ResearchCoordinator(logger,runner,1).request('What is flow matching?')
    with pytest.raises(RuntimeError): ResearchCoordinator(logger,runner,2).request('What is temporal ensembling?')


def test_opt_in_and_prompt_preservation(tmp_path):
    from tools.tool_registry import ToolRegistry
    registry=ToolRegistry(); checkpoints=SimpleNamespace(logger=Logger(tmp_path))
    assert with_research_tool(registry,checkpoints,tmp_path,False) is registry
    assert registry.get_schemas()==[]
    assert research_developer_config({'system_prompt':'original'},False)['system_prompt']=='original'
    with_research_tool(registry,checkpoints,tmp_path,True)
    assert [s['function']['name'] for s in registry.get_schemas()]==['request_research']
    assert research_developer_config({'system_prompt':'original'},True)['system_prompt'].startswith('original')


LAUNCHER='''from pathlib import Path
from observability.checkpoints import ObservedCheckpointManager
from observability.instrumentation import ObservedToolRegistry

def main():
    parser = argparse.ArgumentParser()
    args = parser.parse_args()

def run(args, checkpoints, task):
    developer = DeveloperAgent(backend=backend,
        tool_registry=ObservedToolRegistry(make_registry(sandboxes, dev_workspace), checkpoints.logger),
        config=agents["rust_developer"])
    tester = TestingAgent(backend=backend, tool_registry=registry, config=review_config)
'''


def test_installer_preserves_tester_and_idempotent():
    output=instrument(LAUNCHER)
    compile(output,'launcher','exec')
    assert 'tester = TestingAgent(backend=backend, tool_registry=registry, config=review_config)' in output
    assert 'with_research_tool(ObservedToolRegistry(' in output
    assert instrument(output)==output
    with pytest.raises(ValueError): instrument(LAUNCHER.replace('DeveloperAgent','OtherAgent'))


def test_standalone_runner_uses_child_checkpoint_and_lock(tmp_path, monkeypatch):
    import sys
    from research.research_checkpoint import ResearchCheckpoints
    config=tmp_path/'config'; config.mkdir(); (config/'research.yaml').write_text('research: {}\n')
    linked=[]
    def run(args, parser, root, cfg, checkpoints):
        assert linked==[args.resume]
        state=checkpoints.load(args.resume)
        assert state['task']=='What is flow matching?'
        with pytest.raises(RuntimeError):
            with ResearchCheckpoints(root/'research_runs').exclusive(): pass
        state.update(report()); checkpoints.save(state); return 0
    monkeypatch.setitem(sys.modules,'run_research',SimpleNamespace(run=run))
    result=StandaloneResearchRunner(tmp_path)('What is flow matching?',linked.append)
    assert result['status']=='finished' and result['run_id']==linked[0]


def test_manually_resumed_child_can_be_reused(tmp_path):
    class Interrupted(Runner):
        def __call__(self,q,created):
            created('1'); self.states['1']={'status':'paused'}; raise KeyboardInterrupt
    runner=Interrupted(); logger=Logger(tmp_path)
    with pytest.raises(KeyboardInterrupt): ResearchCoordinator(logger,runner,1).request('What is flow matching?')
    c=ResearchCoordinator(logger,runner)
    assert not c.request('What is flow matching?')['accepted']
    runner.states['1']=report()
    assert c.request('What is flow matching?')['accepted']
