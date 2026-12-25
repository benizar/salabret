"""Project-scoped HTTP session lifecycle and bounded, read-only activity history."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import Body, HTTPException, Request

from salabret_pipeline.activity import ProjectActivity
from salabret_pipeline.project import ProjectContext
from .project_preferences import project_crew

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


def local_session(project: ProjectContext, action: str, token: str | None = None) -> dict[str, Any]:
    """Bind the trusted desktop session to the current patron by ID, never by alias."""
    crew = project_crew(project)
    log = ProjectActivity(project.root)
    patron = crew.patron if crew else None
    member_id = patron.reviewer_id if patron else None
    session = log.current(token, member_id=member_id)
    if session and patron and session["actor"] != patron.name:
        log.change(token, None)
        session = None
    if session:
        result = {**session, "token": token}
    elif patron:
        result = log.start(action, actor=patron.name, member_id=member_id)
    else:
        return log.start(action)
    if patron:
        result["member"] = patron.profile(local=True)
    return result


def active_session(request: Request, project: ProjectContext) -> dict[str, str] | None:
    """Reject wrong-project, closed and unknown sessions before a domain mutation."""
    crew = project_crew(project)
    session = ProjectActivity(project.root).current(
        request.headers.get(SESSION_HEADER), member_id=crew.patron.reviewer_id if crew else None,
    )
    if crew:
        if not session:
            raise HTTPException(403, "Obri la campanya des de l’espai local del patró.")
        if session["actor"] != crew.patron.name:
            raise FileExistsError("Ha canviat el patró. Torna a obrir la campanya.")
    return session


def register_sessions(app: Any, load: Callable[[str], ProjectContext]) -> None:
    """Register explicit open/resume, rename, close and history operations."""
    @app.post('/api/control/projects/{slug}/sessions')
    def open_session(slug: str, request: Request) -> dict[str, Any]:
        return local_session(load(slug), "open", request.headers.get(SESSION_HEADER))

    @app.patch('/api/control/projects/{slug}/sessions/current')
    def identify(slug: str, request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, str]:
        if not isinstance(payload.get('actor'), str):
            raise ValueError('Indica un àlies o deixa el nom buit per usar Furtiu.')
        project = load(slug)
        if project_crew(project):
            raise HTTPException(403, "La sessió local correspon al patró de la campanya.")
        return ProjectActivity(project.root).change(request.headers.get(SESSION_HEADER,''),payload['actor'])

    @app.delete('/api/control/projects/{slug}/sessions/current', status_code=204)
    def close_session(slug: str, request: Request) -> None:
        ProjectActivity(load(slug).root).change(request.headers.get(SESSION_HEADER,''),None)

    @app.get('/api/control/projects/{slug}/activity')
    def activity(slug: str, before: int = 0, session_id: str = '', limit: int = 50) -> dict[str, Any]:
        return ProjectActivity(load(slug).root).history(before=before,session_id=session_id,limit=limit)
