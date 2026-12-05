"""Read public WeChat conversions using a disposable provider browser."""
from dataclasses import dataclass
import json
import os
import re
import signal
import subprocess
import sys
import time
from urllib.parse import urlsplit

from .web_url_fetch import WebUrlError


@dataclass(frozen=True)
class WechatArticle:
    title: str
    markdown: str


def _error(text):
    text = text.lower()
    for code, words in (
        ('wechat_source_unavailable', ('文章已删除', '文章不存在', '文章已被删除', '链接已失效', '文章需要登录', '文章需要付费', '文章需付费', '文章需登录', '该内容已被发布者删除', '此内容已被发布者删除', '该内容仅对登录用户开放', '此内容仅对登录用户开放')),
        ('wechat_provider_verification', ('验证码', '安全验证', 'verify you are human', 'captcha')),
        ('wechat_provider_rate_limited', ('请求过于频繁', '访问频繁', 'rate limit', 'too many requests')),
        ('wechat_provider_quota', ('额度已用完', '次数已用完', '免费额度不足', 'quota exceeded')),
        ('wechat_provider_payment', ('需要付费', '请先付费', 'payment required')),
    ):
        if any(word in text for word in words):
            return code
    return None


def _title(markdown):
    if markdown.startswith('---\n'):
        front = markdown.split('\n---', 1)[0]
        field = re.search(r'^title:\s*(.+)$', front, re.M)
        if field:
            value = field.group(1).strip()
            if value.startswith('"'):
                try:
                    value = json.loads(value)
                except ValueError:
                    return ''
            return value.strip()
    heading = re.search(r'^#\s+(.+)$', markdown, re.M)
    return heading.group(1).strip() if heading else ''


def _request_allowed(request, allowed_hosts, allowed_asset_urls):
    parsed = urlsplit(request.url)
    if parsed.scheme != 'https':
        return False
    if request.url in allowed_asset_urls:
        return request.method == 'GET' and request.resource_type in ('script', 'stylesheet')
    return ((parsed.hostname or '').lower() in allowed_hosts
            and request.resource_type not in ('image', 'media', 'font', 'websocket'))


def _route_request(route, allowed_hosts, allowed_asset_urls):
    if not _request_allowed(route.request, allowed_hosts, allowed_asset_urls):
        route.abort()
        return
    try:
        response = route.fetch(max_redirects=0)
        if 300 <= response.status < 400:
            route.abort()
            return
        # Never pass redirects, link hints, refresh or alternate services back
        # to Chromium; it must not initiate an unchecked follow-up connection.
        permitted = {'content-type', 'content-language', 'cache-control',
                     'access-control-allow-origin', 'access-control-allow-credentials',
                     'access-control-allow-methods', 'access-control-allow-headers',
                     'access-control-expose-headers', 'access-control-max-age'}
        upstream = response.headers
        exposed = {part.strip().lower() for key, value in upstream.items()
                   if key.lower() == 'access-control-expose-headers' for part in value.split(',')}
        # Custom exposed metadata cannot initiate a fetch; connection hints,
        # redirects and content encodings must remain stripped even if exposed.
        exposed = {key for key in exposed if key.startswith('x-')}
        headers = {key: value for key, value in upstream.items() if key.lower() in permitted | exposed}
        route.fulfill(response=response, headers=headers)
    except Exception:
        route.abort()


def _close_websocket(socket):
    socket.close()


