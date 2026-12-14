import json
from unittest.mock import patch
import pytest
from research.pdf_reader import PdfReader, PdfDocument, PodmanPdfExtractor, pdf_url
from research.network import ResearchError
from research.abstract_search_provider import SearchResult
from research.webpage_reader import Page
from tools.research_tools import ResearchTools, create_research_tools

IMAGE = 'sha256:' + 'a'*64

class Provider:
    def search(self, query, *, category='general'):
        return [SearchResult('Paper','https://arxiv.org/abs/2506.07339v1','abstract')]

class Reader:
    def allows(self,url): return True
    def fetch(self,url): return Page('Abstract',False,'Abstract')

class PDF:
    calls = 0
    def fetch(self,url):
        self.calls += 1
        return PdfDocument(pdf_url(url),('Abstract','Methods: action horizon 50','', 'Results: latency 300 ms'),False)


def session(**kwargs):
    s=ResearchTools(Provider(),Reader(),pdf_reader=PDF(),**kwargs)
    s.search_papers('robotics')
    return s


@pytest.mark.parametrize('url', ['https://arxiv.org/abs/2506.07339v1','https://arxiv.org/html/2506.07339v1','https://arxiv.org/pdf/2506.07339v1.pdf'])
def test_arxiv_pdf_mapping(url):
    assert pdf_url(url)=='https://arxiv.org/pdf/2506.07339v1'


def test_pdf_allowlist_before_dns():
    r=PdfReader(['arxiv.org'],PDF())
    with patch('research.pdf_reader.public_address') as resolve:
        with pytest.raises(ResearchError,match='allowlist'): r.fetch('https://example.org/a.pdf')
        resolve.assert_not_called()


def test_download_checks_mime_and_magic():
    r=PdfReader(['arxiv.org'],PodmanPdfExtractor(IMAGE))
    with patch('research.pdf_reader.public_address',return_value='8.8.8.8'),patch('research.pdf_reader.read_response',return_value=(b'not pdf','application/pdf','utf-8')) as request:
        with pytest.raises(ResearchError,match='header'): r.fetch('https://arxiv.org/abs/2506.07339')
        assert request.call_args.args[1]=='/pdf/2506.07339'
        assert request.call_args.kwargs['allowed_types']==('application/pdf',)


def test_download_hands_bytes_to_extractor():
    e=PodmanPdfExtractor(IMAGE)
    with patch('research.pdf_reader.public_address',return_value='8.8.8.8'),patch('research.pdf_reader.read_response',return_value=(b'%PDF-test','application/pdf','utf-8')),patch.object(e,'extract',return_value=(('Page 1',),False)) as extract:
        doc=PdfReader(['arxiv.org'],e).fetch('https://arxiv.org/abs/2506.07339')
        extract.assert_called_once_with(b'%PDF-test')
        assert doc.pages==('Page 1',)


def test_page_numbers_keep_empty_pages_and_limit():
    e=PodmanPdfExtractor(IMAGE,max_pages=3)
    assert e.parse_output(b'First\f\fThird\fFourth\f') == (('First','','Third'),True)
    with pytest.raises(ResearchError,match='no extracted text'): e.parse_output(b'\f\f')


def test_requires_pinned_image():
    with pytest.raises(ValueError): PodmanPdfExtractor('debian:latest')


def test_pdf_cached_and_evidence_has_physical_page():
    s=session()
    r=s.fetch_pdf('S1'); assert r['pages_extracted']==4
    assert s.fetch_pdf('S1')==r and s.pdf_reader.calls==1
    hit=s.search_in_pdf('S1','LATENCY',100)['matches'][0]
    assert hit['page']==4 and '300 ms' in hit['text']
    assert s.sources['S1'].sections[0].page==4
    assert s.sources['S1'].pdf_url=='https://arxiv.org/pdf/2506.07339v1'
    assert s.sources['S1'].access=='pdf'
    assert s.read_pdf_page('S1',2,0,7)['section']['text']=='Methods'
    assert 'error' in s.read_pdf_page('S1',3)


