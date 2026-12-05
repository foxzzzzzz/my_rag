import copy
import sys
import time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tmp/web-deps'))

import pytest
from fastapi.testclient import TestClient

from personalkb import workflow
from personalkb.html_pipeline import load_html_config
from personalkb.web_app import create_app, load_web_config
from personalkb.web_service import WebService
from personalkb.video_journal import VideoJournal
from personalkb.wechat_article_providers import WechatArticle
from personalkb.web_url_fetch import WebUrlError
from personalkb.workflow_store import WorkflowError


URL = 'https://example.com/articles?id=42&language=zh'
FINAL_URL = 'https://example.com/article/42?language=zh'
HTML = '<html><head><title>测试文章</title></head><body><article><h1>正文标题</h1><p>Evidence 内容</p><table><tr><td>42</td></tr></table></article></body></html>'.encode()


@pytest.fixture
def setup_url_import(tmp_path, monkeypatch):
    wc = workflow.load_config()
    wc.update(data_dir=str(tmp_path / 'data'), min_free_bytes=0)
    config = load_web_config()
    config['trusted_hosts'].append('testserver')
    config['frontend_dist'] = str(tmp_path / 'missing')
    config['live_html_enabled'] = True
    config['rag_auto_index_enabled'] = False
    service = WebService(wc, {}, config)
    service.start = lambda: None
    service.stop = lambda: None
    hc = load_html_config()
    hc['budget']['ledger'] = str(tmp_path / 'ledger.sqlite')
    monkeypatch.setattr('personalkb.html_pipeline.load_html_config', lambda *_: copy.deepcopy(hc))
    monkeypatch.setattr('personalkb.web_url_import.load_html_config', lambda *_: copy.deepcopy(hc))
    monkeypatch.setattr('tools.demo_setup.dotenv', lambda *_: {
        hc['models']['providers'][hc['models']['models']['text']['provider']]['api_key_env']: 'test-only-key'
    })
    provider = Mock()
    provider.summarize.return_value = {
        'structured': {'summary': {'overview': '摘要', 'key_points': ['要点'], 'limitations': ''}, 'notes': '笔记'},
        'model': 'fake', 'usage': {'input_tokens': 12, 'output_tokens': 3}, 'estimated_cost_cny': '0.001',
    }
    monkeypatch.setattr('personalkb.html_pipeline.ProviderClient', lambda *_: provider)
    fetch = Mock(return_value=SimpleNamespace(final_url=FINAL_URL, fetched_at='2026-12-04T00:00:00Z', html=HTML, main_html=HTML))
    monkeypatch.setattr('personalkb.web_url_import.fetch_web_page', fetch)
    with TestClient(create_app(wc, {}, config, service)) as client:
        session = client.get('/api/session').json()
        yield SimpleNamespace(client=client, service=service, config=config, html_config=hc,
                              headers={'x-csrf-token': session['csrf_token']}, session=session,
                              fetch=fetch, provider=provider)


def submit(s, **changes):
    payload = {'url': URL, 'allow_paid': True, 'max_cost_cny': 0.75}
    payload.update(changes)
    return s.client.post('/api/imports/url', json=payload, headers=s.headers)


def test_session_csrf_and_authorization_gates(setup_url_import):
    s = setup_url_import
    settings = s.session['config']['web_url_import']
    assert settings['enabled'] is True
    assert float(settings['max_cost_cny']) == 0.75
    assert s.client.post('/api/imports/url', json={'url': URL, 'allow_paid': True, 'max_cost_cny': 0.75}).status_code == 403
    assert submit(s, allow_paid=False).status_code in (400, 403, 422)
    assert submit(s, allow_paid=None).status_code in (400, 403, 422)
    assert submit(s, max_cost_cny=0.74).status_code in (400, 409, 422)
    assert submit(s, url='file:///etc/passwd').status_code in (400, 422)
    assert s.service.store.list_sources() == []
    s.fetch.assert_not_called()
    s.provider.summarize.assert_not_called()


def test_legacy_web_config_uses_bundled_fetch_settings(setup_url_import):
    s = setup_url_import
    s.config.pop('web_url_import_config')
    assert s.client.get('/api/session').json()['config']['web_url_import']['enabled']
    assert submit(s).status_code == 200


def test_disabled_at_submission_never_calls_fetch_or_model(setup_url_import):
    s = setup_url_import
    s.config['live_html_enabled'] = False
    assert submit(s).status_code in (400, 403, 409, 422)
    assert s.service.store.list_sources() == []
    s.fetch.assert_not_called()
    s.provider.summarize.assert_not_called()


