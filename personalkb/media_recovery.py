"""Restore one retained original from a verified local cold snapshot."""
from contextlib import closing
from pathlib import Path, PurePosixPath
import os
import shutil
import sqlite3

from . import maintenance
from .runtime_guard import maintenance_guard
from .workflow_store import WorkflowError


def _sync_dir(path):
    if os.name == 'nt':
        return
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _make_parents(path):
    missing = []
    current = path
    while not current.exists():
        missing.append(current)
        current = current.parent
    maintenance._no_links(current)
    for directory in reversed(missing):
        directory.mkdir()
        _sync_dir(directory.parent)


def recover(config, source_id, snapshot):
    guard = maintenance._guard_store(config)
    with maintenance_guard(guard):
        manifest = maintenance.verify(config, snapshot)
        with closing(sqlite3.connect(guard.db_path)) as db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN IMMEDIATE')
            source = db.execute('SELECT * FROM sources WHERE id=?', (source_id,)).fetchone()
            if not source or source['deleted'] or source['kind'] not in ('video', 'mp4'):
                raise WorkflowError('invalid_recovery_source')
            rel = maintenance._safe_name(source['blob_relpath'])
            if not rel.startswith('originals/'):
                raise WorkflowError('unsafe_path')
            item = next((entry for entry in manifest['files'] if entry['path'] == 'workflow/' + rel), None)
            if not item or item['sha256'] != source['sha256']:
                raise WorkflowError('snapshot_original_mismatch')
            path = Path(guard.data_root).joinpath(*PurePosixPath(rel).parts)
            maintenance._no_links(path)
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='media_retention'").fetchone():
                raise WorkflowError('retention_marker_missing')
            marker = db.execute('SELECT * FROM media_retention WHERE source_id=?', (source_id,)).fetchone()
            if not marker:
                raise WorkflowError('retention_marker_missing')
            if marker['status'] not in ('planned', 'removed', 'restored') or marker['sha256'] != source['sha256'] or marker['blob_relpath'] != rel:
                raise WorkflowError('retention_conflict')
            stage = path.parent / ('.media-recovery-' + item['sha256'] + '.tmp')
            if maintenance._registered_blob_path(db, guard.data_root, stage):
                raise WorkflowError('recovery_stage_conflict')
            maintenance._no_links(stage)
            if stage.exists():
                if not stage.is_file():
                    raise WorkflowError('recovery_stage_conflict')
                stage.unlink()
                _sync_dir(stage.parent)
            if path.exists():
                if not path.is_file() or path.stat().st_size != item['size'] or maintenance._sha(path) != source['sha256']:
                    raise WorkflowError('recovery_target_conflict')
                # Persist the directory entry even when reconciling an interrupted run.
                _sync_dir(path.parent)
                if marker['status'] == 'restored':
                    return {'source_id': source_id, 'snapshot': snapshot, 'status': 'already_restored'}
            else:
                _make_parents(path.parent)
                maintenance._no_links(path)
                maintenance._space(path.parent, item['size'], config['min_free_bytes'])
                try:
                    with stage.open('xb') as out:
                        with open(Path(config['backup_root']) / 'objects' / item['sha256'], 'rb') as src:
                            shutil.copyfileobj(src, out)
                        out.flush()
                        os.fsync(out.fileno())
                    if stage.stat().st_size != item['size'] or maintenance._sha(stage) != item['sha256']:
                        raise WorkflowError('corrupt_object')
                    try:
                        os.link(stage, path)  # Atomic create, never replace another file.
                    except FileExistsError:
                        raise WorkflowError('recovery_target_conflict') from None
                    _sync_dir(path.parent)
                finally:
                    stage.unlink(missing_ok=True)
            db.execute("UPDATE media_retention SET status='restored', removed_at=NULL WHERE source_id=?", (source_id,))
            db.commit()
            return {'source_id': source_id, 'snapshot': snapshot, 'status': 'restored'}
