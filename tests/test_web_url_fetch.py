import socket
import subprocess
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from personalkb.html_extract import extract_html
from personalkb.web_url_fetch import WebUrlError, _prepare, _resolve, fetch_web_page, normalize_url, prepare_main_html

CONFIG = dict(max_url_length=2048, timeout_seconds=2, max_redirects=2,
              max_response_bytes=4096, max_text_chars=2000, min_text_chars=5)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/redirect':
            self.send_response(302); self.send_header('Location', '/article'); self.end_headers(); return
        if self.path == '/private':
            self.send_response(302); self.send_header('Location', 'http://127.0.0.1/'); self.end_headers(); return
        if self.path == '/loop':
            self.send_response(302); self.send_header('Location', '/loop'); self.end_headers(); return
        if self.path == '/slow': time.sleep(.4)
        body = b'<title>Doc</title><nav>Noise</nav><main><h1>Article</h1><p>Hello world</p><pre>code</pre><table><tr><td>A</td></tr></table></main><script>bad</script>'
        self.send_response(200); self.send_header('Content-Type', 'text/html; charset=utf-8'); self.end_headers()
        try: self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError): pass
    def log_message(self, *args): pass


class FetchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.server.shutdown(); cls.server.server_close()

    def fetch(self, path, config=None):
        original_socket = socket.socket
        port = self.server.server_port
        class TestSocket(original_socket):
            def connect(self, address): return super().connect(('127.0.0.1', port))
        def resolve(host, port, deadline):
            addr = '127.0.0.1' if host == '127.0.0.1' else '8.8.8.8'
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (addr, port))]
        with patch('personalkb.web_url_fetch._resolve', side_effect=resolve), patch('personalkb.web_url_fetch.socket.socket', TestSocket):
            return fetch_web_page('http://example.test' + path, config or CONFIG)

    def test_article_redirect_and_raw(self):
        page = self.fetch('/redirect')
        self.assertEqual(page.final_url, 'http://example.test/article')
        self.assertIn(b'<nav>Noise</nav>', page.html)
        result = extract_html(page.main_html.decode())
        self.assertEqual(result['title'], 'Doc')
        self.assertIn('Hello world', result['body'])
        self.assertIn('code', result['body'])
        self.assertIn('| A |', result['body'])
        self.assertNotIn('Noise', result['body'])
        self.assertNotIn('bad', result['body'])
        self.assertEqual(page.main_html, prepare_main_html(page.html))

    def test_limits_and_blocked_redirect(self):
        for path, config, code in [('/private', CONFIG, 'url_target_blocked'), ('/loop', CONFIG, 'url_redirect_limit'),
                                   ('/article', {**CONFIG, 'max_response_bytes': 10}, 'url_body_too_large'),
                                   ('/slow', {**CONFIG, 'timeout_seconds': .05}, 'url_timeout')]:
            with self.subTest(path=path), self.assertRaises(WebUrlError) as ctx: self.fetch(path, config)
            self.assertEqual(ctx.exception.code, code)

    def test_resolver_timeout_allows_later_import(self):
        with patch('personalkb.web_url_fetch.subprocess.run', side_effect=subprocess.TimeoutExpired('resolver', .01)):
            with self.assertRaises(WebUrlError) as error:
                fetch_web_page('http://example.test/article', CONFIG)
        self.assertEqual(error.exception.code, 'url_timeout')
        self.assertIn(b'Hello world', self.fetch('/article').main_html)

    def test_stalled_resolver_process_is_terminated(self):
        with patch('personalkb.web_url_fetch._RESOLVER_SCRIPT', 'import time; time.sleep(10)'):
            with self.assertRaises(WebUrlError) as error:
                _resolve('example.test', 80, time.monotonic() + .15)
        self.assertEqual(error.exception.code, 'url_timeout')
        self.assertIn(b'Hello world', self.fetch('/article').main_html)

    def test_resolver_numeric_address(self):
        addresses = _resolve('8.8.8.8', 80, time.monotonic() + 5)
        self.assertTrue(any(item[4][0] == '8.8.8.8' and item[4][1] == 80 for item in addresses))

    def test_urls(self):
        self.assertEqual(normalize_url('HTTPS://Example.com:443/中文?q=1#x', max_url_length=200), 'https://example.com/%E4%B8%AD%E6%96%87?q=1')
        for url in ('file:///a', 'http://user:pass@example.com', 'http://example.com/\r\n', 'http://[::1%25eth0]/'):
            with self.subTest(url=url), self.assertRaises(WebUrlError): normalize_url(url, max_url_length=200)

    def test_nested_tags_do_not_end_role_main_early(self):
        html = b'<div role="main"><div>First paragraph</div><p>Second paragraph</p></div><aside>Omit</aside>'
        body = extract_html(prepare_main_html(html).decode())['body']
        self.assertIn('First paragraph', body)
        self.assertIn('Second paragraph', body)
        self.assertNotIn('Omit', body)

    def test_access_metadata_is_distinct_from_readable_article_code(self):
        article = '<main><p>Public schema documentation</p><pre>{"isAccessibleForFree": false}</pre></main>'
        self.assertIn(b'Public schema documentation', _prepare(article, CONFIG))
        metadata = '<script type="application/ld+json">{"isAccessibleForFree": false}</script>'
        with self.assertRaises(WebUrlError) as error:
            _prepare(metadata + article, CONFIG)
        self.assertEqual(error.exception.code, 'url_access_required')

    def test_fallback(self):
        html = b'<title>T</title><nav>menu</nav><div>Readable content</div><footer>foot</footer>'
        text = extract_html(prepare_main_html(html).decode())
        self.assertEqual(text['title'], 'T')
        self.assertIn('Readable content', text['body'])
        self.assertNotIn('menu', text['body'])
        self.assertNotIn('foot', text['body'])


if __name__ == '__main__': unittest.main()
