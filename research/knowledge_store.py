"""Bounded local cache of extracted public documents, not executable content."""
import json
import sqlite3
import time
import re
from pathlib import Path
from contextlib import closing


class KnowledgeStore:
    def __init__(self, path, *, max_mib=128, ttl_days=30, max_entries=256):
        if not 8 <= max_mib <= 4096 or not 1 <= ttl_days <= 3650 or not 1 <= max_entries <= 10000:
            raise ValueError('Invalid knowledge limits')
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.limit = int(max_mib * 1024**2)
        self.ttl = ttl_days*86400
        self.max_entries = max_entries
        with closing(self.connect()) as db, db:
            db.executescript('''CREATE TABLE IF NOT EXISTS documents(id INTEGER PRIMARY KEY, kind TEXT, url TEXT, title TEXT, payload TEXT, retrieved REAL, used REAL, size INTEGER, UNIQUE(kind,url));
                CREATE VIRTUAL TABLE IF NOT EXISTS document_search USING fts5(title, body, tokenize='unicode61');''')
        self.prune()

    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA journal_mode=DELETE')
        db.execute('PRAGMA synchronous=FULL')
        page_size = db.execute('PRAGMA page_size').fetchone()[0]
        db.execute(f'PRAGMA max_page_count={self.limit//page_size}')
        return db

    @staticmethod
    def _delete(db, ids):
        for rowid in ids:
            db.execute('DELETE FROM document_search WHERE rowid=?', (rowid,))
            db.execute('DELETE FROM documents WHERE id=?', (rowid,))

    def _prune(self, db):
        self._delete(db, [r[0] for r in db.execute('SELECT id FROM documents WHERE retrieved<?', (time.time()-self.ttl,))])
        rows = list(db.execute('SELECT id,size FROM documents ORDER BY used DESC,id DESC'))
        size = 0
        for index, row in enumerate(rows):
            size += row['size']
            # Leave space for the FTS index and SQLite overhead.
            if index >= self.max_entries or size > self.limit//3:
                self._delete(db, [row['id']])

    def prune(self):
        with closing(self.connect()) as db, db:
            self._prune(db)

    def put(self, kind, url, title, payload, *, retrieved=None):
        if kind not in ('html','pdf'):
            raise ValueError('Unknown document type')
        data = json.dumps(payload, ensure_ascii=False)
        size = len(data.encode())
        if size > self.limit//3:
            return False
        body = payload['text'] if kind == 'html' else '\n'.join(payload['pages'])
        try:
            with closing(self.connect()) as db, db:
                self._delete(db, [r[0] for r in db.execute('SELECT id FROM documents WHERE kind=? AND url=?',(kind,url))])
                # Evict before inserting to reduce SQLITE_FULL failures.
                self._prune(db)
                now = time.time()
                cur = db.execute('INSERT INTO documents(kind,url,title,payload,retrieved,used,size) VALUES(?,?,?,?,?,?,?)',(kind,url,title,data,now if retrieved is None else retrieved,now,size))
                db.execute('INSERT INTO document_search(rowid,title,body) VALUES(?,?,?)',(cur.lastrowid,title,body))
                self._prune(db)
            return True
        except sqlite3.Error as e:
            if getattr(e,'sqlite_errorcode',None) == sqlite3.SQLITE_FULL:
                return False
            raise

    def get(self, kind, url):
        with closing(self.connect()) as db, db:
            row=db.execute('SELECT * FROM documents WHERE kind=? AND url=? AND retrieved>=?',(kind,url,time.time()-self.ttl)).fetchone()
            if row is None:
                return None
            db.execute('UPDATE documents SET used=? WHERE id=?',(time.time(),row['id']))
            return json.loads(row['payload']), row['retrieved']

    def search(self, query, limit=6):
        terms = re.findall(r'[^\W_]+', query, re.UNICODE)[:12]
        if not terms:
            return []
        expr = ' OR '.join('"'+term+'"' for term in terms)
        with closing(self.connect()) as db:
            return [dict(r) for r in db.execute('''SELECT d.kind,d.url,d.title,d.retrieved, snippet(document_search,1,'','',' … ',24) AS snippet
                FROM document_search JOIN documents d ON d.id=document_search.rowid
                WHERE document_search MATCH ? AND d.retrieved>=? ORDER BY bm25(document_search) LIMIT ?''',(expr,time.time()-self.ttl,min(20,max(1,limit))))]

    def stats(self):
        with closing(self.connect()) as db:
            n,size=db.execute('SELECT count(*),coalesce(sum(size),0) FROM documents').fetchone()
            return {'documents':n,'payload_bytes':size,'database_bytes':self.path.stat().st_size,'max_database_bytes':self.limit,'ttl_days':self.ttl//86400,'max_entries':self.max_entries}

    def clear(self):
        with closing(self.connect()) as db:
            with db:
                db.execute('DELETE FROM document_search')
                db.execute('DELETE FROM documents')
            db.execute('VACUUM')

    def compact(self):
        self.prune()
        with closing(self.connect()) as db:
            db.execute('VACUUM')
