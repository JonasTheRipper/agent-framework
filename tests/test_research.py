import json
import socket
from unittest.mock import patch
import pytest
from research.abstract_search_provider import SearchResult
from research.network import ResearchError, parse_public_url, public_address
from research.searxng_provider import SearXNGProvider
from research.webpage_reader import WebpageReader, Page, TextExtractor
from tools.research_tools import ResearchTools, create_research_tools
from tools.tool_registry import ToolRegistry
from agents.research_agent import ResearchAgent
from backends.abstract_backend import ModelResponse


class Provider:
    def search(self, query, *, category='general'):
        return [SearchResult('Rust', 'https://doc.rust-lang.org/book/', 'Ownership')]


class Reader:
    def allows(self, url):
        return True
    def fetch(self, url):
        return Page('Ownership rules', False)


@pytest.mark.parametrize('url', ['http://doc.rust-lang.org/', 'https://127.0.0.1/', 'https://user@doc.rust-lang.org/', 'https://doc.rust-lang.org:8443/', 'file:///etc/passwd', 'https://doc.rust-lang.org\\@example.org/'])
def test_invalid_urls(url):
    with pytest.raises(ResearchError):
        parse_public_url(url)


def test_private_dns_blocked():
    with patch('research.network.socket.getaddrinfo', return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('192.168.1.1',443))]):
        with pytest.raises(ResearchError):
            public_address('doc.rust-lang.org')


def test_public_dns_accepted():
    with patch('research.network.socket.getaddrinfo', return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, '', ('8.8.8.8',443))]):
        assert public_address('doc.rust-lang.org') == '8.8.8.8'


def test_allowlist_exact_match():
    reader = WebpageReader(['doc.rust-lang.org'])
    assert reader.allows('https://doc.rust-lang.org/book/')
    with patch('research.webpage_reader.public_address') as resolve:
        with pytest.raises(ResearchError):
            reader.fetch('https://doc.rust-lang.org.evil.example/')
        resolve.assert_not_called()


def test_html_extraction():
    parser = TextExtractor()
    parser.feed('<h1>Title</h1><script>hidden</script><p>A &amp; B</p>')
    assert parser.text() == 'Title\nA & B'


def test_search_provider_bounds_and_filtering():
    body = json.dumps({'results': [{'title':'Rust','url':'https://doc.rust-lang.org/book/','content':'text'}, {'url':'file:///etc/passwd'}, {'url':'https://doc.rust-lang.org/book/'}]}).encode()
    with patch('research.searxng_provider.read_response', return_value=(body,'application/json','utf-8')) as request:
        results = SearXNGProvider().search('a & b')
        assert len(results) == 1
        assert 'q=a+%26+b' in request.call_args.args[1]
        assert request.call_args.args[0].host == '127.0.0.1'


def test_source_ids_deduplicate_and_fetch_cache():
    session = ResearchTools(Provider(), Reader())
    assert session.search_web('one')['results'][0]['source_id'] == 'S1'
    assert session.search_web('two')['results'][0]['source_id'] == 'S1'
    assert session.fetch_webpage('S1')['source']['access'] == 'page'
    assert session.fetch_webpage('S1')['source']['excerpt'] == 'Ownership rules'
    assert session.fetches == 1
    assert 'error' in session.fetch_webpage('S99')


def test_budgets():
    session = ResearchTools(Provider(), Reader(), max_searches=1, max_fetches=0)
    session.search_web('one')
    assert 'error' in session.search_web('two')
    assert 'error' in session.fetch_webpage('S1')


def test_registry_has_no_execution_tools():
    registry = ToolRegistry()
    for tool in create_research_tools(ResearchTools(Provider(), Reader())):
        registry.register(tool)
    assert {s['function']['name'] for s in registry.get_schemas()} == {'search_web','search_documentation','search_papers','fetch_webpage','search_in_page','read_page_section'}


class FakeBackend:
    def __init__(self, responses):
        self.responses = iter(responses)
    def generate(self, messages, tools=None):
        return next(self.responses)


def response(name=None, args=None, id='call'):
    msg = {'role':'assistant','content':'' if name else 'Done.'}
    if name:
        msg['tool_calls'] = [{'id':id,'type':'function','function':{'name':name,'arguments':json.dumps(args)}}]
    return ModelResponse(message=msg, finish_reason='tool_calls' if name else 'stop', usage={'prompt_tokens':10,'completion_tokens':5,'total_tokens':15}, timings={})


def make_agent(responses=()):
    return ResearchAgent(FakeBackend(responses), ToolRegistry(), {'system_prompt':'Research','max_iterations':20,'max_tool_calls':30,'max_total_tokens':10000,'max_completion_tokens':10000,'require_approval':False}, ResearchTools(Provider(),Reader()))


def finding(sid='S1', confidence='high'):
    return {'claim':'Rust uses ownership','source_ids':[sid],'confidence':confidence}


def test_structured_report_roundtrip():
    agent = make_agent([response('search_web',{'query':'Rust'},'search'),response('fetch_webpage',{'source_id':'S1'},'fetch'),response('submit_research_report',{'summary':'Rust','findings':[finding()],'limitations':[]},'report'),response()])
    report = agent.run_report('Explain Rust')
    assert report.question == 'Explain Rust'
    assert report.sources[0].url == 'https://doc.rust-lang.org/book/'
    assert report.findings[0].source_ids == ('S1',)
    assert json.loads(json.dumps(report.to_dict()))['sources'][0]['access'] == 'page'


def test_unknown_source_and_snippet_confidence():
    agent = make_agent()
    assert 'error' in agent._submit_report('Rust',[finding()],[])
    agent.research_tools.search_web('Rust')
    assert 'error' in agent._submit_report('Rust',[finding()],[])
    assert agent._submit_report('Rust',[finding(confidence='medium')],[]) == {'accepted':True}


def test_missing_final_report():
    agent = make_agent([response()])
    with pytest.raises(RuntimeError, match='report'):
        agent.run_report('Rust')


def test_http_redirect_rejected_and_connection_closed():
    from research.network import read_response
    from unittest.mock import MagicMock
    conn = MagicMock()
    conn.getresponse.return_value.status = 302
    with pytest.raises(ResearchError, match='redirects'):
        read_response(conn,'/',max_bytes=1024,timeout=1,allowed_types=('text/html',))
    conn.close.assert_called_once()


def test_research_agent_rejects_reused_registry():
    registry = ToolRegistry()
    registry.register(create_research_tools(ResearchTools(Provider(),Reader()))[0])
    with pytest.raises(ValueError, match='empty ToolRegistry'):
        ResearchAgent(FakeBackend([]),registry,{},ResearchTools(Provider(),Reader()))


def test_http_body_limit():
    from research.network import read_response
    from unittest.mock import MagicMock
    conn = MagicMock()
    r = conn.getresponse.return_value
    r.status = 200
    r.headers.get_content_type.return_value = 'text/html'
    r.headers.get.return_value = 'identity'
    r.getheader.return_value = None
    r.read1.return_value = b'x'*1025
    with pytest.raises(ResearchError, match='size limit'):
        read_response(conn,'/',max_bytes=1024,timeout=1,allowed_types=('text/html',))
    conn.close.assert_called_once()
