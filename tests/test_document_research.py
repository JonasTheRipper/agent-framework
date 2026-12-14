from unittest.mock import patch
import pytest
from research.webpage_reader import WebpageReader, Page
from research.network import ResearchError
from research.abstract_search_provider import SearchResult
from tools.research_tools import ResearchTools

class Provider:
    def search(self, query, *, category='general'):
        return [SearchResult('Rust', 'https://doc.rust-lang.org/book/', 'snippet')]

class Reader:
    calls = 0
    def allows(self, url): return True
    def fetch(self, url):
        self.calls += 1
        text = 'a' * 15000 + '\nAllocation behavior\n' + 'β' * 200
        return Page(text[:12000], True, text)

def session(**kwargs):
    s = ResearchTools(Provider(), Reader(), **kwargs)
    s.search_web('Rust')
    return s

def test_fetch_keeps_document_but_only_returns_preview():
    s = session()
    r = s.fetch_webpage('S1')
    assert len(r['source']['excerpt']) == 12000
    assert r['document_chars'] > 15000
    assert 'Allocation behavior' not in str(r)
    assert s.fetch_webpage('S1') == r
    assert s.reader.calls == 1

def test_search_past_preview_and_record_evidence():
    s = session(); s.fetch_webpage('S1')
    r = s.search_in_page('S1','allocation BEHAVIOR',100)
    assert r['matches'][0]['match_start'] == 15001
    assert 'Allocation behavior' in r['matches'][0]['text']
    assert s.sources['S1'].sections[0].text == r['matches'][0]['text']
    assert s.reader.calls == 1
    s.search_in_page('S1','allocation BEHAVIOR',100)
    assert len(s.sources['S1'].sections) == 1
    assert 'sections' not in s.fetch_webpage('S1')['source']

def test_section_pagination_and_unicode():
    s = session(); s.fetch_webpage('S1')
    r = s.read_page_section('S1',15021,20)
    assert r['section']['text'] == 'β'*20
    assert r['next_start'] == 15041
    assert s.read_page_section('S1',15041,6000)['next_start'] is None
    assert 'error' in s.read_page_section('S1',99999)

def test_literal_and_match_limit():
    s = session(); s.fetch_webpage('S1')
    assert s.search_in_page('S1','.*')['matches'] == []
    assert len(s.search_in_page('S1','aaa')['matches']) == 3

def test_no_fetch_or_unknown_id():
    s = session()
    assert 'error' in s.search_in_page('S1','abc')
    assert 'error' in s.read_page_section('S99',0)
    assert s.reader.calls == 0

def test_budget_and_reset():
    s = session(max_document_reads=1); s.fetch_webpage('S1')
    s.search_in_page('S1','behavior')
    assert 'error' in s.read_page_section('S1',0)
    s.reset(); s.search_web('again')
    assert 'error' in s.read_page_section('S1',0)
    assert s.document_reads == 0
    assert s.sources['S1'].sections == ()

def test_input_bounds():
    s = session(); s.fetch_webpage('S1')
    for query, n in [('',600),('a',9999),('a'*201,600)]:
        assert 'error' in s.search_in_page('S1',query,n)
    for start,length in [(-1,5),(0,6001),(0,0),(False,5)]:
        assert 'error' in s.read_page_section('S1',start,length)
    assert s.document_reads == 0

def test_reader_extracts_full_bounded_response():
    r = WebpageReader(['doc.rust-lang.org'],max_chars=100)
    with patch('research.webpage_reader.public_address',return_value='8.8.8.8'), patch('research.webpage_reader.read_response',return_value=(b'<p>'+b'a'*500+b'</p>','text/html','utf-8')):
        p = r.fetch('https://doc.rust-lang.org/book/')
    assert len(p.text)==100 and len(p.document)==500 and p.truncated

def test_reader_does_not_bypass_network_restrictions():
    r = WebpageReader(['doc.rust-lang.org'])
    with patch('research.webpage_reader.public_address') as resolve:
        with pytest.raises(ResearchError): r.fetch('https://example.com/')
        resolve.assert_not_called()

def test_report_serializes_only_returned_sections():
    from reports.research_report import ResearchReport, ResearchFinding
    s = session(); s.fetch_webpage('S1')
    s.search_in_page('S1','Allocation behavior',100)
    report = ResearchReport('Question','Summary',(ResearchFinding('Claim',('S1',),'medium'),),(s.sources['S1'],),())
    data = report.to_dict()['sources'][0]
    assert 'Allocation behavior' in data['sections'][0]['text']
    assert 'document' not in data
    assert len(data['excerpt']) == 12000

def test_failed_fetch_does_not_create_document():
    s = session()
    with patch.object(s.reader,'fetch',side_effect=ResearchError('blocked')):
        assert 'error' in s.fetch_webpage('S1')
    assert 'error' in s.search_in_page('S1','Allocation')
    assert s.sources['S1'].access == 'snippet'
    assert s.fetches == 1
