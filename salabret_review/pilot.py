"""A small, authenticated review-only pilot behind private Tailscale Serve."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .app import create_app
from .identity import PilotAccounts, PublishedAccounts, read_access
from .review_workflow import ReviewStrategy
from .workspace import EVIDENCE_LAYERS


_EVIDENCE = {*EVIDENCE_LAYERS, "layers", "coverage"}
_COLLECTION_READS = {"review-queue", "geometry-proposals", "original-geometries"}
_COLLECTION_WRITES = {
    ("POST", "review-queue/claim"),
    ("POST", "reviews/batch"),
    ("POST", "items/manual"),
    ("POST", "items/duplicate"),
    ("POST", "geometry-preview"),
    ("POST", "geometry-preview/batch"),
    ("PUT", "items/batch/geometry"),
}


def _approved_wms(entry: object) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise ValueError("Cada WMS publicat ha de ser un mapa YAML.")
    url = entry.get("url")
    layer = entry.get("layer") or entry.get("layers")
    address = urlsplit(url if isinstance(url, str) else "")
    if (address.scheme != "https" or not address.hostname or address.username is not None
            or address.query or address.fragment or not isinstance(layer, str) or not layer.strip()):
        raise ValueError("El WMS publicat necessita una capa i una URL HTTPS sense credencials ni paràmetres.")
    return {
        "url": url, "layer": layer, "label": str(entry.get("label") or layer),
        **{field: entry[field] for field in ("provider", "product", "year", "attribution", "version", "license")
           if isinstance(entry.get(field), (str, int))},
    }


def create_pilot_app(workspace: Path, access: Path) -> Any:
    """Expose one managed round; trust identity only from the private proxy."""
    from fastapi.responses import JSONResponse
    from starlette.concurrency import run_in_threadpool
    from starlette.requests import Request

    config = read_access(access)
    origin = str(config.get("origin", ""))
    url = urlsplit(origin)
    if url.scheme != "https" or not url.hostname or url.username or url.path or url.query or url.fragment:
        raise ValueError("Indica l’origen HTTPS complet de Tailscale Serve, sense camí.")
    collection_id = config.get("collection")
    if not isinstance(collection_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", collection_id):
        raise ValueError("Indica quina col·lecció es comparteix.")
    directory = PublishedAccounts.parse(config)
    references = config.get("reference_maps", [])
    if not isinstance(references, list):
        raise ValueError("Els WMS de referència s’han de declarar com una llista.")
    reference_maps = [_approved_wms(entry) for entry in references]
    primary = config.get("wms")
    wms = _approved_wms(primary) if primary else next(iter(reference_maps), {})

    app = create_app(workspace)
    repo = app.state.repository
    collection = repo.get_collection(collection_id)
    strategy = ReviewStrategy(collection.review_policy)
    if not strategy.managed or collection.purpose != "mask_output":
        raise ValueError("Configura una ronda de revisió abans de publicar el pilot.")
    if not directory.crew and any(
        repo.active_participant_name(collection_id, reviewer) is None for reviewer in directory.logins.values()
    ):
        raise ValueError("Els perfils publicats han de ser participants actius de la ronda.")
    accounts = PilotAccounts(access, repo, config)
    label = str(config.get("label") or collection.name)
    workspace_id = app.state.catalog.list_workspaces()[0].workspace_id
    prefix = f"/api/workspaces/{workspace_id}"
    collection_prefix = f"/collections/{collection_id}/"

    def private_json(content: Any, status_code: int = 200) -> JSONResponse:
        return JSONResponse(content, status_code=status_code, headers={"Cache-Control": "no-store"})

    @app.middleware("http")
    async def review_access(request: Request, call_next: Any) -> Any:
        logins = request.headers.getlist("Tailscale-User-Login")
        identity = await run_in_threadpool(accounts.authenticate, logins[0]) if len(logins) == 1 else None
        if identity is None:
            return private_json({"detail": "Cal un compte Tailscale autoritzat."}, status_code=401)
        request.state.authenticated_member = identity
        reviewer = identity.reviewer_id
        if request.headers.get("X-Salabret-Member", reviewer) != reviewer:
            return private_json({"detail": "Ha canviat el perfil. Torna a obrir la revisió."}, status_code=409)
        path = request.scope["path"]
        method = request.method
        read = method in {"GET", "HEAD"}
        if not read and request.headers.getlist("Origin") != [origin]:
            return private_json({"detail": "Origen de la petició no autoritzat."}, status_code=403)
        if read and (path == "/" or path.startswith("/static/")):
            return await call_next(request)
        if read and path == "/api/workspaces":
            return private_json([{
                "workspace_id": workspace_id,
                "label": label,
                "pilot_reviewer_id": reviewer,
                "member": identity.profile(local=False),
            }])
        endpoint = path.removeprefix(prefix) if path.startswith(prefix + "/") else ""
        if read and endpoint == "/reviewers":
            return private_json([{"reviewer_id": reviewer, "display_name": identity.name}])
        if read and endpoint == "/collections":
            return private_json([{
                "collection_id": collection_id, "name": collection.name, "purpose": "mask_output",
                "review_policy": strategy.policy,
                "wms": wms, "reference_maps": reference_maps,
            }])
        if read and endpoint == collection_prefix + "workflow":
            summary = await run_in_threadpool(repo.workflow_summary, collection_id)
            summary["reviewers"] = [p for p in summary["reviewers"] if p["reviewer_id"] == reviewer]
            return private_json(summary)
        within_collection = endpoint.startswith(collection_prefix)
        action = endpoint.removeprefix(collection_prefix) if within_collection else ""
        evidence = endpoint.startswith("/evidence/") and endpoint.removeprefix("/evidence/") in _EVIDENCE
        permitted = (
            read and (endpoint in {"/save-status", "/geometry-shapes"} or evidence)
            or method == "POST" and endpoint == "/save-status"
            or within_collection and (read and action in _COLLECTION_READS or (method, action) in _COLLECTION_WRITES)
        )
        if not strategy.shared_pool and action == "review-queue/claim":
            permitted = False
        if not permitted or (action == "geometry-proposals" and request.query_params.getlist("mine") not in ([], ["true"])):
            return private_json({"detail": "Aquesta ruta no forma part del pilot de Revisió."}, status_code=404)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    return app
