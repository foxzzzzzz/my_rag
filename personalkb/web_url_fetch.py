from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
import http.client
import ipaddress
import json
import queue
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

from .html_extract import extract_html


# Serialize bounded fetch workers, including their resolver subprocesses.
_fetch_slot = threading.Lock()


class WebUrlError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class FetchedWebPage:
    final_url: str
    fetched_at: str
    html: bytes
    main_html: bytes


def normalize_url(value, *, max_url_length):
    if not isinstance(value, str) or not value or len(value) > max_url_length:
        raise WebUrlError('url_invalid')
    if any(ord(c) <= 32 or ord(c) == 127 or c == '\\' for c in value):
        raise WebUrlError('url_invalid')
    try:
        p = urlsplit(value)
        if p.scheme.lower() not in ('http', 'https') or not p.hostname or p.username is not None or p.password is not None:
            raise ValueError()
        host = p.hostname.encode('idna').decode('ascii').lower()
        port = p.port
        if '%' in host or not host or any(c in host for c in '/?#@'):
            raise ValueError()
        if ':' in host:
            host = '[' + host + ']'
        if port is not None and not (1 <= port <= 65535):
            raise ValueError()
        netloc = host + (':' + str(port) if port and port != (443 if p.scheme.lower() == 'https' else 80) else '')
        result = urlunsplit((p.scheme.lower(), netloc, quote(p.path or '/', safe="/%:@!$&'()*+,;=-._~"), quote(p.query, safe="/%?:@!$&'()*+,;=-._~"), ''))
        if len(result) > max_url_length:
            raise ValueError()
        return result
    except (ValueError, UnicodeError):
        raise WebUrlError('url_invalid') from None


class _MainParser(HTMLParser):
    _noise = {'nav', 'header', 'footer', 'aside', 'script', 'style', 'noscript', 'iframe', 'object', 'embed', 'form'}
    _void = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'}

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.all = []
        self.semantic = []
        self.title = []
        self.stack = []
        self.open_tags = defaultdict(list)
        self.noise_depth = 0
        self.main_depth = 0
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        noise = tag in self._noise or 'hidden' in attributes
        main = tag in ('article', 'main') or (attributes.get('role') or '').lower() == 'main'
        if tag not in self._void:
            self.open_tags[tag].append(len(self.stack))
            self.stack.append((tag, noise, main))
            self.noise_depth += noise
            self.main_depth += main
        if self.noise_depth or noise:
            return
        if tag == 'title':
            self.in_title = True
        value = self.get_starttag_text()
        self.all.append(value)
        if self.main_depth:
            self.semantic.append(value)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self._void:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        levels = self.open_tags.get(tag)
        if not levels:
            return
        if not self.noise_depth:
            self.all.append('</' + tag + '>')
            if self.main_depth:
                self.semantic.append('</' + tag + '>')
        depth = levels[-1]
        while len(self.stack) > depth:
            name, noise, main = self.stack.pop()
            self.open_tags[name].pop()
            self.noise_depth -= noise
            self.main_depth -= main
            if name == 'title':
                self.in_title = False

    def handle_data(self, data):
        if self.in_title:
            self.title.append(data)
        if not self.noise_depth:
            self.all.append(data)
            if self.main_depth:
                self.semantic.append(data)

    def handle_entityref(self, name): self.handle_data('&' + name + ';')
    def handle_charref(self, name): self.handle_data('&#' + name + ';')


def prepare_main_html(html: bytes) -> bytes:
    parser = _MainParser()
    parser.feed(html.decode('utf-8', errors='replace'))
    parser.close()
    title = '<title>' + ''.join(parser.title) + '</title>'
    semantic = title + ''.join(parser.semantic)
    fallback = ''.join(parser.all)
    candidate = semantic if extract_html(semantic)['body'].strip() else fallback
    return candidate.encode('utf-8')