def test_capture_keeps_short_domain_lease_alive(setup_url_import):
    s = setup_url_import
    s.service.wc['lease_seconds'] = 0.35
    page = s.fetch.return_value

    def slow_fetch(*_):
        time.sleep(0.65)
        return page

    s.fetch.side_effect = slow_fetch
    task_id = submit(s).json()['task_id']
    assert s.service.process_next()['dispatch_state'] == 'done'
    assert s.service.store.get_task(task_id)['status'] == 'succeeded'
    s.provider.summarize.assert_called_once()


def test_parallel_replay_redirect_and_review_eligibility(setup_url_import):
    s = setup_url_import
    # Separate requests share the session and run against the same persistent store.
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(lambda _: submit(s), range(4)))
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    results = [r.json() for r in responses]
    task_id = results[0]['task_id']
    assert all(r['task_id'] == task_id for r in results)
    assert sum(not r['duplicate'] for r in results) == 1
    assert submit(s).json()['task_id'] == task_id
    s.service.process_next()
    assert s.fetch.call_count == 1
    assert s.provider.summarize.call_count == 1
    sources = s.service.store.list_sources()
    assert len(sources) == 1
    sid = sources[0]['id']
    detail = s.client.get('/api/sources/' + sid).json()
    assert detail['source']['web_origin'] == {'url': URL, 'final_url': FINAL_URL, 'fetched_at': '2026-12-04T00:00:00Z'}
    assert 'Evidence 内容' in detail['current']['result']['body']
    assert detail['current']['result']['summary']
    assert not detail['eligible']
    assert not s.service.store.eligible_sources()
    alias = submit(s, url=FINAL_URL)
    assert alias.status_code == 200, alias.text
    assert alias.json()['duplicate'] and alias.json()['source_id'] == sid
    s.service.process_next()
    assert s.provider.summarize.call_count == 1
    current = detail['current']
    s.service.store.review(sid, current['id'], current['content_sha256'], 99, 'approve', 'tester')
    assert any(item['id'] == sid for item in s.service.store.eligible_sources())
    s.service.store.review(sid, current['id'], current['content_sha256'], 80, 'rework', 'tester')
    assert not s.service.store.eligible_sources()


@pytest.mark.parametrize('code', ['url_timeout', 'url_non_html', 'url_empty_body'])
def test_fetch_failure_creates_no_draft_or_paid_call(setup_url_import, code):
    s = setup_url_import
    s.fetch.side_effect = WebUrlError(code)
    response = submit(s)
    assert response.status_code == 200, response.text
    s.service.process_next()
    assert not s.client.get('/api/sources').json()['items']
    assert all(not s.service.store.list_versions(source['id']) for source in s.service.store.list_sources())
    s.provider.summarize.assert_not_called()


def test_unknown_paid_result_does_not_retry_automatically(setup_url_import):
    s = setup_url_import
    s.provider.summarize.side_effect = TimeoutError()
    response = submit(s)
    assert response.status_code == 200, response.text
    s.service.process_next()
    assert s.provider.summarize.call_count == 1
    s.service.process_next()
    assert s.provider.summarize.call_count == 1
    for source in s.service.store.list_sources():
        assert not s.service.store.list_versions(source['id'])


def test_web_snapshot_removes_navigation_before_summarizing(setup_url_import):
    s = setup_url_import
    page = b'<html><title>Title</title><nav>ADVERTISEMENT NAVIGATION</nav><article><p>Important article text.</p></article></html>'
    s.fetch.return_value = SimpleNamespace(final_url=URL, fetched_at='2026-12-04T00:00:00Z', html=page, main_html=page)
    assert submit(s).status_code == 200
    s.service.process_next()
    s.provider.summarize.assert_called_once()
    body = s.provider.summarize.call_args.args[0]
    assert 'Important article text' in body
    assert 'ADVERTISEMENT NAVIGATION' not in body


def test_budget_exhaustion_blocks_paid_call(setup_url_import):
    import sqlite3

    s = setup_url_import
    with sqlite3.connect(s.html_config['budget']['ledger']) as db:
        db.execute('CREATE TABLE reservations (request_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, amount TEXT NOT NULL)')
        db.execute('INSERT INTO reservations VALUES (?, ?, ?)', ('other', 'other', s.html_config['budget']['research_limit']))
    response = submit(s)
    assert response.status_code == 200, response.text
    s.service.process_next()
    s.provider.summarize.assert_not_called()
    assert not s.client.get('/api/sources').json()['items']


