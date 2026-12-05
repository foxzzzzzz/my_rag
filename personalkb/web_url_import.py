"""Persist a single URL import and feed its captured HTML to the regular pipeline."""
import hashlib
import json
import math
import os
import shutil
import time
import uuid
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

from .html_pipeline import load_html_config
from .web_url_fetch import (
    WebUrlError, fetch_web_page, is_wechat_verification_url, normalize_url, public_wechat_url, wechat_markdown_page,
)
from .wechat_article_providers import read_wechat_article
from .workflow import ROOT, _hash, _root
from .workflow_store import WorkflowError


def _existing(connection, url, exclude_task=None, recovery_of=None):
    return connection.execute("""
        SELECT COALESCE(canonical.task_id, w.task_id) AS task_id, s.id AS source_id,
               CASE WHEN cs.synced_generation=0 THEN NULL ELSE s.current_version_id END AS current_version_id,
               s.deleted, COALESCE(canonical.final_url, w.final_url) AS final_url
        FROM web_url_imports w
        JOIN tasks t ON t.id=COALESCE(w.duplicate_task_id, w.task_id)
        JOIN sources s ON s.id=t.source_id
        LEFT JOIN content_sync cs ON cs.source_id=s.id
        LEFT JOIN web_url_imports canonical ON canonical.task_id=w.duplicate_task_id
        LEFT JOIN web_url_recoveries replacement ON replacement.recovery_task_id=t.id
        LEFT JOIN web_url_recoveries replaced ON replaced.original_task_id=t.id
        WHERE (w.url=? OR w.final_url=?) AND w.task_id IS NOT ? AND t.id IS NOT ? AND t.id IS NOT ?
              AND replaced.completed_at IS NULL
        ORDER BY replacement.recovery_task_id IS NULL, w.fetched_at IS NULL, w.duplicate_task_id IS NOT NULL
        LIMIT 1
    """, (url, url, exclude_task, exclude_task, recovery_of)).fetchone()


def recoverable_wechat(row, reviewed):
    """A legacy success that saved a verified challenge route as its current version."""
    return (row['status'] == 'succeeded' and not row['deleted'] and row['provider'] is None
            and row['fetched_at'] and not row['duplicate_task_id']
            and row['result_version_id'] and row['result_version_id'] == row['current_version_id']
            and row['result_version_id'] not in reviewed and public_wechat_url(row['url'] or '')
            and is_wechat_verification_url(row['final_url'] or ''))


_WECHAT_PROVIDERS = {'litemarkdown', 'mp2md'}
_WECHAT_TERMINAL = {'url_access_required', 'url_target_blocked', 'wechat_source_unavailable',
                    'wechat_provider_source_unavailable'}


def _wechat_settings(config):
    wechat = config.get('wechat', {'enabled': False, 'order': [], 'providers': {}})
    order, providers = wechat['order'], wechat['providers']
    if (type(wechat['enabled']) is not bool or not isinstance(order, list) or not isinstance(providers, dict)
            or not set(order) <= _WECHAT_PROVIDERS or len(set(order)) != len(order) or set(order) != providers.keys()):
        raise ValueError()
    if not order and not wechat['enabled']:
        return wechat
    if (type(wechat['max_title_chars']) is not int or wechat['max_title_chars'] <= 0
            or type(wechat['quota_timezone_hours']) is not int or not -12 <= wechat['quota_timezone_hours'] <= 14):
        raise ValueError()
    for provider in providers.values():
        address = urlsplit(provider['url'])
        assets = provider.get('allowed_asset_urls', [])
        if (type(provider['enabled']) is not bool or address.scheme != 'https' or not address.hostname
                or address.username is not None or address.port not in (None, 443)
                or not isinstance(provider['allowed_hosts'], list) or address.hostname not in provider['allowed_hosts']
                or any(not isinstance(host, str) or '.' not in host or not all(c.isalnum() or c in '.-' for c in host)
                       for host in provider['allowed_hosts'])
                or not isinstance(assets, list)
                or any(not isinstance(asset, str) or not asset.startswith('https://')
                       or normalize_url(asset, max_url_length=config['max_url_length']) != asset for asset in assets)
                or any(type(provider[key]) is not int or provider[key] <= 0
                       for key in ('timeout_seconds', 'max_response_bytes', 'daily_limit'))
                or any(type(provider[key]) is not int or provider[key] < 0
                       for key in ('input_delay_ms', 'cooldown_seconds'))):
            raise ValueError()
    return wechat