def _decode_html(data, header_charset):
    raw = bytes(data)
    if raw.startswith(b'\xef\xbb\xbf'):
        return raw.decode('utf-8-sig', errors='replace')
    if raw.startswith((b'\xff\xfe', b'\xfe\xff')):
        return raw.decode('utf-16', errors='replace')
    meta = re.search(rb'<meta\b[^>]*\bcharset\s*=\s*["\']?([a-zA-Z0-9_\-]+)', raw[:1024], re.I)
    charset = header_charset or (meta[1].decode('ascii') if meta else 'utf-8')
    try:
        return raw.decode(charset, errors='replace')
    except (LookupError, UnicodeError):
        return raw.decode('utf-8', errors='replace')


def _prepare(html, config):
    # Strong clues from an actual challenge page, without treating mentions
    # of sign-in or payment in an ordinary article as access restrictions.
    challenge_title = re.search(r'<title[^>]*>\s*(?:just a moment[.…!]*|access denied|verify (?:you are|that you.re) human)\s*</title>', html, re.I)
    structured_metadata = re.findall(
        r'<script\b[^>]*\btype\s*=\s*["\']application/ld\+json["\'][^>]*>(.*?)</script\s*>',
        html, re.I | re.S,
    )
    paywall_metadata = any(
        re.search(r'"isAccessibleForFree"\s*:\s*(?:false|"false")', metadata, re.I)
        for metadata in structured_metadata
    )
    if challenge_title or paywall_metadata:
        raise WebUrlError('url_access_required')
    candidate = prepare_main_html(html.encode('utf-8'))
    body = extract_html(candidate.decode('utf-8'))['body'].strip()
    if len(body) < config['min_text_chars']: raise WebUrlError('url_no_content')
    if len(body) > config['max_text_chars']: raise WebUrlError('url_body_too_large')
    return candidate



# A separate process gives the OS resolver a hard timeout even when getaddrinfo
# itself does not return. Arguments are passed without a shell.
_RESOLVER_SCRIPT = (
    "import json,socket,sys; "
    "print(json.dumps(socket.getaddrinfo(sys.argv[1],int(sys.argv[2]),type=socket.SOCK_STREAM)))"
)