def test_disabled_after_enqueue_blocks_paid_call(setup_url_import):
    s = setup_url_import
    assert submit(s).status_code == 200
    s.config['live_html_enabled'] = False
    s.service.process_next()
    s.fetch.assert_not_called()
    s.provider.summarize.assert_not_called()


def test_sync_failure_recovers_same_task_without_fetch_or_paid_retry(setup_url_import, monkeypatch):
    s = setup_url_import
    response = submit(s)
    assert response.status_code == 200, response.text
    tid = response.json()['task_id']
    with monkeypatch.context() as patch:
        patch.setattr('personalkb.content_storage.write', Mock(side_effect=OSError('disk unavailable')))
        result = s.service.process_next()
    assert result['error'] == 'url_sync_pending'
    assert s.service.store.get_task(tid)['status'] == 'succeeded'
    assert not s.client.get('/api/sources').json()['items']
    assert s.fetch.call_count == 1 and s.provider.summarize.call_count == 1
    resumed = s.client.post('/api/tasks/' + tid + '/retry', json={}, headers=s.headers)
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()['task_id'] == tid
    assert s.service.process_next()['dispatch_state'] == 'done'
    assert s.fetch.call_count == 1 and s.provider.summarize.call_count == 1
    sources = s.client.get('/api/sources').json()['items']
    assert len(sources) == 1
    assert s.client.get('/api/sources/' + sources[0]['id']).json()['current'] is not None


def test_redirect_alias_waits_for_original_content_to_sync(setup_url_import, monkeypatch):
    s = setup_url_import
    original = submit(s).json()['task_id']
    alias = submit(s, url='https://example.com/public-redirect').json()['task_id']
    with monkeypatch.context() as patch:
        patch.setattr('personalkb.content_storage.write', Mock(side_effect=OSError('disk unavailable')))
        assert s.service.process_next()['error'] == 'url_sync_pending'
    assert s.service.process_next()['dispatch_state'] == 'done'
    tasks = {task['id']: task for task in s.client.get('/api/tasks').json()['items']}
    assert tasks[alias]['stage'] == 'web_duplicate'
    assert tasks[alias]['view_version_id'] is None
    assert s.client.post('/api/tasks/' + original + '/retry', json={}, headers=s.headers).status_code == 200
    assert s.service.process_next()['dispatch_state'] == 'done'
    tasks = {task['id']: task for task in s.client.get('/api/tasks').json()['items']}
    assert tasks[alias]['view_version_id'] == tasks[original]['view_version_id']
    s.provider.summarize.assert_called_once()


def test_url_task_review_label_follows_current_revision(setup_url_import):
    s = setup_url_import
    tid = submit(s).json()['task_id']
    assert s.service.process_next()['dispatch_state'] == 'done'
    source = s.client.get('/api/sources').json()['items'][0]
    sid = source['id']
    version = s.service.store.get_version(source['current_version_id'])
    s.service.store.review(sid, version['id'], version['content_sha256'], 98, 'approve', 'tester')
    revised = s.client.post('/api/sources/' + sid + '/revisions',
                            json={'expected_version_id': version['id'], 'notes': 'Updated notes'},
                            headers=s.headers)
    assert revised.status_code == 200, revised.text
    task = next(task for task in s.client.get('/api/tasks').json()['items'] if task['id'] == tid)
    assert task['view_version_id'] == revised.json()['id']
    assert task['awaiting_review']


def test_budget_increase_resumes_original_captured_task(setup_url_import):
    import sqlite3

    s = setup_url_import
    ledger = s.html_config['budget']['ledger']
    s.html_config['budget']['research_limit'] = '2'
    with sqlite3.connect(ledger) as db:
        db.execute('CREATE TABLE reservations (request_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, amount TEXT NOT NULL)')
        db.execute('INSERT INTO reservations VALUES (?, ?, ?)', ('other', 'other', s.html_config['budget']['research_limit']))
    response = submit(s)
    assert response.status_code == 200, response.text
    tid = response.json()['task_id']
    s.service.process_next()
    assert s.fetch.call_count == 1
    s.provider.summarize.assert_not_called()
    s.html_config['budget']['research_limit'] = str(float(s.html_config['budget']['research_limit']) + 1)
    retry = s.client.post('/api/tasks/' + tid + '/retry', json={'allow_paid': True}, headers=s.headers)
    assert retry.status_code == 200, retry.text
    assert retry.json()['task_id'] == tid
    outcome = s.service.process_next()
    assert s.fetch.call_count == 1 and s.provider.summarize.call_count == 1, (outcome, s.service.store.get_task(tid))
    assert len(s.client.get('/api/sources').json()['items']) == 1
    with sqlite3.connect(ledger) as db:
        assert db.execute("SELECT count(*) FROM reservations WHERE request_id <> 'other'").fetchone()[0] == 1


