"""Live stage permissions for one explicit calada or imported review workspace."""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from typing import Any

from salabret_pipeline.project import run_operators
from salabret_pipeline.project_test import is_completed_project_manifest
from salabret_review.workspace import workspace_metadata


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


def recorded_calada_fields(workspace: Path) -> list[tuple[str, str]]:
    """Read the recorded plan and result summary from a portable GeoPackage."""
    run = workspace_metadata(workspace, "run")
    imagery = workspace_metadata(workspace, "imagery")
    source = workspace_metadata(workspace, "source")
    models = workspace_metadata(workspace, "models")
    segmenter = workspace_metadata(workspace, "segmenter")
    counts = workspace_metadata(workspace, "outputs").get("counts")
    counts = counts if isinstance(counts, dict) else {}
    region = source.get("region")
    try:
        operators = run_operators(run)
    except ValueError:
        operators = ()
    ortho = " · ".join(str(imagery[key]) for key in ("provider", "product", "year") if imagery.get(key))
    states = {"ok": "correcte", "skipped": "omés", "failed": "ha fallat", "partial": "parcial"}
    model_names = [
        f"{name} ({states[result['status']]})"
        if isinstance(result, dict) and isinstance(result.get("status"), str) and result["status"] in states
        else name
        for name, result in models.items()
    ]
    if not model_names and isinstance(run.get("models_requested"), list):
        model_names = [name for name in run["models_requested"] if isinstance(name, str)]
    prepare_only = run.get("prepare_only")
    mode = None
    if isinstance(prepare_only, bool):
        mode = "Només preparació" if prepare_only else "Preparació i inferència"
    fields = [
        ("Mode", mode),
        ("Capa de llavors", source.get("layer")),
        ("Llavors seleccionades", source.get("selected_seed_count")),
        ("Regió del pla", f"{region.get('crs', '')} · {region.get('bbox', '')}" if isinstance(region, dict) else None),
        ("Ortofoto", ortho),
        ("Resolució (m/px)", imagery.get("resolution_m")),
        ("Context (m)", imagery.get("context_size_m")),
        ("Models", ", ".join(model_names)),
        ("Segmentador", segmenter.get("model_name")),
        ("Dispositiu", run.get("device_requested")),
        ("Executada per", ", ".join(operators)),
        ("Data de finalització", run.get("completed_at")),
        ("Durada (s)", run.get("duration_s")),
        ("Xips", counts.get("chips")),
        ("Màscares en el resultat", counts.get("review_masks", counts.get("masks"))),
    ]
    return [(label, str(value)) for label, value in fields
            if isinstance(value, (str, float, int)) and value != ""]


def stage_permissions(workspace_id: str | None, path: Path | None, reason: str,
                      *, minimum_accepted: int, external: bool = False) -> dict[str, Any]:
    """Evaluate stage access and review completion from one read-only snapshot."""
    pending = total = accepted = proposals = 0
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
                total, pending, accepted = db.execute("""SELECT count(*),
                    count(CASE WHEN i.review_state != 'reviewed' THEN 1 END),
                    count(CASE WHEN i.review_state = 'reviewed' AND i.decision = 'include' THEN 1 END)
                    FROM gr_items i JOIN gr_collections c USING(collection_id) WHERE c.purpose='mask_output'""").fetchone()
                if 'gr_geometry_proposals' in tables:
                    proposals, = db.execute("SELECT count(*) FROM gr_geometry_proposals WHERE state='submitted'").fetchone()
                event = db.execute("SELECT event_id,created_at FROM gr_audit_events WHERE action!='geojson_exported' ORDER BY event_id DESC LIMIT 1").fetchone()
                revision = json.dumps([path.stat().st_ino, event, total, pending, accepted, proposals])
        except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError):
            reason = 'No es pot verificar el resultat de l’eixida.'
    elif not reason:
        reason = 'Falta el GeoPackage de revisió.'
    minimum_reason = (
        f'Cal acceptar almenys una màscara ({accepted} de 1).'
        if minimum_accepted == 1
        else f'Cal acceptar almenys {minimum_accepted} màscares ({accepted} de {minimum_accepted}).'
    ) if accepted < minimum_accepted else ''
    next_stage_reason = reason or minimum_reason
    return {'review': not reason, 'analysis': not next_stage_reason, 'export': not next_stage_reason,
            'reasons': {'review': reason, 'analysis': next_stage_reason, 'export': next_stage_reason},
            'review_complete': not reason and not pending and not proposals,
            'pending': pending, 'accepted': accepted, 'total': total, 'revision': revision,
            'workspace_id': workspace_id}
