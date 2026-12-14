"""Bounded HTTP transport. Research URLs never use environment proxies."""
import http.client
import ipaddress
import socket
import ssl
import time
from urllib.parse import urlsplit


class ResearchError(RuntimeError):
    pass


def parse_public_url(url):
    if not isinstance(url, str) or len(url) > 2048 or any(ord(c) < 33 or ord(c) == 127 for c in url) or '\\' in url:
        raise ResearchError('Invalid URL')
    try:
        p = urlsplit(url)
        if p.scheme != 'https' or not p.hostname or p.username is not None or p.password is not None or p.port not in (None, 443):
            raise ResearchError('Only HTTPS URLs on port 443 are supported')
        host = p.hostname.encode('idna').decode('ascii').lower()
        if host.endswith('.') or '.' not in host:
            raise ResearchError('Invalid hostname')
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise ResearchError('IP literals are not accepted')
        return p, host
    except (ValueError, UnicodeError) as e:
        raise ResearchError('Invalid URL') from e


def public_address(host):
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    ips = list(dict.fromkeys(item[4][0] for item in addresses))
    if not ips:
        raise ResearchError('No DNS results')
    for value in ips:
        ip = ipaddress.ip_address(value)
        if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local or getattr(ip, 'ipv4_mapped', None) is not None:
            raise ResearchError('DNS returned a non-public or unsupported address')
    # MVP uses IPv4 only, avoiding IPv6 transition-address routing ambiguities.
    for value in ips:
        if ipaddress.ip_address(value).version == 4:
            return value
    raise ResearchError('No supported public IPv4 address')


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, ip, timeout):
        super().__init__(host, 443, timeout=timeout, context=ssl.create_default_context())
        self.ip = ip

    def connect(self):
        # Connect to the checked IP, but validate TLS against the original hostname.
        raw = socket.create_connection((self.ip, 443), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def read_response(connection, path, *, max_bytes, timeout, allowed_types):
    deadline = time.monotonic() + timeout
    try:
        connection.request('GET', path, headers={
            'User-Agent': 'agent-framework-research/0.1',
            'Accept': ', '.join(allowed_types), 'Accept-Encoding': 'identity',
            'Connection': 'close',
        })
        response = connection.getresponse()
        if response.status != 200:
            raise ResearchError(f'HTTP {response.status}; redirects are not followed')
        media = response.headers.get_content_type()
        if media not in allowed_types:
            raise ResearchError(f'Unsupported content type: {media}')
        if response.headers.get('Content-Encoding', 'identity').lower() != 'identity':
            raise ResearchError('Compressed responses are not supported')
        length = response.getheader('Content-Length')
        if length and int(length) > max_bytes:
            raise ResearchError('Response exceeds size limit')
        out = bytearray()
        while True:
            if time.monotonic() > deadline:
                raise ResearchError('Response deadline exceeded')
            chunk = response.read1(min(8192, max_bytes + 1 - len(out)))
            if not chunk:
                break
            out.extend(chunk)
            if len(out) > max_bytes:
                raise ResearchError('Response exceeds size limit')
        return bytes(out), media, response.headers.get_content_charset() or 'utf-8'
    except (OSError, http.client.HTTPException, ValueError) as e:
        raise ResearchError(f'HTTP request failed: {type(e).__name__}') from e
    finally:
        connection.close()
