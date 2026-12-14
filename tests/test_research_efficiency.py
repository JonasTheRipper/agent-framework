import json
from research.budget import ResearchBudget
from research.document_search import keyword_matches
from research.research_checkpoint import ResearchCheckpoints
from observability.run_logger import RunLogger
from agents.research_agent import ResearchAgent
from tools.tool_registry import ToolRegistry
from tools.research_tools import ResearchTools
from test_research import Provider, Reader, FakeBackend, response
from test_research_persistence import agent, report_response, store
from test_pdf_research import session as pdf_session


def config(**kw):
    return dict(max_iterations=32,max_tool_calls=48,max_total_tokens=600000,
                max_completion_tokens=18000,system_prompt='Research',require_approval=False,**kw)


def test_urgency_reserves_and_threshold():
    counts = dict(iterations=10,tools=39,total=120000,completion=2000)
    b = ResearchBudget(config(), counts)
    status = b.status()
    assert status['urgency']=='high'
    assert status['remaining']['tools']==9
    assert status['research_remaining']['tools']==7
    counts['tools']=46
    assert b.should_finalize() and b.status(final=True)['urgency']=='critical'
    assert b.status(final=True)['phase']=='report_only'
    assert b.status(final=True)['remaining']['tools']==2
    assert b.status(final=True)['research_remaining']['tools']==0


def test_fresh_budget_status_no_accumulation():
    a=agent([response('search_web',{'query':'Rust'},'search'),report_response()])
    original=a._research_backend.generate; offered=[]
    def generate(messages, tools=None):
        assert sum(m.get('content','').count('FRAMEWORK_BUDGET (host status') for m in messages)==1
        offered.append(json.loads(messages[-1]['content'].split('FRAMEWORK_BUDGET (host status, not source evidence):\n')[-1]))
        return original(messages,tools)
    a._research_backend.generate=generate
    a.run_report('Rust')
    assert offered[0]['remaining']['tools']==10 and offered[1]['remaining']['tools']==9
    assert offered[1]['local_remaining']['searches']==7
    assert not any('FRAMEWORK_BUDGET (host status' in m.get('content','') for m in a.messages)


def test_resume_budget_status_and_report_only(tmp_path):
    cp=ResearchCheckpoints(tmp_path); state=cp.create('Rust')
    a=agent([response('search_web',{'query':'Rust'},'search')])
    try: a.run_report('Rust',checkpoints=cp,state=state)
    except StopIteration: pass
    saved=cp.load(state['run_id'])
    b=agent([report_response()], max_tool_calls=3)
    original=b._research_backend.generate
    def generate(messages, tools=None):
        status=json.loads(messages[-1]['content'].split('FRAMEWORK_BUDGET (host status, not source evidence):\n')[-1])
        assert status['phase']=='report_only' and status['remaining']['tools']==2
        assert status['local_remaining']['searches']==7
        assert [x['function']['name'] for x in tools]==['submit_research_report']
        return original(messages,tools)
    b._research_backend.generate=generate
    b.run_report('Rust',checkpoints=cp,state=saved)
    assert saved['status']=='partial'


def test_keyword_search_ranks_multiple_terms_and_keeps_offsets():
    pages={1:'Flow only.',2:'β '*200+'Flow\nmatching using an action expert.',3:'action alone'}
    hits=keyword_matches(pages.items(),'flow matching action expert',100)
    assert hits[0]['page']==2 and len(hits[0]['matched_terms'])==4
    assert pages[2][hits[0]['match_start']:].startswith('Flow')
    assert len(hits)<=3


def test_keyword_unicode_and_punctuation():
    assert keyword_matches([(1,'Straße und Überprüfung')],'Straße Überprüfung',100)[0]['matched_terms']==['strasse','überprüfung']
    assert keyword_matches([(1,'Anything')],'.*',100)==[]


def test_keyword_pdf_page_filter_and_original_evidence():
    s=pdf_session(); s.fetch_pdf('S1')
    result=s.search_in_pdf('S1','horizon action',100,mode='keywords',page=2)
    hit=result['matches'][0]; assert hit['page']==2
    assert hit['text']==s._pdfs['S1'].pages[1][hit['start']:hit['end']]
    assert s.sources['S1'].sections[-1].page==2
    assert s.search_in_pdf('S1','latency',100,mode='literal',page=2)['matches']==[]
    assert 'error' in s.search_in_pdf('S1','latency',100,page=99)


def test_keyword_html_and_tool_schemas():
    s=ResearchTools(Provider(),Reader()); s.search_web('Rust'); s.fetch_webpage('S1')
    hit=s.search_in_page('S1','rules ownership',100,mode='keywords')['matches'][0]
    assert hit['text']=='Ownership rules'
    a=agent([],s); schema=next(x for x in a._research_registry.get_schemas() if x['function']['name']=='search_in_page')
    assert schema['function']['parameters']['properties']['mode']['enum']==['literal','keywords']


def test_logger_records_usage_without_prompt_and_clamps_raw_backend(tmp_path):
    logger=RunLogger(); logger.bind(tmp_path,'research')
    backend=FakeBackend([response('search_web',{'query':'Rust'},'search'),report_response()]); backend.max_tokens=30000
    original=backend.generate
    def generate(messages,tools=None):
        assert backend.max_tokens<=18000
        return original(messages,tools)
    backend.generate=generate
    a=ResearchAgent(backend,ToolRegistry(),config(),ResearchTools(Provider(),Reader()),logger=logger)
    a.run_report('SecretExampleNeverLogged'); logger.close()
    metrics=json.loads((tmp_path/'metrics.json').read_text()); events=(tmp_path/'events.jsonl').read_text()
    assert metrics['model_responses']==2 and metrics['tool_results']==2
    assert metrics['latest_checkpoint']['status']=='finished'
    assert 'research_budget' in events and 'SecretExampleNeverLogged' not in events
    assert backend.max_tokens==30000


def test_cache_lookup_events_distinguish_hit_from_miss(tmp_path):
    k=store(tmp_path); logger=RunLogger(); logger.bind(tmp_path,'research')
    for _ in range(2):
        s=ResearchTools(Provider(),Reader(),knowledge=k); s.observer=logger.emit
        s.search_web('Rust'); s.fetch_webpage('S1')
    logger.close()
    outcomes=[e['data']['outcome'] for e in logger.events if e['type']=='research_cache_lookup']
    assert outcomes==['miss','hit']
