import json
import subprocess
import unittest
from unittest.mock import MagicMock, patch

from personalkb.wechat_article_providers import WechatArticle, _browser_read, _error, _title, _request_allowed, read_wechat_article
from personalkb.web_url_fetch import WebUrlError

CONFIG = {'url': 'https://provider.example/', 'allowed_hosts': ['provider.example'],
          'timeout_seconds': 2, 'max_response_bytes': 4096, 'input_delay_ms': 9}
URL = 'https://mp.weixin.qq.com/s/example'


class ProviderTests(unittest.TestCase):
    def test_error_classification(self):
        for message, expected in [('验证码', 'wechat_provider_verification'), ('请求过于频繁', 'wechat_provider_rate_limited'),
                                  ('今日免费额度已用完', 'wechat_provider_quota'), ('需要付费', 'wechat_provider_payment'),
                                  ('文章已删除', 'wechat_source_unavailable'), ('文章需要付费', 'wechat_source_unavailable'),
                                  ('文章需要登录', 'wechat_source_unavailable')]:
            self.assertEqual(_error(message), expected)

    @patch('personalkb.wechat_article_providers.subprocess.Popen')
    def test_child_result_and_single_execution(self, popen):
        proc = popen.return_value
        proc.communicate.return_value = (json.dumps({'title': '标题', 'markdown': '# 标题\n\n内容'}), '')
        self.assertEqual(read_wechat_article(URL, 'litemarkdown', CONFIG), WechatArticle('标题', '# 标题\n\n内容'))
        popen.assert_called_once()
        self.assertEqual(json.loads(proc.communicate.call_args.args[0])['url'], URL)

    @patch('personalkb.wechat_article_providers.subprocess.Popen')
    def test_child_failure_and_limit(self, popen):
        proc = popen.return_value
        for result, expected in [({'error': 'wechat_provider_quota'}, 'wechat_provider_quota'),
                                 ({'title': 'x', 'markdown': 'X' * 5000}, 'wechat_provider_empty')]:
            proc.communicate.return_value = (json.dumps(result), '')
            with self.assertRaises(WebUrlError) as error:
                read_wechat_article(URL, 'mp2md', CONFIG)
            self.assertEqual(error.exception.code, expected)

    def test_title_from_front_matter_and_heading(self):
        self.assertEqual(_title('---\ntitle: "文章标题"\nauthor: "A"\n---\n正文'), '文章标题')
        self.assertEqual(_title('![图](https://example.test/a)\n\n# 微信标题\n正文'), '微信标题')

    @patch('personalkb.wechat_article_providers.os.killpg', create=True)
    @patch('personalkb.wechat_article_providers.os.name', 'posix')
    @patch('personalkb.wechat_article_providers.signal.SIGKILL', 9, create=True)
    @patch('personalkb.wechat_article_providers.subprocess.Popen')
    def test_timeout_kills_and_reaps_browser_process_group(self, popen, kill):
        proc = popen.return_value
        proc.pid = 1234
        proc.communicate.side_effect = [subprocess.TimeoutExpired('worker', 2), ('', '')]
        with self.assertRaises(WebUrlError) as error:
            read_wechat_article(URL, 'litemarkdown', CONFIG)
        self.assertEqual(error.exception.code, 'wechat_provider_timeout')
        kill.assert_called_once()
        self.assertEqual(proc.communicate.call_count, 2)

    def test_exact_cdn_assets_only(self):
        asset = 'https://cdn.example.test/library.js'
        request = MagicMock(url=asset, method='GET', resource_type='script')
        self.assertTrue(_request_allowed(request, {'provider.example'}, {asset}))
        for method, kind, url in [('POST', 'script', asset), ('GET', 'fetch', asset),
                                  ('GET', 'script', asset + '?other=1'),
                                  ('GET', 'script', 'https://cdn.example.test/other.js')]:
            request.method, request.resource_type, request.url = method, kind, url
            self.assertFalse(_request_allowed(request, {'provider.example'}, {asset}))

    def test_invalid_provider(self):
        with self.assertRaises(WebUrlError) as error:
            read_wechat_article(URL, 'unknown', CONFIG)
        self.assertEqual(error.exception.code, 'wechat_provider_unavailable')

    def test_mp2md_title_from_own_card(self):
        browser = MagicMock()
        page = browser.new_context.return_value.new_page.return_value
        page.goto.return_value.status = 200
        page.locator.return_value.evaluate_all.return_value = [
            {'alert': False, 'title': '文章标题', 'text': '文章正文足够长，没有 Markdown 标题。'},
        ]
        playwright = MagicMock()
        playwright.__enter__.return_value.chromium.launch.return_value = browser
        module = MagicMock()
        module.sync_playwright.return_value = playwright
        with patch.dict('sys.modules', {'playwright': MagicMock(), 'playwright.sync_api': module}):
            result = _browser_read(URL, 'mp2md', CONFIG)
        self.assertEqual(result.title, '文章标题')
        self.assertEqual(result.markdown, '文章正文足够长，没有 Markdown 标题。')

    def test_ui_success_and_no_repeat(self):
        browser = MagicMock()
        page = browser.new_context.return_value.new_page.return_value
        page.goto.return_value.status = 200
        page.locator.return_value.evaluate_all.return_value = [
            {'alert': False, 'text': '# 标题\n\n正文内容'},
        ]
        playwright = MagicMock()
        playwright.__enter__.return_value.chromium.launch.return_value = browser
        module = MagicMock()
        module.sync_playwright.return_value = playwright
        with patch.dict('sys.modules', {'playwright': MagicMock(), 'playwright.sync_api': module}):
            result = _browser_read(URL, 'litemarkdown', CONFIG)
        self.assertEqual(result.title, '标题')
        self.assertEqual(page.get_by_role.return_value.click.call_count, 2)
        browser.close.assert_called_once()


