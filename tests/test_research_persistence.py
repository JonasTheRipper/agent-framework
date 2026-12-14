import json
from unittest.mock import patch
import pytest
from research.knowledge_store import KnowledgeStore
from research.research_checkpoint import ResearchCheckpoints,session_state,restore_session
from tools.research_tools import ResearchTools
from agents.research_agent import ResearchAgent
from tools.tool_registry import ToolRegistry
from test_research import Provider,Reader,FakeBackend,response,finding
from test_pdf_research import session as pdf_session


def store(tmp_path, **kwargs):
    return KnowledgeStore(tmp_path/'kb.sqlite3',max_mib=8,**kwargs)


def agent(responses, session=None, **config):
    settings={'system_prompt':'Research','max_iterations':10,'max_tool_calls':10,'max_total_tokens':10000,'max_completion_tokens':10000,'require_approval':False,**config}
    return ResearchAgent(FakeBackend(responses),ToolRegistry(),settings,session or ResearchTools(Provider(),Reader()))


def report_response():
    return response('submit_research_report',{'summary':'Rust','findings':[finding(confidence='medium')],'limitations':[]},'report')


def test_knowledge_persists_fts_and_clear(tmp_path):
    k=store(tmp_path); url='https://doc.rust-lang.org/book/'
    assert k.put('html',url,'Rust',{'text':'Ownership and borrowing'})
    other=store(tmp_path)
    assert other.search('borrowing')[0]['url']==url
    assert other.get('html',url)[0]['text']=='Ownership and borrowing'
    other.clear()
    assert other.stats()['documents']==0 and other.search('ownership')==[]
    assert other.get('html',url) is None


def test_knowledge_max_entries_and_ttl(tmp_path):
    k=store(tmp_path,max_entries=1,ttl_days=1)
    with patch('research.knowledge_store.time.time',return_value=100000):
        k.put('html','https://doc.rust-lang.org/a','A',{'text':'hello'})
        k.put('html','https://doc.rust-lang.org/b','B',{'text':'world'})
        assert k.stats()['documents']==1
        assert k.get('html','https://doc.rust-lang.org/a') is None
    with patch('research.knowledge_store.time.time',return_value=200000):
        assert not k.search('world'); k.compact(); assert k.stats()['documents']==0


def test_cache_reuse_and_read_evidence(tmp_path):
    k=store(tmp_path)
    s=ResearchTools(Provider(),Reader(),knowledge=k)
    s.search_web('Rust'); s.fetch_webpage('S1')
    t=ResearchTools(Provider(),Reader(),knowledge=k)
    assert t.search_knowledge('Ownership')['results'][0]['source_id']=='S1'
    assert t.sources['S1'].access=='snippet'
    with patch.object(t.reader,'fetch',side_effect=AssertionError('network')):
        assert t.fetch_webpage('S1')['source']['access']=='page'
    assert t.sources['S1'].retrieved_at==s.sources['S1'].retrieved_at


def test_pdf_cache_reuse(tmp_path):
    k=store(tmp_path); s=pdf_session(knowledge=k); s.fetch_pdf('S1')
    t=pdf_session(knowledge=k)
    with patch.object(t.pdf_reader,'fetch',side_effect=AssertionError('network')):
        assert t.fetch_pdf('S1')['pages_extracted']==4
    assert t.read_pdf_page('S1',4)['section']['page']==4


def test_checkpoint_keeps_ids_pages_and_counts(tmp_path):
    s=pdf_session(); s.fetch_pdf('S1'); s.read_pdf_page('S1',4)
    cp=ResearchCheckpoints(tmp_path); state=cp.create('question'); state['session']=session_state(s); cp.save(state)
    t=pdf_session(); restore_session(t,cp.load(state['run_id'])['session'])
    assert t.pdf_fetches==1 and t.document_reads==1
    assert t.sources['S1']==s.sources['S1']
    assert t._pdfs['S1'].pages[2]==''
    assert t.search_papers('same')['results'][0]['source_id']=='S1'


def test_resume_preserves_work_and_counts(tmp_path):
    cp=ResearchCheckpoints(tmp_path); state=cp.create('Rust')
    a=agent([response('search_web',{'query':'Rust'},'search')])
    with pytest.raises(StopIteration): a.run_report('Rust',checkpoints=cp,state=state)
    saved=cp.load(state['run_id']); assert saved['status']=='paused' and saved['counts']['tools']==1
    b=agent([report_response()]); report=b.run_report('Rust',checkpoints=cp,state=saved)
    assert report.sources[0].source_id=='S1'
    assert cp.load(state['run_id'])['counts']['tools']==2
    assert saved['status']=='finished'


def test_budget_forces_report_only(tmp_path):
    cp=ResearchCheckpoints(tmp_path); state=cp.create('Rust')
    a=agent([response('search_web',{'query':'Rust'},'search'),report_response()],max_tool_calls=3)
    original=a._research_backend.generate; offered=[]
    def generate(messages,tools=None):
        offered.append([x['function']['name'] for x in tools]); return original(messages,tools)
    a._research_backend.generate=generate
    r=a.run_report('Rust',checkpoints=cp,state=state)
    assert offered[1]==['submit_research_report']
    assert state['status']=='partial' and r.findings and 'budget' in r.limitations[-1]


def test_invalid_final_calls_not_executed_and_fallback():
    a=agent([response('search_web',{'query':'Rust'},'search'),response('search_web',{'query':'other'},'bad'),response()],max_tool_calls=3)
    r=a.run_report('Rust')
    assert not r.findings and len(r.sources)==1 and a.research_tools.searches==1


def test_prune_does_not_remove_paused(tmp_path):
    cp=ResearchCheckpoints(tmp_path); a=cp.create('a'); b=cp.create('b'); a['status']='finished';cp.save(a)
    assert cp.prune_finished()==1 and cp.load(b['run_id'])['task']=='b'
    with pytest.raises(ValueError): cp.delete('../bad')


def test_control_chars_removed_from_pdf():
    from research.pdf_reader import PodmanPdfExtractor
    pages,_=PodmanPdfExtractor('sha256:'+'a'*64).parse_output(b'Hello\x01world\nNext\f\fEnd\f')
    assert pages==('Hello world\nNext','','End')
