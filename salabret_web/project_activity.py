"""Project-scoped HTTP session lifecycle and bounded, read-only activity history."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Body, Request

from salabret_pipeline.activity import ProjectActivity
from salabret_pipeline.project import ProjectContext

SESSION_HEADER = 'X-Salabret-Session'


def workspace_action(path: str, method: str) -> tuple[str, str] | None:
    """Coarse receipts only: never disclose a blind reviewer's vote, note or mask ID."""
    if path.endswith('/export.geojson'):
        return 'export','geojson'
    if method not in ('POST','PUT','PATCH','DELETE') or path.endswith((
        '/geometry-preview', '/geometry-preview/batch', '/save-status',
    )):
        return None
    if '/reviewers' in path:
        return 'review','reviewer_removed' if method == 'DELETE' else 'reviewer_added'
    if path.endswith('/workflow'): return 'review','workflow'
    if '/geometry' in path or path.endswith(('/manual', '/split', '/duplicate')): return 'review','geometry'
    return 'review','review_update'


def active_session(request: Request, project: ProjectContext) -> dict[str, str] | None:
    """Reject wrong-project, closed and unknown sessions before a domain mutation."""
    return ProjectActivity(project.root).current(request.headers.get(SESSION_HEADER))


def register_sessions(app: Any, load: Callable[[str], ProjectContext]) -> None:
    """Register explicit open/resume, rename, close and history operations."""
    @app.post('/api/control/projects/{slug}/sessions')
    def open_session(slug: str, request: Request) -> dict[str, Any]:
        log = ProjectActivity(load(slug).root)
        token = request.headers.get(SESSION_HEADER)
        session = log.current(token)
        return {**session,'token':token} if session else log.start()

    @app.patch('/api/control/projects/{slug}/sessions/current')
    def identify(slug: str, request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, str]:
        if not isinstance(payload.get('actor'), str):
            raise ValueError('Indica un àlies o deixa el nom buit per usar Furtiu.')
        return ProjectActivity(load(slug).root).change(request.headers.get(SESSION_HEADER,''),payload['actor'])

    @app.delete('/api/control/projects/{slug}/sessions/current', status_code=204)
    def close_session(slug: str, request: Request) -> None:
        ProjectActivity(load(slug).root).change(request.headers.get(SESSION_HEADER,''),None)

    @app.get('/api/control/projects/{slug}/activity')
    def activity(slug: str, before: int = 0, session_id: str = '', limit: int = 50) -> dict[str, Any]:
        return ProjectActivity(load(slug).root).history(before=before,session_id=session_id,limit=limit)