def test_approved_web_source_keyword_citation_and_revocation(setup_url_import):
    from personalkb.rag_index import RagIndex, load_rag_config
    from personalkb.workflow_store import WorkflowError

    class FakeRag:
        def embed(self, texts, **_):
            return {'vectors': [[1., 0.] for _ in texts], 'model': 'text-embedding-v4'}

    s = setup_url_import
    assert submit(s).status_code == 200
    s.service.process_next()
    source = s.client.get('/api/sources').json()['items'][0]
    sid = source['id']
    current = s.client.get('/api/sources/' + sid).json()['current']
    store = s.service.store
    cfg = load_rag_config()
    cfg['embedding']['dimensions'] = 2
    index = RagIndex(store, cfg, FakeRag())
    store.review(sid, current['id'], current['content_sha256'], 99, 'approve', 'tester')
    index.build(allow_paid=True)
    hits = index.query('Evidence', mode='lexical')
    assert hits
    citation = index.citation(hits[0]['chunk_id'])
    assert citation['source_id'] == sid and citation['version_id'] == current['id']
    assert 'Evidence' in citation['text']
    assert citation['locator']['type'] == 'html'
    store.review(sid, current['id'], current['content_sha256'], 80, 'rework', 'tester')
    assert not index.query('Evidence', mode='lexical')
    with pytest.raises(WorkflowError, match='rag_invalidated'):
        index.citation(hits[0]['chunk_id'])


WECHAT_URL = 'https://mp.weixin.qq.com/s/JEXTdtC2Xc7qzDxPLolNLw'
WECHAT_TITLE = '端侧大一统？微信开源 WePM，助力 AI 应用开发破局！'
WECHAT_MARKDOWN = f'# {WECHAT_TITLE}\n\n' + ('微信端侧应用的公开文章内容包含实质段落和实现细节。' * 6)


@pytest.fixture
def wechat_import(setup_url_import, monkeypatch):
    s = setup_url_import
    s.fetch.side_effect = WebUrlError('wechat_verification')
    s.converter = Mock(return_value=WechatArticle(WECHAT_TITLE, WECHAT_MARKDOWN))
    monkeypatch.setattr('personalkb.web_url_import.read_wechat_article', s.converter)
    return s


def submit_wechat(s, **overrides):
    return submit(s, **{'url': WECHAT_URL, 'allow_third_party': True, **overrides})


def retry_wechat(s, task, **payload):
    return s.client.post(f'/api/tasks/{task}/retry',
                         json={'allow_paid': True, **payload}, headers=s.headers)


def wechat_details(s, task):
    return next(row for row in s.client.get('/api/tasks').json()['items'] if row['id'] == task)


def test_wx01_direct_article_never_contacts_a_converter(wechat_import):
    s = wechat_import
    assert s.session['config']['web_url_import']['wechat_fallback_enabled']
    html = f'<html><title>{WECHAT_TITLE}</title><div id="js_content"><p>{WECHAT_MARKDOWN}</p></div></html>'.encode()
    s.fetch.side_effect = None
    s.fetch.return_value = SimpleNamespace(final_url=WECHAT_URL, fetched_at='2026-12-05T02:43:59Z', html=html)
    tid = submit_wechat(s).json()['task_id']
    assert s.service.process_next()['dispatch_state'] == 'done'
    s.converter.assert_not_called()
    assert s.provider.summarize.call_args.args[1] == WECHAT_TITLE
    details = wechat_details(s, tid)
    assert details['awaiting_review'] and details['web_url_third_party_allowed']
    assert details['web_url_attempts'] == [{'provider': 'direct', 'status': 'succeeded', 'reason': None}]


@pytest.mark.parametrize('failure', [None, 'wechat_provider_timeout', 'wechat_provider_rate_limited',
                                    'wechat_provider_quota', 'wechat_provider_payment', 'invalid_article'])
