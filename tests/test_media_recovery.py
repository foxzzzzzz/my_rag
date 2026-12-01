import hashlib
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from personalkb import maintenance, workflow
from personalkb.media_recovery import recover
from personalkb.runtime_guard import runtime_guard
from personalkb.workflow_store import WorkflowError


@pytest.fixture
def library(tmp_path):
    data = tmp_path / 'data'
    cfg = json.loads(Path('config/workflow.json').read_text(encoding='utf-8-sig'))
    cfg['data_dir'] = str(data)
    wp = tmp_path / 'workflow.json'; wp.write_text(json.dumps(cfg), encoding='utf-8')
    ledger = tmp_path / 'budget.sqlite'
    with sqlite3.connect(ledger) as db: db.execute('CREATE TABLE ledger(x)')
    cp = tmp_path / 'maintenance.json'
    cp.write_text(json.dumps({'workflow_config': str(wp), 'backup_root': str(tmp_path / 'backup'), 'ledger_paths': [str(ledger)], 'keep_snapshots': 4, 'min_free_bytes': 0}), encoding='utf-8')
    config = maintenance.load_config(cp)
    store = workflow.make_store(config['_workflow'])
    raw = b'original video'
    sha = hashlib.sha256(raw).hexdigest()
    target = data / 'originals' / sha
    target.parent.mkdir(); target.write_bytes(raw)
    entry = store.import_source('video', sha, 'video.mp4', 'originals/' + sha)
    sid = entry['source']['id']
    tid = entry['task']['id']
    task = store.claim_specific(tid, 'test')
    work = data / 'video-work' / tid
    work.mkdir(parents=True)
    frame = b'jpeg'
    frame_sha = hashlib.sha256(frame).hexdigest()
    (work / 'frame.jpg').write_bytes(frame)
    (work / 'media-manifest.json').write_text(json.dumps({'frames': [
        {'index': 0, 'file': 'frame.jpg', 'sha256': frame_sha}]}), encoding='utf-8')
    result = dict(title='Video', body='Body', summary='Summary', notes='Notes',
                  scheme_id='s', scheme_version='1', output_kind='machine_initial',
                  provenance='local_extraction', transcript='speech', visual='scene',
                  evidence=[{'text': 'evidence'}],
                  frames=[{'index': 0, 'seconds': 0, 'sha256': frame_sha}])
    version = store.finish(tid, task['lease_token'], result)
    store.review(sid, version['id'], version['content_sha256'], 99, 'approve', 'tester')
    snap = maintenance.create(config)
    with sqlite3.connect(store.db_path) as db:
        db.execute('CREATE TABLE media_retention(source_id TEXT PRIMARY KEY, sha256 TEXT, blob_relpath TEXT, status TEXT, removed_at TEXT)')
        db.execute("INSERT INTO media_retention VALUES(?,?,?,'removed','now')", (sid, sha, 'originals/' + sha))
    target.unlink()
    return config, store, sid, snap, target, raw


def test_recover_and_retry_preserves_history(library):
    config, store, sid, snap, target, raw = library
    with sqlite3.connect(store.db_path) as db:
        before = {t: db.execute('SELECT * FROM ' + t).fetchall() for t in ('sources', 'tasks', 'versions', 'reviews')}
    assert len(before['versions']) == len(before['reviews']) == 1
    assert recover(config, sid, snap)['status'] == 'restored'
    assert target.read_bytes() == raw
    assert maintenance.media_status(store, sid)['available']
    assert recover(config, sid, snap)['status'] == 'already_restored'
    with sqlite3.connect(store.db_path) as db:
        assert before == {t: db.execute('SELECT * FROM ' + t).fetchall() for t in before}
        assert db.execute('SELECT status FROM media_retention').fetchone()[0] == 'restored'
    from personalkb.web_service import WebService
    service = WebService.__new__(WebService)
    service.store = store
    service.wc = config['_workflow']
    assert service.original(sid)[0].read_bytes() == raw
    assert maintenance.media_status(store, sid) == {'available': True, 'status': 'available'}


