"""Atomic research snapshots. Resume starts a fresh model context."""
import fcntl
import json
import os
import re
import tempfile
import shutil
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
from dataclasses import asdict
from reports.research_report import ResearchSource, ResearchExcerpt
from research.pdf_reader import PdfDocument


def session_state(session):
    return {'sources': {k:asdict(v) for k,v in session.sources.items()}, 'documents':session._documents,
            'pdfs':{k:asdict(v) for k,v in session._pdfs.items()},
            'counts':{k:getattr(session,k) for k in ('searches','fetches','document_reads','pdf_fetches')}}


def restore_session(session, state):
    session.reset()
    for key, raw in state['sources'].items():
        source = ResearchSource(**{**raw,'sections':tuple(ResearchExcerpt(**s) for s in raw['sections'])})
        session.sources[key]=source
        session._by_url[source.url]=key
    session._documents.update(state['documents'])
    session._pdfs.update({k:PdfDocument(v['url'],tuple(v['pages']),v['truncated']) for k,v in state['pdfs'].items()})
    for k in ('searches','fetches','document_reads','pdf_fetches'):
        setattr(session,k,state['counts'][k])


class ResearchCheckpoints:
    def __init__(self, root):
        self.root=Path(root)
        self.root.mkdir(parents=True,exist_ok=True,mode=0o700)

    @contextmanager
    def exclusive(self):
        with (self.root/'.lock').open('a') as f:
            try:
                fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError as e:
                raise RuntimeError('Another research process is active') from e
            yield

    def path(self, run_id):
        if not re.fullmatch(r'[0-9]{8}T[0-9]{6}_[a-f0-9]{12}',run_id):
            raise ValueError('Invalid research run ID')
        return self.root/run_id/'checkpoint.json'

    def create(self, task):
        run_id=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')+'_'+uuid4().hex[:12]
        state={'version':1,'run_id':run_id,'task':task,'status':'running','counts':{'iterations':0,'tools':0,'total':0,'completion':0},'session':None,'report':None}
        self.save(state)
        return state

    def save(self,state):
        path=self.path(state['run_id']); path.parent.mkdir(mode=0o700,exist_ok=True)
        fd,tmp=tempfile.mkstemp(dir=path.parent,prefix='.checkpoint-')
        try:
            with os.fdopen(fd,'w',encoding='utf-8') as f:
                json.dump(state,f,ensure_ascii=False); f.flush(); os.fsync(f.fileno())
            os.replace(tmp,path)
            d=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
            try: os.fsync(d)
            finally: os.close(d)
        finally:
            if os.path.exists(tmp): os.unlink(tmp)

    def load(self, run_id):
        state=json.loads(self.path(run_id).read_text(encoding='utf-8'))
        if state['version']!=1 or state['run_id']!=run_id:
            raise ValueError('Invalid checkpoint')
        return state

    def list(self):
        for path in sorted(self.root.glob('*/checkpoint.json'),reverse=True):
            s=self.load(path.parent.name)
            yield {'run_id':s['run_id'],'status':s['status'],'question':s['task'],'counts':s['counts']}

    def delete(self, run_id):
        path=self.path(run_id).parent
        if path.is_symlink() or not (path/'checkpoint.json').is_file():
            raise ValueError('Unknown research checkpoint')
        shutil.rmtree(path)

    def prune_finished(self):
        ids=[s['run_id'] for s in self.list() if s['status']=='finished']
        for run_id in ids: self.delete(run_id)
        return len(ids)