def test_wx03_primary_success_or_one_backup(wechat_import, failure):
    s = wechat_import
    article = s.converter.return_value
    fallback = ['litemarkdown', 'mp2md'] if failure else ['litemarkdown']
    if failure == 'invalid_article':
        s.converter.side_effect = [WechatArticle('当前环境异常', '# 当前环境异常\n\n完成验证后即可继续访问。去验证。'), article]
        expected_reason = 'wechat_provider_verification'
    else:
        expected_reason = failure
        if failure:
            s.converter.side_effect = [WebUrlError(failure), article]
    tid = submit_wechat(s, url=WECHAT_URL + '?poc_token=never-forward').json()['task_id']
    assert s.service.process_next()['dispatch_state'] == 'done'
    assert [c.args[1] for c in s.converter.call_args_list] == fallback
    assert all(c.args[0] == WECHAT_URL for c in s.converter.call_args_list)
    task = wechat_details(s, tid)
    assert task['web_url_attempts'][0]['reason'] == 'wechat_verification'
    assert task['web_url_attempts'][1]['reason'] == expected_reason
    result = s.client.get('/api/sources/' + task['source']['id']).json()['current']['result']
    assert result['web_origin']['url'] == WECHAT_URL
    assert result['web_origin']['provider'] == fallback[-1]
    assert result['web_origin']['fetched_at']
    assert result['evidence'][0]['text'] == WECHAT_MARKDOWN
    assert s.provider.summarize.call_args.args == (WECHAT_MARKDOWN, WECHAT_TITLE)


@pytest.mark.parametrize('error, third_party_calls', [
    ('wechat_verification', 2), ('wechat_source_unavailable', 0), ('url_access_required', 0),
])
def test_wx04_no_article_no_draft_or_reservation(wechat_import, error, third_party_calls):
    s = wechat_import
    s.fetch.side_effect = WebUrlError(error)
    s.converter.side_effect = WebUrlError('wechat_provider_empty')
    tid = submit_wechat(s).json()['task_id']
    outcome = s.service.process_next()
    assert outcome['error'] == ('wechat_fallback_failed' if third_party_calls else 'wechat_source_unavailable')
    assert s.converter.call_count == third_party_calls
    assert not wechat_details(s, tid)['awaiting_review']
    assert not s.client.get('/api/sources').json()['items']
    assert not VideoJournal(s.service.store).list_stages(tid)
    assert not Path(s.html_config['budget']['ledger']).exists()
    s.provider.summarize.assert_not_called()


def test_wx04_provider_reporting_source_access_restriction_stops_switch(wechat_import):
    s = wechat_import
    s.converter.side_effect = WebUrlError('wechat_source_unavailable')
    task = submit_wechat(s).json()['task_id']
    assert s.service.process_next()['error'] == 'wechat_source_unavailable'
    s.converter.assert_called_once()
    assert not VideoJournal(s.service.store).list_stages(task)
    s.provider.summarize.assert_not_called()


def test_wx04_old_unprocessed_snapshot_cannot_send_captcha_to_model(wechat_import):
    import hashlib

    s = wechat_import
    task = submit_wechat(s).json()['task_id']
    old_html = ('<title>微信公众平台</title><main>当前环境异常，完成验证后即可继续访问。'
                '<button>去验证</button></main>').encode()
    digest = hashlib.sha256(old_html).hexdigest()
    relpath = 'originals/' + digest
    path = workflow._root(s.service.wc) / relpath
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(old_html)
    with s.service.store._tx() as db:
        db.execute('UPDATE sources SET sha256=?,blob_relpath=? WHERE id=(SELECT source_id FROM tasks WHERE id=?)',
                   (digest, relpath, task))
        db.execute('UPDATE web_url_imports SET final_url=?,fetched_at=? WHERE task_id=?',
                   ('https://mp.weixin.qq.com/mp/wappoc_appmsgcaptcha', '2026-12-05T02:43:59Z', task))
    assert s.service.process_next()['error'] == 'wechat_verification'
    assert not VideoJournal(s.service.store).list_stages(task)
    s.provider.summarize.assert_not_called()