if __name__ == '__main__': unittest.main()

class BrowserBoundaryTests(unittest.TestCase):
    def test_conversion_429_reports_rate_limit_but_explicit_dom_wins(self):
        for items, expected in [([], 'wechat_provider_rate_limited'),
                                ([{'alert': True, 'unavailable': True, 'text': '该内容已被发布者删除'}],
                                 'wechat_source_unavailable')]:
            browser = MagicMock()
            page = browser.new_context.return_value.new_page.return_value
            page.goto.return_value.status = 200
            page.locator.return_value.evaluate_all.return_value = items
            handlers = {}
            page.on.side_effect = lambda event, callback: handlers.update({event: callback})
            response = MagicMock(status=429, url='https://provider.example/api/convert')
            response.request.resource_type = 'fetch'
            page.get_by_role.return_value.click.side_effect = lambda: handlers['response'](response)
            playwright = MagicMock()
            playwright.__enter__.return_value.chromium.launch.return_value = browser
            module = MagicMock()
            module.sync_playwright.return_value = playwright
            with self.subTest(expected=expected), patch.dict('sys.modules', {'playwright': MagicMock(), 'playwright.sync_api': module}):
                with self.assertRaises(WebUrlError) as error:
                    _browser_read(URL, 'mp2md', CONFIG)
                self.assertEqual(error.exception.code, expected)

    def test_unrelated_429_is_not_conversion_limit(self):
        browser = MagicMock()
        page = browser.new_context.return_value.new_page.return_value
        page.goto.return_value.status = 200
        page.locator.return_value.evaluate_all.return_value = [
            {'alert': False, 'title': '标题', 'text': '正文内容'}]
        handlers = {}
        page.on.side_effect = lambda event, callback: handlers.update({event: callback})
        static = MagicMock(status=429, url='https://provider.example/static.js')
        static.request.resource_type = 'script'
        other = MagicMock(status=429, url='https://other.example/api')
        other.request.resource_type = 'fetch'
        page.get_by_role.return_value.click.side_effect = lambda: (handlers['response'](static), handlers['response'](other))
        playwright = MagicMock()
        playwright.__enter__.return_value.chromium.launch.return_value = browser
        module = MagicMock()
        module.sync_playwright.return_value = playwright
        with patch.dict('sys.modules', {'playwright': MagicMock(), 'playwright.sync_api': module}):
            self.assertEqual(_browser_read(URL, 'mp2md', CONFIG).title, '标题')

    def test_unavailable_card_explicit_and_ambiguous_messages(self):
        for message, expected in [('该内容已被发布者删除', 'wechat_source_unavailable'),
                                  ('此内容仅对登录用户开放', 'wechat_source_unavailable'),
                                  ('暂时无法查看，请稍后重试', 'wechat_provider_unavailable'),
                                  ('该内容无法查看', 'wechat_provider_unavailable'),
                                  ('请求过于频繁', 'wechat_provider_rate_limited')]:
            browser = MagicMock()
            page = browser.new_context.return_value.new_page.return_value
            page.goto.return_value.status = 200
            page.locator.return_value.evaluate_all.return_value = [
                {'alert': True, 'unavailable': True, 'text': message}]
            playwright = MagicMock()
            playwright.__enter__.return_value.chromium.launch.return_value = browser
            module = MagicMock()
            module.sync_playwright.return_value = playwright
            with self.subTest(message=message), patch.dict('sys.modules', {'playwright': MagicMock(), 'playwright.sync_api': module}):
                with self.assertRaises(WebUrlError) as error:
                    _browser_read(URL, 'mp2md', CONFIG)
                self.assertEqual(error.exception.code, expected)

    def test_mp2md_unavailable_card_is_terminal(self):
        browser = MagicMock()
        page = browser.new_context.return_value.new_page.return_value
        page.goto.return_value.status = 200
        page.locator.return_value.evaluate_all.return_value = [
            {'alert': True, 'unavailable': True, 'text': '该内容仅对登录用户开放'}]
        playwright = MagicMock()
        playwright.__enter__.return_value.chromium.launch.return_value = browser
        module = MagicMock()
        module.sync_playwright.return_value = playwright
        with patch.dict('sys.modules', {'playwright': MagicMock(), 'playwright.sync_api': module}):
            with self.assertRaises(WebUrlError) as error:
                _browser_read(URL, 'mp2md', CONFIG)
        self.assertEqual(error.exception.code, 'wechat_source_unavailable')
        selector = page.locator.call_args.args[0]
        self.assertIn('.unavailable-card', selector)

    def test_route_blocks_disallowed_and_redirect_without_following(self):
        from personalkb.wechat_article_providers import _route_request
        route = MagicMock()
        route.request.url = 'https://provider.example/start'
        route.request.method = 'GET'
        route.request.resource_type = 'document'
        route.fetch.return_value.status = 302
        _route_request(route, {'provider.example'}, set())
        route.fetch.assert_called_once_with(max_redirects=0)
        route.abort.assert_called_once()
        route.fulfill.assert_not_called()
        route.reset_mock()
        route.request.url = 'https://other.example/path'
        _route_request(route, {'provider.example'}, set())
        route.abort.assert_called_once()
        route.fetch.assert_not_called()

    def test_route_filters_connection_headers(self):
        from personalkb.wechat_article_providers import _route_request
        route = MagicMock()
        route.request.url = 'https://provider.example/page'
        route.request.method = 'GET'
        route.request.resource_type = 'document'
        route.fetch.return_value.status = 200
        route.fetch.return_value.headers = {'content-type': 'text/html', 'link': '<https://other.example/>; rel=preconnect',
                                            'alt-svc': 'h3=":443"', 'location': 'https://other.example/'}
        _route_request(route, {'provider.example'}, set())
        headers = route.fulfill.call_args.kwargs['headers']
        assert headers == {'content-type': 'text/html'}

    def test_route_preserves_cors_and_explicitly_exposed_safe_headers(self):
        from personalkb.wechat_article_providers import _route_request
        route = MagicMock()
        route.request.url = 'https://provider.example/page'
        route.request.method = 'GET'
        route.request.resource_type = 'document'
        route.fetch.return_value.status = 200
        route.fetch.return_value.headers = {
            'content-type': 'application/json',
            'access-control-allow-origin': 'https://provider.example',
            'access-control-allow-methods': 'POST, OPTIONS',
            'access-control-allow-headers': 'content-type',
            'access-control-expose-headers': 'x-result, link, content-encoding',
            'x-result': 'fixture', 'link': '<https://other.example/>; rel=preconnect',
            'content-encoding': 'gzip',
        }
        _route_request(route, {'provider.example'}, set())
        headers = route.fulfill.call_args.kwargs['headers']
        self.assertEqual(headers['x-result'], 'fixture')
        self.assertEqual(headers['access-control-allow-methods'], 'POST, OPTIONS')
        self.assertNotIn('link', headers)
        self.assertNotIn('content-encoding', headers)

    def test_websocket_route_closes_connection(self):
        from personalkb.wechat_article_providers import _close_websocket
        ws = MagicMock()
        _close_websocket(ws)
        ws.close.assert_called_once()
