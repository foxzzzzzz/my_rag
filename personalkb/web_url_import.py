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
from .web_url_fetch import WebUrlError, fetch_web_page, normalize_url
from .workflow import ROOT, _hash, _root
from .workflow_store import WorkflowError


def _existing(connection, url, exclude_task=None):
    return connection.execute("""
        SELECT COALESCE(canonical.task_id, w.task_id) AS task_id, s.id AS source_id,
               CASE WHEN cs.synced_generation=0 THEN NULL ELSE s.current_version_id END AS current_version_id,
               s.deleted, COALESCE(canonical.final_url, w.final_url) AS final_url
        FROM web_url_imports w
        JOIN tasks t ON t.id=COALESCE(w.duplicate_task_id, w.task_id)
        JOIN sources s ON s.id=t.source_id
        LEFT JOIN content_sync cs ON cs.source_id=s.id
        LEFT JOIN web_url_imports canonical ON canonical.task_id=w.duplicate_task_id
        WHERE (w.url=? OR w.final_url=?) AND w.task_id IS NOT ?
        ORDER BY w.fetched_at IS NULL, w.duplicate_task_id IS NOT NULL
        LIMIT 1
    """, (url, url, exclude_task)).fetchone()


def web_url_retry(connection, task_id, allow_paid, web_config):
    if not connection.execute('SELECT 1 FROM web_url_imports WHERE task_id=?', (task_id,)).fetchone():
        return False
    if not web_config.get('live_html_enabled', False):
        raise WorkflowError('url_import_disabled')
    if allow_paid is not True:
        raise WorkflowError('paid_consent_required')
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
            return config
        except (OSError, KeyError, ValueError, TypeError, OverflowError):
            raise WorkflowError('invalid_config') from None

    def public_settings(self):
        if not self.web_config.get('live_html_enabled', False):
            return {'enabled': False, 'max_cost_cny': None}
        try:
            self.settings()
            return {'enabled': True, 'max_cost_cny': float(self.html_config()['reserve_cny'])}
        except WorkflowError:
            return {'enabled': False, 'max_cost_cny': None}

    def submit(self, payload):
        if not self.web_config.get('live_html_enabled', False):
            raise WorkflowError('url_import_disabled')
        if payload.get('allow_paid') is not True:
            raise WorkflowError('paid_consent_required')
        cap = Decimal(str(self.html_config()['reserve_cny']))
        amount = payload.get('max_cost_cny')
        if type(amount) not in (int, float) or Decimal(str(amount)) != cap:
            raise WorkflowError('url_fee_changed')
        try:
            url = normalize_url(payload.get('url'), max_url_length=self.settings()['max_url_length'])
        except WebUrlError as exc:
            raise WorkflowError(exc.code) from None

        with self.store._tx() as db:
            existing = _existing(db, url)
            if existing:
                if existing['deleted']:
                    raise WorkflowError('source_deleted')
                return {'task_id': existing['task_id'], 'duplicate': True,
                        'source_id': existing['source_id'] if existing['current_version_id'] else None}

            source_id, task_id = uuid.uuid4().hex, uuid.uuid4().hex
            pending_digest = hashlib.sha256(f'pending-web-url:{source_id}'.encode('ascii')).hexdigest()
            name = urlsplit(url).hostname + '.html'
            db.execute("""INSERT INTO sources(id,kind,sha256,original_name,blob_relpath)
                          VALUES(?,'html',?,?,?)""", (source_id, pending_digest, name, f'originals/{pending_digest}'))
            db.execute("INSERT INTO tasks(id,source_id,status) VALUES(?,?,'queued')", (task_id, source_id))
            db.execute('INSERT INTO web_url_imports(task_id,url,max_cost_cny) VALUES(?,?,?)',
                       (task_id, url, str(cap)))
            db.execute("""INSERT INTO web_dispatch(task_id,mode,state,requested,processing_mode)
                          VALUES(?,'run','pending',?,'model')""", (task_id, time.time()))
        return {'task_id': task_id, 'source_id': None, 'duplicate': False}

    def find_job(self, task_id):
        with self.store._tx() as db:
            row = db.execute('SELECT * FROM web_url_imports WHERE task_id=?', (task_id,)).fetchone()
            return dict(row) if row else None

    def check_sync(self, source_id):
        if self.store.content_root and self.store.content_status(source_id) != 'synced':
            raise WorkflowError('url_sync_pending')

    def source_origin(self, source_id):
        with self.store._tx() as db:
            row = db.execute("""
                SELECT w.url,w.final_url,w.fetched_at
                FROM web_url_imports w JOIN tasks t ON t.id=w.task_id
                WHERE t.source_id=? AND w.fetched_at IS NOT NULL AND w.duplicate_task_id IS NULL
            """, (source_id,)).fetchone()
            return dict(row) if row else None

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
            existing = _existing(db, job['url'], task_id)
            if existing:
                self._resolve_duplicate(db, task, existing, existing['final_url'] or job['url'])
                return None
        try:
            page = fetch_web_page(job['url'], self.settings())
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
                existing = _existing(db, page.final_url, task_id)
                if existing and existing['final_url']:
                    self._resolve_duplicate(db, task, existing, page.final_url)
                    return None
                if path.is_symlink() or (path.exists() and _hash(path) != digest):
                    raise WorkflowError('source_integrity')
                if not path.exists():
                    os.replace(temp, path)
                db.execute('UPDATE sources SET sha256=?,blob_relpath=? WHERE id=?',
                           (digest, f'originals/{digest}', task['source_id']))
                db.execute('UPDATE web_url_imports SET final_url=?,fetched_at=? WHERE task_id=?',
                           (page.final_url, page.fetched_at, task_id))
                return self.store._row(db, 'sources', task['source_id'])
        finally:
            temp.unlink(missing_ok=True)