def test_wx05_fee_change_captures_once_and_requires_new_authorization(wechat_import):
    s = wechat_import
    tid = submit_wechat(s).json()['task_id']
    s.html_config['reserve_cny'] = '0.65'
    assert s.service.process_next()['error'] == 'url_fee_changed'
    s.converter.assert_called_once()
    assert not VideoJournal(s.service.store).list_stages(tid)
    assert not Path(s.html_config['budget']['ledger']).exists()
    assert retry_wechat(s, tid).status_code >= 400
    assert retry_wechat(s, tid, max_cost_cny=0.75).status_code >= 400
    assert retry_wechat(s, tid, max_cost_cny=0.65).status_code == 200
    assert s.service.process_next()['dispatch_state'] == 'done'
    s.converter.assert_called_once()
    s.provider.summarize.assert_called_once()


def test_wx05_project_budget_blocks_model_and_unknown_model_never_replays(wechat_import):
    import sqlite3

    s = wechat_import
    ledger = s.html_config['budget']['ledger']
    cap = s.html_config['budget']['research_limit']
    with sqlite3.connect(ledger) as db:
        db.execute('CREATE TABLE reservations (request_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, amount TEXT NOT NULL)')
        db.execute('INSERT INTO reservations VALUES (?,?,?)', ('other', 'other', cap))
    tid = submit_wechat(s).json()['task_id']
    assert s.service.process_next()['error'] == 'budget_invalid_or_exceeded'
    assert s.service.web_urls.find_job(tid)['provider'] == 'litemarkdown'
    s.provider.summarize.assert_not_called()
    with sqlite3.connect(ledger) as db:
        db.execute("DELETE FROM reservations WHERE request_id='other'")
    assert retry_wechat(s, tid).status_code == 200
    s.provider.summarize.side_effect = TimeoutError()
    s.service.process_next()
    assert retry_wechat(s, tid).status_code >= 400
    assert s.service.process_next() is None
    s.converter.assert_called_once()
    s.provider.summarize.assert_called_once()
    assert not wechat_details(s, tid)['awaiting_review']


def test_wx06_concurrent_duplicate_crash_and_sync_only_recovery(wechat_import, monkeypatch):
    s = wechat_import
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: submit_wechat(s).json(), range(4)))
    assert sum(not r['duplicate'] for r in results) == 1
    tid = results[0]['task_id']
    assert all(r['task_id'] == tid for r in results)
    with s.service.store._tx() as db:
        db.execute("INSERT INTO web_url_attempts VALUES(?,0,'litemarkdown','running',NULL,?,1)", (tid, time.time()))
    with monkeypatch.context() as patch:
        patch.setattr('personalkb.content_storage.write', Mock(side_effect=OSError('disk unavailable')))
        assert s.service.process_next()['error'] == 'url_sync_pending'
    assert s.converter.call_args.args[1] == 'mp2md'
    assert wechat_details(s, tid)['web_url_attempts'][0]['reason'] == 'wechat_attempt_interrupted'
    assert s.client.post(f'/api/tasks/{tid}/retry', json={}, headers=s.headers).status_code == 200
    assert s.service.process_next()['dispatch_state'] == 'done'
    assert wechat_details(s, tid)['awaiting_review']
    s.converter.assert_called_once()
    s.provider.summarize.assert_called_once()


def test_wx06_declining_third_party_does_not_send_url_until_explicit_retry(wechat_import):
    s = wechat_import
    tid = submit_wechat(s, allow_third_party=False).json()['task_id']
    assert s.service.process_next()['error'] == 'wechat_consent_required'
    s.converter.assert_not_called()
    s.provider.summarize.assert_not_called()
    assert retry_wechat(s, tid, allow_third_party=True).status_code == 200
    assert s.service.process_next()['dispatch_state'] == 'done'
    assert wechat_details(s, tid)['awaiting_review']
    s.converter.assert_called_once()
    s.provider.summarize.assert_called_once()


def test_wx06_daily_quota_and_cooldown_skip_without_submitting(wechat_import, monkeypatch):
    s = wechat_import
    settings = s.service.web_urls.settings()
    settings['wechat']['providers']['mp2md']['daily_limit'] = 1
    monkeypatch.setattr(s.service.web_urls, 'settings', lambda: settings)
    first = submit_wechat(s).json()['task_id']
    assert s.service.process_next()['dispatch_state'] == 'done'
    assert wechat_details(s, first)['web_url_attempts'][-1]['provider'] == 'litemarkdown'
    second = submit_wechat(s, url=WECHAT_URL + 'second').json()['task_id']
    assert s.service.process_next()['dispatch_state'] == 'done'
    assert wechat_details(s, second)['web_url_attempts'][1]['reason'] == 'wechat_provider_rate_limited'
    third = submit_wechat(s, url=WECHAT_URL + 'third').json()['task_id']
    assert s.service.process_next()['error'] == 'wechat_fallback_failed'
    assert wechat_details(s, third)['web_url_attempts'][-1]['reason'] == 'wechat_provider_quota'
    assert [call.args[1] for call in s.converter.call_args_list] == ['litemarkdown', 'mp2md']
    assert s.provider.summarize.call_count == 2


