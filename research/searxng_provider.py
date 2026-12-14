import http.client
import json
from urllib.parse import urlencode
from .abstract_search_provider import AbstractSearchProvider, SearchResult
from .network import ResearchError, parse_public_url, read_response


class SearXNGProvider(AbstractSearchProvider):
    """Only the configured loopback search service; the model cannot choose the endpoint."""
    def __init__(self, port=8888, timeout=20, max_results=6):
        self.port = int(port)
        self.timeout = float(timeout)
        self.max_results = int(max_results)
        if not 1 <= self.port <= 65535 or not 1 <= self.max_results <= 10 or not 1 <= self.timeout <= 60:
            raise ValueError('Invalid search configuration')

    def search(self, query, *, category='general'):
        if category not in {'general', 'science'} or not isinstance(query, str) or not query.strip() or len(query) > 500:
            raise ResearchError('Invalid search query/category')
        # External bang shortcuts are not needed for this interface.
        if query.lstrip().startswith('!'):
            raise ResearchError('Search bang shortcuts are not supported')
        path = '/search?' + urlencode({'q': query, 'format': 'json', 'categories': category, 'language': 'en', 'safesearch': 1})
        body, _, _ = read_response(http.client.HTTPConnection('127.0.0.1', self.port, timeout=self.timeout), path,
                                    max_bytes=1024*1024, timeout=self.timeout, allowed_types=('application/json',))
        try:
            data = json.loads(body)
            entries = data['results']
            if not isinstance(entries, list):
                raise TypeError('results must be a list')
        except (ValueError, KeyError, TypeError) as e:
            raise ResearchError('Invalid search response') from e
        results = []
        seen = set()
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            url = entry.get('url')
            try:
                parse_public_url(url)
            except ResearchError:
                continue
            if url in seen:
                continue
            seen.add(url)
            results.append(SearchResult(str(entry.get('title') or '')[:300], url, str(entry.get('content') or '')[:1200]))
            if len(results) >= self.max_results:
                break
        return results