def web_url_retry(connection, task_id, allow_paid, web_config, *, new_round=False,
                  allow_third_party=False, max_cost_cny=None):
    job = connection.execute('SELECT * FROM web_url_imports WHERE task_id=?', (task_id,)).fetchone()
    if not job:
        return False
    if not web_config.get('live_html_enabled', False):
        raise WorkflowError('url_import_disabled')
    if allow_paid is not True:
        raise WorkflowError('paid_consent_required')
    if new_round and public_wechat_url(job['url']):
        cap = Decimal(str(load_html_config(ROOT / web_config['html_pipeline_config'])['reserve_cny']))
        if Decimal(job['max_cost_cny']) != cap:
            if type(max_cost_cny) not in (int, float) or Decimal(str(max_cost_cny)) != cap:
                raise WorkflowError('url_fee_changed')
        connection.execute('''UPDATE web_url_imports SET allow_third_party=MAX(allow_third_party,?),
                            max_cost_cny=?,fetch_round=fetch_round+1 WHERE task_id=?''',
                           (int(allow_third_party), str(cap), task_id))
    return True


class WebUrlImport:
    def __init__(self, service):
        self.store = service.store
        self.workflow_config = service.wc
        self.web_config = service.webcfg

    def html_config(self):
        return load_html_config(ROOT / self.web_config['html_pipeline_config'])

    def settings(self):
        try:
            configured = self.web_config.get('web_url_import_config')
            path = ROOT / configured if configured else Path(__file__).with_name('web_url_import_defaults.json')
            config = json.loads(path.read_text(encoding='utf-8-sig'))
            for name in ('max_url_length', 'max_response_bytes', 'max_text_chars', 'min_text_chars'):
                if type(config[name]) is not int or config[name] <= 0:
                    raise ValueError()
            seconds, redirects = config['timeout_seconds'], config['max_redirects']
            if (type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds <= 0
                    or type(redirects) is not int or redirects < 0
                    or config['min_text_chars'] > config['max_text_chars']):
                raise ValueError()
            config['max_response_bytes'] = min(config['max_response_bytes'], self.workflow_config['max_html_bytes'])
            config['wechat'] = _wechat_settings(config)
            return config
        except (OSError, KeyError, ValueError, TypeError, OverflowError, WebUrlError):
            raise WorkflowError('invalid_config') from None

    def public_settings(self):
        if not self.web_config.get('live_html_enabled', False):
            return {'enabled': False, 'max_cost_cny': None}
        try:
            wechat = self.settings()['wechat']
            return {'enabled': True, 'max_cost_cny': float(self.html_config()['reserve_cny']),
                    'wechat_fallback_enabled': wechat['enabled'] and any(p['enabled'] for p in wechat['providers'].values())}
        except WorkflowError:
            return {'enabled': False, 'max_cost_cny': None}

    def _authorized_cap(self, payload):
        if not self.web_config.get('live_html_enabled', False):
            raise WorkflowError('url_import_disabled')
        if payload.get('allow_paid') is not True:
            raise WorkflowError('paid_consent_required')
        cap = Decimal(str(self.html_config()['reserve_cny']))
        amount = payload.get('max_cost_cny')
        if type(amount) not in (int, float) or Decimal(str(amount)) != cap:
            raise WorkflowError('url_fee_changed')
        return cap

    def submit(self, payload):
        cap = self._authorized_cap(payload)
        settings = self.settings()
        allow_third_party = payload.get('allow_third_party', False)
        if type(allow_third_party) is not bool:
            raise WorkflowError('invalid_request')
        try:
            url = normalize_url(payload.get('url'), max_url_length=settings['max_url_length'])
        except WebUrlError as exc:
            raise WorkflowError(exc.code) from None
        public_url = public_wechat_url(url)
        if public_url:
            url = public_url
        allow_third_party = bool(public_url and allow_third_party and settings['wechat']['enabled'])

        with self.store._tx() as db:
            existing = _existing(db, url)
            if existing:
                if existing['deleted']:
                    raise WorkflowError('source_deleted')
                return {'task_id': existing['task_id'], 'duplicate': True,
                        'source_id': existing['source_id'] if existing['current_version_id'] else None}

            return self._enqueue(db, url, cap, allow_third_party)

    def _enqueue(self, db, url, cap, allow_third_party):
        source_id, task_id = uuid.uuid4().hex, uuid.uuid4().hex
        pending_digest = hashlib.sha256(f'pending-web-url:{source_id}'.encode('ascii')).hexdigest()
        name = urlsplit(url).hostname + '.html'
        db.execute("""INSERT INTO sources(id,kind,sha256,original_name,blob_relpath)
                      VALUES(?,'html',?,?,?)""", (source_id, pending_digest, name, f'originals/{pending_digest}'))
        db.execute("INSERT INTO tasks(id,source_id,status) VALUES(?,?,'queued')", (task_id, source_id))
        db.execute('INSERT INTO web_url_imports(task_id,url,max_cost_cny,allow_third_party) VALUES(?,?,?,?)',
                   (task_id, url, str(cap), int(allow_third_party)))
        db.execute("""INSERT INTO web_dispatch(task_id,mode,state,requested,processing_mode)
                      VALUES(?,'run','pending',?,'model')""", (task_id, time.time()))
        return {'task_id': task_id, 'source_id': None, 'duplicate': False}

    def recover(self, task_id, payload):
        cap = self._authorized_cap(payload)
        if payload.get('allow_third_party') is not True:
            raise WorkflowError('wechat_consent_required')
        expected = payload.get('expected_version_id')
        if not isinstance(expected, str) or not expected:
            raise WorkflowError('wechat_recovery_not_available')
        self.settings()
        with self.store._tx() as db:
            previous = db.execute('SELECT * FROM web_url_recoveries WHERE original_task_id=?', (task_id,)).fetchone()
            if (previous and previous['original_version_id'] == expected
                    and db.execute('SELECT 1 FROM tasks WHERE id=?', (previous['recovery_task_id'],)).fetchone()):
                return {'task_id': previous['recovery_task_id'], 'source_id': None, 'duplicate': True}
            legacy = db.execute('''SELECT w.*, t.status, s.id AS source_id, s.deleted, s.current_version_id,
                       r.version_id AS result_version_id, cs.generation, cs.synced_generation
                FROM web_url_imports w JOIN tasks t ON t.id=w.task_id JOIN sources s ON s.id=t.source_id
                JOIN task_results r ON r.task_id=t.id LEFT JOIN content_sync cs ON cs.source_id=s.id
                WHERE w.task_id=?''', (task_id,)).fetchone()
            if previous or not legacy or legacy['result_version_id'] != expected:
                raise WorkflowError('wechat_recovery_not_available')
            reviews = {r[0] for r in db.execute('SELECT version_id FROM reviews WHERE version_id=?', (expected,))}
            if (not recoverable_wechat(legacy, reviews)
                    or self.store.content_root and legacy['generation'] != legacy['synced_generation']):
                raise WorkflowError('wechat_recovery_not_available')
            url = public_wechat_url(legacy['url'])
            if _existing(db, url, recovery_of=task_id):
                raise WorkflowError('wechat_recovery_not_available')
            queued = self._enqueue(db, url, cap, True)
            db.execute('''INSERT INTO web_url_recoveries(original_task_id,original_source_id,original_version_id,recovery_task_id)
                          VALUES(?,?,?,?)''', (task_id, legacy['source_id'], expected, queued['task_id']))
            return queued

    def find_job(self, task_id):
        with self.store._tx() as db:
            row = db.execute('''SELECT w.*, r.original_task_id AS recovery_of FROM web_url_imports w
                LEFT JOIN web_url_recoveries r ON r.recovery_task_id=w.task_id WHERE w.task_id=?''', (task_id,)).fetchone()
            return dict(row) if row else None

    def check_sync(self, source_id):
        if self.store.content_root and self.store.content_status(source_id) != 'synced':
            raise WorkflowError('url_sync_pending')
        with self.store._tx() as db:
            db.execute('''UPDATE web_url_recoveries SET completed_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
                WHERE completed_at IS NULL AND recovery_task_id IN (
                    SELECT t.id FROM tasks t JOIN task_results r ON r.task_id=t.id
                    JOIN web_url_imports w ON w.task_id=t.id
                    JOIN sources s ON s.id=t.source_id
                    WHERE s.id=? AND s.deleted=0 AND t.status='succeeded' AND w.provider IS NOT NULL)''', (source_id,))

    def source_origin(self, source_id):
        with self.store._tx() as db:
            row = db.execute("""
                SELECT w.url,w.final_url,w.fetched_at,w.provider
                FROM web_url_imports w JOIN tasks t ON t.id=w.task_id
                WHERE t.source_id=? AND w.fetched_at IS NOT NULL AND w.duplicate_task_id IS NULL
            """, (source_id,)).fetchone()
            if not row:
                return None
            origin = dict(row)
            if origin['provider'] is None:
                origin.pop('provider')
            return origin

    def _start_attempt(self, task_id, token, round_number, provider, policy=None, quota_offset=0):
        now = time.time()
        with self.store._tx() as db:
            self.store._lease(db, task_id, token, now)
            keys = (task_id, round_number, provider)
            existing = db.execute('SELECT status,reason FROM web_url_attempts WHERE task_id=? AND round=? AND provider=?',
                                  keys).fetchone()
            if existing:
                if existing['status'] == 'running':
                    db.execute('''UPDATE web_url_attempts SET status='failed',reason='wechat_attempt_interrupted'
                                  WHERE task_id=? AND round=? AND provider=?''', keys)
                    return 'wechat_attempt_interrupted'
                return existing['reason'] or 'wechat_attempt_interrupted'
            reason = None
            if policy is not None:
                offset = quota_offset * 3600
                day_start = ((int(now) + offset) // 86400) * 86400 - offset
                if not policy['enabled']:
                    reason = 'wechat_provider_disabled'
                else:
                    since = min(day_start, now - policy['cooldown_seconds'])
                    count, latest = db.execute('''SELECT COUNT(CASE WHEN started>=? THEN 1 END), MAX(started)
                        FROM web_url_attempts WHERE provider=? AND submitted=1 AND started>=?''',
                                               (day_start, provider, since)).fetchone()
                    if count >= policy['daily_limit']:
                        reason = 'wechat_provider_quota'
                    elif latest is not None and now - latest < policy['cooldown_seconds']:
                        reason = 'wechat_provider_rate_limited'
            db.execute('''INSERT INTO web_url_attempts(task_id,round,provider,status,reason,started,submitted)
                          VALUES(?,?,?,?,?,?,?)''', (*keys, 'skipped' if reason else 'running', reason, now,
                                                    int(policy is not None and reason is None)))
            if not reason:
                db.execute("UPDATE tasks SET stage='web_fetch' WHERE id=?", (task_id,))
            return reason

    def _finish_attempt(self, db, job, provider, code=None):
        db.execute('''UPDATE web_url_attempts SET status=?,reason=? WHERE task_id=? AND round=? AND provider=?''',
                   ('failed' if code else 'succeeded', code, job['task_id'], job['fetch_round'], provider))

    def _wechat_page(self, task_id, token, job, config):
        policy = config['wechat']
        url = public_wechat_url(job['url'])
        providers = policy['order'] if policy['enabled'] and job['allow_third_party'] else []
        for provider in ('direct', *providers):
            provider_config = policy['providers'].get(provider)
            reason = self._start_attempt(task_id, token, job['fetch_round'], provider, provider_config,
                                         policy.get('quota_timezone_hours', 0))
            if not reason:
                try:
                    if provider == 'direct':
                        return fetch_web_page(url, config), provider
                    article = read_wechat_article(url, provider, provider_config)
                    return wechat_markdown_page(url, article.title, article.markdown, config), provider
                except WebUrlError as exc:
                    reason = exc.code
                    with self.store._tx() as db:
                        self.store._lease(db, task_id, token, time.time())
                        self._finish_attempt(db, job, provider, reason)
            if reason in _WECHAT_TERMINAL:
                raise WorkflowError('wechat_source_unavailable')
        if not providers:
            if policy['enabled'] and any(p['enabled'] for p in policy['providers'].values()) and not job['allow_third_party']:
                raise WorkflowError('wechat_consent_required')
            raise WorkflowError(reason)
        raise WorkflowError('wechat_fallback_failed')

    def _resolve_duplicate(self, db, task, existing, final_url):
        if existing['deleted']:
            raise WorkflowError('source_deleted')
        task_id = task['id']
        db.execute('UPDATE web_url_imports SET final_url=?,duplicate_task_id=? WHERE task_id=?',
                   (final_url, existing['task_id'], task_id))
        db.execute("""UPDATE tasks SET source_id=?,status='succeeded',stage='web_duplicate',
                      lease_token=NULL,lease_until=NULL,error_code=NULL WHERE id=?""",
                   (existing['source_id'], task_id))
        db.execute('DELETE FROM sources WHERE id=? AND current_version_id IS NULL', (task['source_id'],))

    def capture(self, task_id, token, job):
        if job['fetched_at']:
            return self.store.get_source(self.store.get_task(task_id)['source_id'])
        self.store.checkpoint(task_id, token, 'web_fetch')
        with self.store._tx() as db:
            task = self.store._lease(db, task_id, token, time.time())
            existing = _existing(db, job['url'], task_id, job.get('recovery_of'))
            if existing:
                if job.get('recovery_of'):
                    raise WorkflowError('wechat_recovery_not_available')
                self._resolve_duplicate(db, task, existing, existing['final_url'] or job['url'])
                return None
        config = self.settings()
        try:
            if public_wechat_url(job['url']):
                page, provider = self._wechat_page(task_id, token, job, config)
            else:
                page, provider = fetch_web_page(job['url'], config), None
        except WebUrlError as exc:
            raise WorkflowError(exc.code) from None

        # Bind the stored HTML snapshot to its originating URL. Distinct URLs
        # can return identical bytes and still require distinct provenance.
        identity = hashlib.sha256(job['url'].encode('utf-8')).hexdigest()
        snapshot = page.html + f'\n<!-- PersonalKB import {identity} -->\n'.encode('ascii')
        if len(snapshot) > self.workflow_config['max_html_bytes']:
            raise WorkflowError('url_body_too_large')
        digest = hashlib.sha256(snapshot).hexdigest()
        root = _root(self.workflow_config)
        directory = root / 'originals'
        directory.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(directory).free - len(snapshot) < self.workflow_config['min_free_bytes']:
            raise WorkflowError('disk_low')
        path = directory / digest
        temp = directory / f'.{uuid.uuid4().hex}.tmp'
        try:
            temp.write_bytes(snapshot)
            with self.store._tx() as db:
                task = self.store._lease(db, task_id, token, time.time())
                if provider:
                    self._finish_attempt(db, job, provider)
                existing = _existing(db, page.final_url, task_id, job.get('recovery_of'))
                if existing and existing['final_url']:
                    if job.get('recovery_of'):
                        raise WorkflowError('wechat_recovery_not_available')
                    self._resolve_duplicate(db, task, existing, page.final_url)
                    return None
                if path.is_symlink() or (path.exists() and _hash(path) != digest):
                    raise WorkflowError('source_integrity')
                if not path.exists():
                    os.replace(temp, path)
                db.execute('UPDATE sources SET sha256=?,blob_relpath=? WHERE id=?',
                           (digest, f'originals/{digest}', task['source_id']))
                db.execute('UPDATE web_url_imports SET final_url=?,fetched_at=?,provider=? WHERE task_id=?',
                           (page.final_url, page.fetched_at, provider, task_id))
                return self.store._row(db, 'sources', task['source_id'])
        finally:
            temp.unlink(missing_ok=True)