@pytest.fixture
def legacy_wechat_incident(wechat_import):
    """Replay the old successful verification-page import in the isolated work library."""
    s = wechat_import
    incident = 'f' * 32
    verification_url = 'https://mp.weixin.qq.com/mp/wappoc_appmsgcaptcha?poc_token=isolated-fixture'
    html = ('<title>微信公众平台</title><main><p>当前环境异常，完成验证后即可继续访问。'
            '</p><p>验证页的非正文内容，仅供隔离测试与重复检查。</p><button>去验证</button></main>').encode()
    s.fetch.side_effect = None
    s.fetch.return_value = SimpleNamespace(final_url=verification_url, fetched_at='2026-12-05T02:43:59Z', html=html)
    submitted = submit(s).json()['task_id']
    with s.service.store._tx() as db:
        for table in ('web_url_imports', 'web_dispatch'):
            db.execute(f'UPDATE {table} SET task_id=? WHERE task_id=?', (incident, submitted))
        db.execute('UPDATE tasks SET id=? WHERE id=?', (incident, submitted))
    assert s.service.process_next()['dispatch_state'] == 'done'
    with s.service.store._tx() as db:
        db.execute('UPDATE web_url_imports SET url=? WHERE task_id=?', (WECHAT_URL, incident))
    s.fetch.reset_mock()
    s.fetch.side_effect = WebUrlError('wechat_verification')
    s.provider.reset_mock()
    source_id = s.service.store.get_task(incident)['source_id']
    source = s.service.store.get_source(source_id)
    return s, incident, source, s.service.store.get_version(source['current_version_id'])


def request_recovery(s, task, version, **overrides):
    payload = {'expected_version_id': version, 'allow_paid': True, 'max_cost_cny': 0.75, 'allow_third_party': True}
    return s.client.post(f'/api/tasks/{task}/recover-wechat', json={**payload, **overrides}, headers=s.headers)


def test_controlled_recovery_is_version_bound_authorized_and_idempotent(legacy_wechat_incident):
    import sqlite3

    s, old_id, old_source, old_version = legacy_wechat_incident
    vid = old_version['id']
    ledger = s.html_config['budget']['ledger']
    with sqlite3.connect(ledger) as db:
        previous_reservations = db.execute('SELECT * FROM reservations').fetchall()
    assert len(previous_reservations) == 1
    old_job = s.service.store.get_task(old_id)
    assert wechat_details(s, old_id)['web_url_recovery']['state'] == 'eligible'
    assert submit_wechat(s).json()['task_id'] == old_id
    view = s.client.get('/api/sources/' + old_source['id']).json()
    assert view['source']['web_origin']['final_url'] == WECHAT_URL
    assert 'isolated-fixture' not in view['current']['result']['web_origin']['final_url']
    assert s.client.post(f'/api/tasks/{old_id}/recover-wechat', json={}).status_code == 403
    for bad in ({'expected_version_id': 'stale'}, {'max_cost_cny': 0.74},
                {'allow_paid': False}, {'allow_third_party': False}):
        response = s.client.post(f'/api/tasks/{old_id}/recover-wechat', headers=s.headers,
                                 json={**{'expected_version_id': vid, 'max_cost_cny': 0.75,
                                          'allow_paid': True, 'allow_third_party': True}, **bad})
        assert response.status_code >= 400
    assert len(s.service.store.list_tasks()) == 1

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda _: request_recovery(s, old_id, vid).json(), range(3)))
    assert sum(not r['duplicate'] for r in results) == 1
    recovered = results[0]['task_id']
    assert recovered != old_id and {r['task_id'] for r in results} == {recovered}
    assert submit_wechat(s).json()['task_id'] == recovered
    relation = wechat_details(s, old_id)['web_url_recovery']
    assert relation == dict(state='pending', role='original', original_task_id=old_id,
                            original_version_id=vid, recovery_task_id=recovered)
    with pytest.raises(WorkflowError, match='wechat_recovery_not_available'):
        s.service.store.review(old_source['id'], vid, old_version['content_sha256'], 99, 'approve', 'test')
    s.provider.summarize.assert_not_called()
    assert s.service.process_next()['dispatch_state'] == 'done'
    old = wechat_details(s, old_id)
    new = wechat_details(s, recovered)
    assert old['web_url_recovery']['state'] == 'ready' and not old['awaiting_review']
    assert new['web_url_recovery']['role'] == 'recovery' and new['awaiting_review']
    assert new['source_id'] != old_source['id']
    assert s.service.store.get_source(old_source['id']) == old_source
    assert s.service.store.get_task(old_id) == old_job
    assert s.service.store.get_version(vid) == old_version
    assert not s.service.store.eligible_sources()
    historical = s.client.get('/api/sources/' + old_source['id']).json()['source']
    assert historical['web_url_misimported'] and historical['review_status'] == 'misimported'
    assert old_source['id'] not in {item['id'] for item in s.service.sources({'reviews': ['pending']})['items']}
    assert submit_wechat(s).json()['source_id'] == new['source_id']
    s.provider.summarize.assert_called_once_with(WECHAT_MARKDOWN, WECHAT_TITLE)
    assert s.converter.call_args.args[0] == WECHAT_URL
    current = s.service.store.get_version(new['view_version_id'])
    s.service.store.review(new['source_id'], current['id'], current['content_sha256'], 99, 'approve', 'test')
    assert {item['id'] for item in s.service.store.eligible_sources()} == {new['source_id']}
    with sqlite3.connect(ledger) as db:
        reservations = db.execute('SELECT * FROM reservations').fetchall()
    assert len(reservations) == 2 and previous_reservations[0] in reservations


