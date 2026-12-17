"""Live stage permissions for one explicit calada or imported review workspace."""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from typing import Any

from salabret_pipeline.project_test import is_completed_project_manifest
from .jobs import JobStore


def inference_finished(run: dict, models: dict, segmenter: dict) -> bool:
    """A finished process may be prepare-only or contain a failed adapter."""
    if run.get('prepare_only', False) is not False or not is_completed_project_manifest({'run': run}):
        return False
    requested = run.get('models_requested') or list(models)
    if not requested or not isinstance(requested, list):
        return False
    states = [models[name].get('status') for name in requested if isinstance(name, str) and isinstance(models.get(name), dict)]
    return ('ok' in states and len(states) == len(requested) and all(s in {'ok', 'skipped'} for s in states)
            and segmenter.get('status') in {'ok', 'skipped'})


def stage_permissions(workspace_id: str | None, path: Path | None, reason: str, store: JobStore,
                      *, external: bool = False) -> dict[str, Any]:
    """Evaluate canonical mask state and the last analysed revision without opening a writer."""
    pending = total = proposals = 0
    revision = ''
    if not reason and path and workspace_id:
        try:
            with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
                db.execute('BEGIN')
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if external and 'run_metadata' in tables:
                    meta = {k: json.loads(v) for k,v in db.execute("SELECT section,value_json FROM run_metadata WHERE section IN ('run','models','segmenter')")}
                    if 'run' in meta and not inference_finished(meta['run'], meta.get('models', {}), meta.get('segmenter', {})):
                        reason = 'Aquest paquet no conté una inferència completada.'
                collections, = db.execute("SELECT count(*) FROM gr_collections WHERE purpose='mask_output'").fetchone()
                if not collections:
                    reason = 'Falta la col·lecció de màscares.'
                total, pending = db.execute("""SELECT count(*), count(CASE WHEN i.review_state != 'reviewed' THEN 1 END)
                    FROM gr_items i JOIN gr_collections c USING(collection_id) WHERE c.purpose='mask_output'""").fetchone()
                if 'gr_geometry_proposals' in tables:
                    proposals, = db.execute("SELECT count(*) FROM gr_geometry_proposals WHERE state='submitted'").fetchone()
                event = db.execute("SELECT event_id,created_at FROM gr_audit_events WHERE action!='geojson_exported' ORDER BY event_id DESC LIMIT 1").fetchone()
                revision = json.dumps([path.stat().st_ino, event, total, pending, proposals])
        except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError):
            reason = 'No es pot verificar el resultat de la calada.'
    elif not reason:
        reason = 'Falta el GeoPackage de revisió.'
    analysis_reason = reason or (f'Queden {pending} màscares i {proposals} propostes geomètriques per resoldre.' if pending or proposals else '')
    export_reason = analysis_reason or ('' if store.analysis_current(workspace_id, revision) else 'Obri Anàlisi i calcula les mètriques d’aquesta revisió.')
    return {'review': not reason, 'analysis': not analysis_reason, 'export': not export_reason,
            'reasons': {'review':reason, 'analysis':analysis_reason, 'export':export_reason},
            'pending':pending, 'total':total, 'revision':revision, 'workspace_id':workspace_id}