def test_pdf_and_html_can_coexist():
    s=session(); s.fetch_pdf('S1'); s.fetch_webpage('S1')
    assert s.sources['S1'].access=='pdf'
    assert s.read_page_section('S1',0)['section']['page'] is None
    assert s.read_pdf_page('S1',2)['section']['page']==2
    assert s.sources['S1'].pdf_pages==4


def test_budgets_and_reset():
    s=session(max_pdf_fetches=1,max_document_reads=1)
    assert 'error' in s.fetch_pdf('S99') and s.pdf_fetches==0
    assert 'error' not in s.fetch_pdf('S1')
    s.read_pdf_page('S1',1)
    assert 'error' in s.search_in_pdf('S1','results')
    s.reset(); s.search_papers('another')
    assert 'error' in s.read_pdf_page('S1',1) and s.pdf_fetches==0


def test_failed_pdf_fetch_does_not_mark_read():
    s=session()
    with patch.object(s.pdf_reader,'fetch',side_effect=ResearchError('blocked')):
        assert 'error' in s.fetch_pdf('S1')
    assert s.sources['S1'].access=='snippet'
    assert 'error' in s.read_pdf_page('S1',1)


def test_tools_only_enabled_when_configured():
    names={t.name for t in create_research_tools(session())}
    assert {'fetch_pdf','search_in_pdf','read_pdf_page'} <= names
    assert 'fetch_pdf' not in {t.name for t in create_research_tools(ResearchTools(Provider(),Reader()))}


def test_pdf_report_records_only_read_passages():
    from reports.research_report import ResearchReport, ResearchFinding
    s=session(); s.fetch_pdf('S1'); s.read_pdf_page('S1',2)
    r=ResearchReport('q','s',(ResearchFinding('claim',('S1',),'medium'),),(s.sources['S1'],),())
    src=json.loads(json.dumps(r.to_dict()))['sources'][0]
    assert src['sections'][0]['page']==2
    assert 'Results: latency' not in json.dumps(src)


def test_extractor_command_and_bounded_output(monkeypatch):
    import subprocess
    import sys
    import research.pdf_reader as module
    real_popen = subprocess.Popen
    commands=[]
    cleanups=[]
    def fake_popen(command, **kwargs):
        commands.append(command)
        # Exercise the actual bounded reader with a benign simulated child.
        return real_popen([sys.executable,'-c','import sys; sys.stdin.buffer.read(); sys.stdout.buffer.write(b"A\\fB\\f")'],**kwargs)
    monkeypatch.setattr(module.subprocess,'Popen',fake_popen)
    monkeypatch.setattr(module.subprocess,'run',lambda cmd,**kw: cleanups.append(cmd))
    assert PodmanPdfExtractor(IMAGE).extract(b'%PDF-fixture') == (('A','B'),False)
    assert '--network=none' in commands[0] and '--read-only' in commands[0]
    assert '--pull=never' in commands[0] and '--cap-drop=ALL' in commands[0]
    assert '-v' not in commands[0] and '--volume' not in commands[0]
    assert cleanups[0][:4] == ['podman','rm','-f','--ignore']


def test_extractor_rejects_excess_output(monkeypatch):
    import subprocess
    import sys
    import research.pdf_reader as module
    real_popen=subprocess.Popen
    monkeypatch.setattr(module.subprocess,'Popen',lambda cmd,**kw: real_popen([sys.executable,'-c','import sys; sys.stdout.buffer.write(b"a"*8192)'],**kw))
    monkeypatch.setattr(module.subprocess,'run',lambda *a,**kw: None)
    with pytest.raises(ResearchError,match='size limit'):
        PodmanPdfExtractor(IMAGE,max_output=4096).extract(b'%PDF-fixture')
