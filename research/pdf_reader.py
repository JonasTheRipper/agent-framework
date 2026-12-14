"""Allowlisted PDF download; text extraction in a dedicated offline container."""
from dataclasses import dataclass
import os
import re
import selectors
import subprocess
import tempfile
import time
import uuid
from .network import ResearchError, parse_public_url, public_address, PinnedHTTPS, read_response


@dataclass(frozen=True)
class PdfDocument:
    url: str
    pages: tuple[str, ...]
    truncated: bool


def pdf_url(url):
    p, host = parse_public_url(url)
    if host in {'arxiv.org', 'export.arxiv.org'}:
        m = re.fullmatch(r'/(?:abs|html|pdf)/(\d{4}\.\d{4,5}(?:v[1-9]\d*)?)(?:\.pdf)?', p.path)
        if m:
            return f'https://{host}/pdf/{m[1]}'
    if not p.path.lower().endswith('.pdf') and not p.path.startswith('/pdf/'):
        raise ResearchError('Source is not a supported PDF URL; search for the PDF first')
    return url


class PodmanPdfExtractor:
    def __init__(self, image, *, timeout=40, max_pages=60, max_output=1024*1024):
        if not isinstance(image, str) or not re.fullmatch(r'sha256:[a-f0-9]{64}|[a-zA-Z0-9._:/-]+@sha256:[a-f0-9]{64}', image):
            raise ValueError('pdf_image must be a local image ID or immutable digest')
        if not 5 <= timeout <= 120 or not 1 <= max_pages <= 100 or not 4096 <= max_output <= 2*1024*1024:
            raise ValueError('Invalid PDF extraction limits')
        self.image, self.timeout, self.max_pages, self.max_output = image, timeout, max_pages, max_output

    def extract(self, body):
        name = 'agent-pdf-' + uuid.uuid4().hex
        command = ['podman', 'run', '--rm', '-i', '--name', name, '--pull=never',
                   '--network=none', '--userns=keep-id', '--cap-drop=ALL',
                   '--security-opt=no-new-privileges', '--read-only', '--http-proxy=false',
                   '--log-driver=none', '--memory=512m', '--cpus=1', '--pids-limit=64',
                   '--timeout', str(self.timeout), '--entrypoint', '/usr/bin/pdftotext',
                   self.image, '-f', '1', '-l', str(self.max_pages+1), '-layout', '-enc', 'UTF-8', '-', '-']
        out = bytearray()
        process = None
        deadline = time.monotonic() + self.timeout + 5
        try:
            with tempfile.TemporaryFile() as inp:
                inp.write(body); inp.seek(0)
                process = subprocess.Popen(command, stdin=inp, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ)
                    while True:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0 or not selector.select(remaining):
                            raise ResearchError('PDF extraction timed out')
                        chunk = os.read(process.stdout.fileno(), min(8192, self.max_output+1-len(out)))
                        if not chunk:
                            break
                        out.extend(chunk)
                        if len(out) > self.max_output:
                            raise ResearchError('PDF extracted text exceeds size limit')
                if process.wait(timeout=max(0.01, deadline-time.monotonic())) != 0:
                    raise ResearchError('PDF extraction failed (check image, PDF and Podman)')
        except (OSError, subprocess.TimeoutExpired) as e:
            raise ResearchError(f'PDF extraction failed: {type(e).__name__}') from e
        finally:
            if process is not None:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                process.stdout.close()
                # Also remove a container whose client was interrupted.
                try:
                    subprocess.run(['podman','rm','-f','--ignore',name], stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, timeout=5, check=False)
                except (OSError, subprocess.TimeoutExpired):
                    pass
        return self.parse_output(bytes(out))

    def parse_output(self, output):
        pages = output.decode('utf-8', errors='replace').split('\f')
        if pages and pages[-1] == '':
            pages.pop()  # pdftotext terminates every page with a form feed
        truncated = len(pages) > self.max_pages
        pages = tuple(''.join(c if c.isprintable() or c in '\n\t' else ' ' for c in p).strip() for p in pages[:self.max_pages])
        if not any(pages):
            raise ResearchError('PDF has no extracted text; OCR is not supported')
        return pages, truncated


class PdfReader:
    def __init__(self, allowed_hosts, extractor, *, timeout=30, max_bytes=32*1024*1024):
        if not 1 <= timeout <= 60 or not 1024 <= max_bytes <= 64*1024*1024:
            raise ValueError('Invalid PDF download limits')
        self.allowed_hosts, self.extractor = frozenset(allowed_hosts), extractor
        self.timeout, self.max_bytes = timeout, max_bytes

    def fetch(self, url):
        target = pdf_url(url)
        p, host = parse_public_url(target)
        if host not in self.allowed_hosts:
            raise ResearchError('PDF hostname not on administrator allowlist')
        try:
            ip = public_address(host)
        except OSError as e:
            raise ResearchError('PDF DNS lookup failed') from e
        path = p.path + ('?' + p.query if p.query else '')
        body, _, _ = read_response(PinnedHTTPS(host, ip, self.timeout), path,
            max_bytes=self.max_bytes, timeout=self.timeout, allowed_types=('application/pdf',))
        if not body.startswith(b'%PDF-'):
            raise ResearchError('Response has no PDF header')
        pages, truncated = self.extractor.extract(body)
        return PdfDocument(target, pages, truncated)
