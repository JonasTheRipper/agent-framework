from dataclasses import dataclass
from html.parser import HTMLParser
from .network import ResearchError, parse_public_url, public_address, PinnedHTTPS, read_response


class TextExtractor(HTMLParser):
    SKIP = {'script', 'style', 'noscript', 'template', 'svg', 'iframe', 'nav', 'footer'}
    BLOCK = {'p', 'div', 'section', 'article', 'li', 'br', 'pre', 'h1', 'h2', 'h3', 'h4', 'tr'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hidden = []
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.hidden.append(tag)
        elif not self.hidden and tag in self.BLOCK:
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if self.hidden and self.hidden[-1] == tag:
            self.hidden.pop()
        elif not self.hidden and tag in self.BLOCK:
            self.parts.append('\n')

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)

    def text(self):
        return '\n'.join(' '.join(line.split()) for line in ''.join(self.parts).splitlines() if line.strip())


@dataclass(frozen=True)
class Page:
    text: str
    truncated: bool
    document: str | None = None  # bounded full extracted text, never sent automatically


class WebpageReader:
    def __init__(self, allowed_hosts, timeout=15, max_chars=12000, max_bytes=2*1024*1024):
        self.allowed_hosts = frozenset(allowed_hosts)
        self.timeout = float(timeout)
        self.max_chars = int(max_chars)
        self.max_bytes = int(max_bytes)
        if not 1 <= self.timeout <= 60 or not 100 <= self.max_chars <= 30000 or not 1024 <= self.max_bytes <= 4*1024*1024:
            raise ValueError('Invalid page limits')

    def allows(self, url):
        try:
            _, host = parse_public_url(url)
            return host in self.allowed_hosts
        except ResearchError:
            return False

    def fetch(self, url):
        p, host = parse_public_url(url)
        if host not in self.allowed_hosts:
            raise ResearchError('Hostname not on the administrator allowlist')
        try:
            ip = public_address(host)
        except OSError as e:
            raise ResearchError('DNS lookup failed') from e
        path = p.path or '/'
        if p.query:
            path += '?' + p.query
        try:
            body, media, charset = read_response(PinnedHTTPS(host, ip, self.timeout), path,
                max_bytes=self.max_bytes, timeout=self.timeout, allowed_types=('text/html','text/plain','application/xhtml+xml'))
            text = body.decode(charset, errors='replace')
        except (LookupError, UnicodeError) as e:
            raise ResearchError('Unsupported page encoding') from e
        if media != 'text/plain':
            parser = TextExtractor()
            parser.feed(text)
            parser.close()
            text = parser.text()
        if not text.strip():
            raise ResearchError('No readable text found')
        return Page(text[:self.max_chars], len(text) > self.max_chars, text)