def _resolve(host, port, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise WebUrlError('url_timeout')
    try:
        result = subprocess.run(
            [sys.executable, '-I', '-c', _RESOLVER_SCRIPT, host, str(port)],
            capture_output=True, check=True, timeout=remaining,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        addresses = json.loads(result.stdout)
        return [(family, kind, proto, canonname, tuple(address))
                for family, kind, proto, canonname, address in addresses]
    except subprocess.TimeoutExpired:
        raise WebUrlError('url_timeout') from None
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        raise WebUrlError('url_fetch_failed') from None


def _get(url, config, deadline):
    for hop in range(config['max_redirects'] + 1):
        if time.monotonic() >= deadline: raise WebUrlError('url_timeout')
        p = urlsplit(url)
        port = p.port or (443 if p.scheme == 'https' else 80)
        addresses = _resolve(p.hostname, port, deadline)
        if time.monotonic() >= deadline: raise WebUrlError('url_timeout')
        if not addresses: raise WebUrlError('url_fetch_failed')
        # Reject mixed answers too: a later fallback must never reach an unsafe address.
        for item in addresses:
            try:
                ip = ipaddress.ip_address(item[4][0])
                checked = getattr(ip, 'ipv4_mapped', None) or ip
                if (not checked.is_global or checked.is_multicast or checked.is_reserved
                        or getattr(checked, 'is_site_local', False)):
                    raise WebUrlError('url_target_blocked')
            except ValueError:
                raise WebUrlError('url_target_blocked') from None
        family, kind, proto, _, address = addresses[0]
        conn = socket.socket(family, kind, proto)
        holder = [conn]
        def stop_connection():
            try: holder[0].shutdown(socket.SHUT_RDWR)
            except OSError: pass
            try: holder[0].close()
            except OSError: pass
        timer = threading.Timer(max(0, deadline - time.monotonic()), stop_connection)
        timer.daemon = True
        timer.start()
        response = None
        try:
            conn.settimeout(max(0.001, deadline - time.monotonic()))
            conn.connect(address)
            if p.scheme == 'https':
                conn = ssl.create_default_context().wrap_socket(conn, server_hostname=p.hostname,
                                                                 do_handshake_on_connect=False)
                holder[0] = conn
                conn.settimeout(max(0.001, deadline - time.monotonic()))
                conn.do_handshake()
            conn.settimeout(max(0.001, deadline - time.monotonic()))
            target = urlunsplit(('', '', p.path or '/', p.query, ''))
            host = p.netloc
            request = (f'GET {target} HTTP/1.1\r\nHost: {host}\r\nUser-Agent: PersonalKB\r\n'
                       'Accept: text/html\r\nAccept-Encoding: identity\r\nConnection: close\r\n\r\n')
            conn.sendall(request.encode('ascii'))
            response = http.client.HTTPResponse(conn)
            response.begin()
            if response.status in (301, 302, 303, 307, 308):
                location = response.getheader('Location')
                if not location: raise WebUrlError('url_http_error')
                if hop >= config['max_redirects']: raise WebUrlError('url_redirect_limit')
                url = normalize_url(urljoin(url, location), max_url_length=config['max_url_length'])
                continue
            if response.status in (401, 402, 403, 407, 429, 451): raise WebUrlError('url_access_required')
            if response.status != 200: raise WebUrlError('url_http_error')
            if response.headers.get_content_type() not in ('text/html', 'application/xhtml+xml'): raise WebUrlError('url_not_html')
            if response.getheader('Content-Encoding', 'identity').lower() not in ('', 'identity'): raise WebUrlError('url_not_html')
            length = response.getheader('Content-Length')
            if length and length.isdigit() and int(length) > config['max_response_bytes']: raise WebUrlError('url_body_too_large')
            data = bytearray()
            while True:
                if time.monotonic() >= deadline: raise WebUrlError('url_timeout')
                conn.settimeout(max(0.001, deadline - time.monotonic()))
                chunk = response.read1(min(65536, config['max_response_bytes'] + 1 - len(data)))
                if not chunk: break
                data.extend(chunk)
                if len(data) > config['max_response_bytes']: raise WebUrlError('url_body_too_large')
            if response.length not in (0, None):
                raise WebUrlError('url_fetch_failed')
            html = _decode_html(data, response.headers.get_content_charset())
            return FetchedWebPage(url, datetime.now(timezone.utc).isoformat(), html.encode('utf-8'), _prepare(html, config))
        finally:
            timer.cancel()
            if response is not None:
                response.close()
            conn.close()
    raise WebUrlError('url_redirect_limit')


def fetch_web_page(url, config):
    url = normalize_url(url, max_url_length=config['max_url_length'])
    deadline = time.monotonic() + config['timeout_seconds']
    if not _fetch_slot.acquire(timeout=max(0, deadline - time.monotonic())):
        raise WebUrlError('url_timeout')
    result = queue.Queue(maxsize=1)

    def run():
        try:
            result.put((True, _get(url, config, deadline)))
        except Exception as exc:
            result.put((False, exc))
        finally:
            _fetch_slot.release()

    try:
        threading.Thread(target=run, daemon=True).start()
    except RuntimeError:
        _fetch_slot.release()
        raise WebUrlError('url_fetch_failed') from None
    try: ok, value = result.get(timeout=max(0, deadline - time.monotonic()))
    except queue.Empty: raise WebUrlError('url_timeout') from None
    if ok: return value
    if isinstance(value, WebUrlError): raise value
    if isinstance(value, (TimeoutError, socket.timeout)): raise WebUrlError('url_timeout') from None
    raise WebUrlError('url_fetch_failed') from None
