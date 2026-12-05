import socket
import subprocess
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch

import pytest

from personalkb.html_extract import extract_html
from personalkb.web_url_fetch import (
    WebUrlError, _prepare, _resolve, fetch_web_page, normalize_url, prepare_main_html, public_wechat_url, wechat_markdown_page, is_wechat_verification_url,
)

CONFIG = dict(max_url_length=2048, timeout_seconds=2, max_redirects=2,
              max_response_bytes=4096, max_text_chars=2000, min_text_chars=5)


@pytest.mark.parametrize('container', ['div', 'main'])
def test_wechat_200_challenge_with_visible_text_and_real_article_about_verification(container):
    challenge = (f'<title>微信公众平台</title><{container}>当前环境异常，完成验证后即可继续访问。'
                 f'<a>去验证</a><p>微信视频号收藏点赞在看</p></{container}>')
    assert len(extract_html(challenge)['body']) > CONFIG['min_text_chars']
    with pytest.raises(WebUrlError, match='wechat_verification'):
        _prepare(challenge, CONFIG, wechat=True)
    with pytest.raises(WebUrlError, match='wechat_source_unavailable'):
        _prepare('<title>微信公众平台</title><div>该内容已被发布者删除</div>', CONFIG, wechat=True)
    article = ('<title>环境验证的设计</title><nav>微信按钮</nav><div id="js_content"><p>'
               '本文讨论「当前环境异常，完成验证后即可继续访问」以及「去验证」的具体设计。</p></div>')
    body = extract_html(_prepare(article, CONFIG, wechat=True).decode())['body']
    assert '去验证' in body and '微信按钮' not in body


@pytest.mark.parametrize('notice', ['此内容仅对登录用户开放', '该内容为付费内容'])
def test_wechat_direct_explicit_restriction_in_article_header(notice):
    html = '<title>真实文章标题</title><div id="js_content"><p>' + notice + '</p><p>' + '请查看访问说明。' * 20 + '</p></div>'
    with pytest.raises(WebUrlError, match='wechat_source_unavailable'):
        _prepare(html, CONFIG, wechat=True)
    article = '<title>讨论文章</title><div id="js_content"><p>本文讨论以下提示：</p><blockquote>' + notice + '</blockquote><p>读者应了解访问规则。</p></div>'
    assert _prepare(article, CONFIG, wechat=True)


def test_wechat_nested_verification_button_and_quoted_control():
    html = ('<title>访问提示</title><div id="js_content"><p>当前环境异常，完成验证后即可继续访问。</p>'
            '<button><span>去验证</span></button><p>' + '请完成访问确认。' * 10 + '</p></div>')
    with pytest.raises(WebUrlError, match='wechat_verification'):
        _prepare(html, CONFIG, wechat=True)
    article = ('<title>验证页面的设计</title><div id="js_content"><p>本文讨论“当前环境异常，完成验证后即可继续访问”。</p>'
               '<blockquote><button><span>去验证</span></button></blockquote><p>以下讨论界面设计。</p></div>')
    assert _prepare(article, CONFIG, wechat=True)


def test_wechat_long_converted_challenge_and_quoted_example():
    config = {**CONFIG, 'max_text_chars': 4000, 'wechat': {'challenge_shell_max_chars': 320, 'max_title_chars': 300}}
    challenge = '当前环境异常，完成验证后即可继续访问。\n\n去验证\n\n' + '请确认访问环境。' * 40
    with pytest.raises(WebUrlError, match='wechat_provider_verification'):
        wechat_markdown_page('https://mp.weixin.qq.com/s/abc', '文章访问提示', challenge, config)
    article = '本文介绍验证提示。\n\n> 当前环境异常，完成验证后即可继续访问。\n> 去验证\n\n' + '这是正常文章的分析。' * 40
    assert wechat_markdown_page('https://mp.weixin.qq.com/s/abc', '设计分析', article, config)
    quoted = '> 此内容仅对登录用户开放\n\n' + '本文解释该提示的含义。' * 20
    assert wechat_markdown_page('https://mp.weixin.qq.com/s/abc', '登录设计', quoted, config)


def test_verification_url_is_host_and_path_specific():
    assert is_wechat_verification_url('https://mp.weixin.qq.com/mp/wappoc_appmsgcaptcha?x=1')
    assert not is_wechat_verification_url('https://mp.weixin.qq.com/mp/login')
    assert not is_wechat_verification_url('https://example.test/mp/wappoc_appmsgcaptcha')


def test_wechat_public_locator_excludes_private_parameters_and_unrelated_paths():
    base = 'https://mp.weixin.qq.com'
    assert public_wechat_url(base + '/s/article_ID?key=private') == base + '/s/article_ID'
    long_url = base + '/s?__biz=xx%3D&mid=123&idx=1&sn=abc'
    assert public_wechat_url(long_url + '&pass_ticket=private') == long_url
    assert public_wechat_url(base + '/mp/wappoc_appmsgcaptcha?poc_token=private') is None
    assert public_wechat_url(base + '.example.test/s/article_ID') is None
    assert public_wechat_url(base + ':8443/s/article_ID') is None


def test_wechat_challenge_redirect_is_rejected_before_sending_second_request():
    base = 'https://mp.weixin.qq.com'
    response = Mock(status=302)
    response.getheader.return_value = '/mp/wappoc_appmsgcaptcha?poc_token=private'
    with (patch('personalkb.web_url_fetch._resolve', return_value=[(socket.AF_INET, socket.SOCK_STREAM, 0, '', ('8.8.8.8', 443))]) as resolve,
          patch('personalkb.web_url_fetch.socket.socket'), patch('personalkb.web_url_fetch.ssl.create_default_context'),
          patch('personalkb.web_url_fetch.http.client.HTTPResponse', return_value=response)):
        with pytest.raises(WebUrlError, match='wechat_verification'):
            fetch_web_page(base + '/s/article_ID', CONFIG)
    resolve.assert_called_once()


@pytest.mark.parametrize('url', ['http://mp.weixin.qq.com/s/article_ID', 'https://mp.weixin.qq.com/s?mid=123'])
def test_unsupported_wechat_link_cannot_reach_generic_extraction(url):
    with patch('personalkb.web_url_fetch._resolve') as resolve:
        with pytest.raises(WebUrlError, match='wechat_source_unavailable'):
            fetch_web_page(url, CONFIG)
    resolve.assert_not_called()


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