def test_controlled_recovery_rechecks_review_status_before_queueing(legacy_wechat_incident):
    s, old_id, source, version = legacy_wechat_incident
    s.service.store.review(source['id'], version['id'], version['content_sha256'], 99, 'approve', 'test')
    assert 'web_url_recovery' not in wechat_details(s, old_id)
    response = request_recovery(s, old_id, version['id'])
    assert response.status_code >= 400 and response.json()['error'] == 'wechat_recovery_not_available'
    assert len(s.service.store.list_tasks()) == 1


def test_controlled_recovery_failure_keeps_original_and_sync_only_completes(legacy_wechat_incident, monkeypatch):
    s, original, source, version = legacy_wechat_incident
    task = request_recovery(s, original, version['id']).json()['task_id']
    with monkeypatch.context() as patch:
        patch.setattr(s.converter, 'side_effect', WebUrlError('wechat_provider_timeout'))
        assert s.service.process_next()['error'] == 'wechat_fallback_failed'
    assert wechat_details(s, original)['web_url_recovery']['state'] == 'pending'
    assert not s.client.get('/api/sources/' + source['id']).json()['source'].get('web_url_misimported')
    assert retry_wechat(s, task).status_code == 200
    with monkeypatch.context() as patch:
        patch.setattr('personalkb.content_storage.write', Mock(side_effect=OSError('disk unavailable')))
        assert s.service.process_next()['error'] == 'url_sync_pending'
    assert wechat_details(s, original)['web_url_recovery']['state'] == 'pending'
    s.provider.summarize.assert_called_once()
    assert s.client.post(f'/api/tasks/{task}/retry', json={}, headers=s.headers).status_code == 200
    assert s.service.process_next()['dispatch_state'] == 'done'
    assert wechat_details(s, original)['web_url_recovery']['state'] == 'ready'
    assert s.service.store.get_version(version['id']) == version
    s.provider.summarize.assert_called_once()


def test_controlled_recovery_can_finalize_after_worker_interruption(legacy_wechat_incident, monkeypatch):
    s, original, _, version = legacy_wechat_incident
    task = request_recovery(s, original, version['id']).json()['task_id']
    with monkeypatch.context() as patch:
        patch.setattr(s.service.web_urls, 'check_sync', Mock(side_effect=WorkflowError('url_sync_pending')))
        assert s.service.process_next()['error'] == 'url_sync_pending'
    assert s.service.store.content_status(s.service.store.get_task(task)['source_id']) == 'synced'
    with s.service.store._tx() as db:
        db.execute("UPDATE web_dispatch SET state='working' WHERE task_id=?", (task,))
    assert s.service.process_next()['dispatch_state'] == 'done'
    assert wechat_details(s, original)['web_url_recovery']['state'] == 'ready'
    s.provider.summarize.assert_called_once()