@pytest.mark.parametrize('failure', ['snapshot', 'path', 'sha', 'marker', 'deleted', 'kind', 'conflict', 'corrupt'])
def test_rejects_mismatch_without_changing_state(library, failure):
    config, store, sid, snap, target, raw = library
    with sqlite3.connect(store.db_path) as db:
        if failure == 'path': db.execute("UPDATE sources SET blob_relpath='originals/other' WHERE id=?", (sid,))
        if failure == 'sha': db.execute("UPDATE sources SET sha256=? WHERE id=?", ('a' * 64, sid))
        if failure == 'marker': db.execute("UPDATE media_retention SET sha256=? WHERE source_id=?", ('a' * 64, sid))
        if failure == 'deleted': db.execute('UPDATE sources SET deleted=1 WHERE id=?', (sid,))
        if failure == 'kind': db.execute("UPDATE sources SET kind='html' WHERE id=?", (sid,))
    if failure == 'conflict': target.write_bytes(b'different')
    if failure == 'snapshot': snap = 'a' * 64
    if failure == 'corrupt': (Path(config['backup_root']) / 'objects' / hashlib.sha256(raw).hexdigest()).write_bytes(b'bad')
    with pytest.raises(WorkflowError): recover(config, sid, snap)
    assert target.read_bytes() == b'different' if failure == 'conflict' else not target.exists()
    with sqlite3.connect(store.db_path) as db:
        assert db.execute('SELECT count(*) FROM media_retention').fetchone()[0] == 1


def test_reconcile_installed_file_and_guard(library):
    config, store, sid, snap, target, raw = library
    target.write_bytes(raw)  # Prior run installed bytes but did not commit marker removal.
    with runtime_guard(store.data_root, 'web'):
        with pytest.raises(WorkflowError, match='maintenance_busy'): recover(config, sid, snap)
    assert recover(config, sid, snap)['status'] == 'restored'


def test_unmarked_original_is_not_claimed(library):
    config, store, sid, snap, target, raw = library
    target.write_bytes(raw)
    with sqlite3.connect(store.db_path) as db: db.execute('DELETE FROM media_retention')
    with pytest.raises(WorkflowError, match='retention_marker_missing'): recover(config, sid, snap)


def test_restored_marker_with_missing_bytes_can_be_repaired(library):
    config, store, sid, snap, target, raw = library
    recover(config, sid, snap)
    target.unlink()
    assert recover(config, sid, snap)['status'] == 'restored'
    assert target.read_bytes() == raw


def test_stale_stage_excluded_from_backup_and_reclaimed(library):
    config, store, sid, snap, target, raw = library
    stage = target.parent / ('.media-recovery-' + hashlib.sha256(raw).hexdigest() + '.tmp')
    stage.write_bytes(b'partial')
    extra = target.parent / '.media-recovery-unrelated.tmp'
    extra.write_bytes(b'keep')
    other_snapshot = maintenance.create(config)
    names = {x['path'] for x in maintenance.verify(config, other_snapshot)['files']}
    assert 'workflow/originals/' + stage.name not in names
    assert 'workflow/originals/' + extra.name in names
    assert recover(config, sid, snap)['status'] == 'restored'
    assert not stage.exists()
    assert target.read_bytes() == raw


def test_cli_recovers_media(library):
    config, store, sid, snap, target, raw = library
    config_path = Path(config['workflow_config']).parent / 'maintenance.json'
    result = subprocess.run([sys.executable, '-m', 'tools.maintenance', '--config',
                             str(config_path), 'recover-media', sid, snap],
                            capture_output=True, text=True, check=True)
    assert json.loads(result.stdout)['status'] == 'restored'
    assert target.read_bytes() == raw


def test_registered_stage_name_is_protected_and_backed_up(library):
    config, store, sid, snap, target, raw = library
    stage = target.parent / ('.media-recovery-' + hashlib.sha256(raw).hexdigest() + '.tmp')
    stage.write_bytes(b'legacy original')
    other = store.import_source('html', hashlib.sha256(b'legacy original').hexdigest(),
                                'legacy.html', 'originals/./' + stage.name)
    with sqlite3.connect(store.db_path) as db:
        db.execute('UPDATE sources SET deleted=1 WHERE id=?', (other['source']['id'],))
    fresh = maintenance.create(config)
    paths = {item['path'] for item in maintenance.verify(config, fresh)['files']}
    assert 'workflow/originals/' + stage.name in paths
    with pytest.raises(WorkflowError, match='recovery_stage_conflict'):
        recover(config, sid, snap)
    assert stage.read_bytes() == b'legacy original'
    assert not target.exists()
    with sqlite3.connect(store.db_path) as db:
        assert db.execute('SELECT status FROM media_retention WHERE source_id=?', (sid,)).fetchone()[0] == 'removed'