def _browser_read(url, provider, config):
    from playwright.sync_api import sync_playwright
    allowed = {str(host).lower() for host in config['allowed_hosts']}
    assets = set(config.get('allowed_asset_urls', []))
    provider_host = urlsplit(config['url']).hostname
    if not provider_host or provider_host.lower() not in allowed:
        raise WebUrlError('wechat_provider_unavailable')
    limit = config['max_response_bytes']
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel='chromium', headless=True, args=[
            '--no-proxy-server', '--disable-quic', '--disable-background-networking',
            '--force-webrtc-ip-handling-policy=disable_non_proxied_udp',
        ])
        try:
            context = browser.new_context(accept_downloads=False, service_workers='block')
            def route_request(route):
                _route_request(route, allowed, assets)
            context.route('**/*', route_request)
            context.route_web_socket('**/*', _close_websocket)
            page = context.new_page()
            page.set_default_timeout(config['timeout_seconds'] * 1000)
            response = page.goto(config['url'], wait_until='domcontentloaded' if provider == 'mp2md' else 'load')
            if not response or response.status >= 400:
                code = 'wechat_provider_rate_limited' if response and response.status == 429 else 'wechat_provider_unavailable'
                raise WebUrlError(code)
            if provider == 'litemarkdown':
                field = page.get_by_placeholder('Paste any URL...')
                button = page.get_by_role('button', name='Convert', exact=True)
            else:
                field = page.locator('textarea').first
                button = page.get_by_role('button', name='开始转换', exact=True)
            field.wait_for(state='visible')
            field.click()
            field.press_sequentially(url, delay=config['input_delay_ms'])
            conversion = {'started': False, 'rate_limited': False}
            def observe_response(response):
                request = response.request
                if (conversion['started'] and response.status == 429
                        and request.resource_type in ('fetch', 'xhr')
                        and (urlsplit(response.url).hostname or '').lower() == provider_host.lower()):
                    conversion['rate_limited'] = True
            page.on('response', observe_response)
            conversion['started'] = True
            button.click()
            # Read the displayed result editors and alerts only, never arbitrary page copy.
            result = 'pre.markdown-source' if provider == 'litemarkdown' else '.editor-card textarea.markdown-editor'
            outputs = page.locator(result + ', [role="alert"], [role="dialog"], .error-toast, .warning-toast, .unavailable-card .unavailable-message')
            switched = False
            pending_rate_limit = False
            deadline = time.monotonic() + config['timeout_seconds']
            while time.monotonic() < deadline:
                if provider == 'litemarkdown' and not switched:
                    markdown_tab = page.get_by_role('button', name='Markdown', exact=True)
                    if markdown_tab.is_visible():
                        markdown_tab.click()
                        switched = True
                # Read each result and its title together. Conversion replaces DOM nodes.
                data_items = outputs.evaluate_all('''(nodes, max) => nodes.filter(el =>
                    el.getClientRects().length && getComputedStyle(el).visibility === 'visible'
                ).map(el => ({
                    text: ('value' in el ? el.value : el.innerText || '').slice(0, max + 1),
                    alert: el.matches('[role="alert"], [role="dialog"], .error-toast, .warning-toast, .unavailable-card .unavailable-message'),
                    unavailable: el.matches('.unavailable-card .unavailable-message'),
                    title: el.closest('.editor-card')?.querySelector('.toolbar-title')?.textContent.slice(0, 512)
                }))''', limit)
                for data in data_items:
                    text = data['text'].strip()
                    if not text:
                        continue
                    if data['alert']:
                        if code := _error(text):
                            raise WebUrlError(code)
                        if data.get('unavailable'):
                            raise WebUrlError('wechat_provider_unavailable')
                        continue
                    if len(text.encode('utf-8')) > limit:
                        raise WebUrlError('wechat_provider_empty')
                    title = (data.get('title') or '').strip() if provider == 'mp2md' else _title(text)
                    if title and len(text) > len(title):
                        return WechatArticle(title, text)
                if conversion['rate_limited']:
                    if pending_rate_limit:
                        raise WebUrlError('wechat_provider_rate_limited')
                    pending_rate_limit = True
                page.wait_for_timeout(200)
            raise WebUrlError('wechat_provider_empty')
        finally:
            browser.close()


def _child():
    try:
        payload = json.load(sys.stdin)
        result = _browser_read(payload['url'], payload['provider'], payload['config'])
        print(json.dumps({'title': result.title, 'markdown': result.markdown}, ensure_ascii=False))
    except WebUrlError as exc:
        print(json.dumps({'error': exc.code}))
    except Exception as exc:
        code = 'wechat_provider_timeout' if 'Timeout' in type(exc).__name__ else 'wechat_provider_unavailable'
        print(json.dumps({'error': code}))


def read_wechat_article(url, provider, config):
    if provider not in ('litemarkdown', 'mp2md'):
        raise WebUrlError('wechat_provider_unavailable')
    try:
        timeout = float(config['timeout_seconds'])
        if timeout <= 0 or config['max_response_bytes'] <= 0:
            raise ValueError()
        payload = json.dumps({'url': url, 'provider': provider, 'config': config}, ensure_ascii=False)
        flags = getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0) | getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        proc = subprocess.Popen([sys.executable, '-m', 'personalkb.wechat_article_providers'],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                text=True, encoding='utf-8', creationflags=flags,
                                start_new_session=os.name != 'nt')
        try:
            output, _ = proc.communicate(payload, timeout=timeout)
        except subprocess.TimeoutExpired:
            if os.name == 'nt':
                subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            else:
                os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            raise WebUrlError('wechat_provider_timeout') from None
        result = json.loads(output)
        if 'error' in result:
            raise WebUrlError(result['error'])
        title, markdown = result['title'], result['markdown']
        if not isinstance(title, str) or not isinstance(markdown, str) or not title.strip() or not markdown.strip():
            raise WebUrlError('wechat_provider_empty')
        if len(markdown.encode('utf-8')) > config['max_response_bytes']:
            raise WebUrlError('wechat_provider_empty')
        return WechatArticle(title.strip(), markdown)
    except WebUrlError:
        raise
    except (KeyError, TypeError, ValueError, OSError, json.JSONDecodeError):
        raise WebUrlError('wechat_provider_unavailable') from None


if __name__ == '__main__':
    _child()
