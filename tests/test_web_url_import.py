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
from personalkb.web_url_fetch import WebUrlError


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
