"""A small, authenticated review-only pilot behind private Tailscale Serve."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from .app import create_app
from .review_workflow import GENEROUS_REVIEW_POLICY
from .service import ReviewService
from .workspace import evidence_coverage, workspace_pixel_size


_EVIDENCE = {"origins", "roi_bounds", "cadastral_parcels"}
_COLLECTION_READS = {"review-queue", "geometry-proposals"}
_COLLECTION_WRITES = {
    ("POST", "review-queue/claim"),
    ("POST", "reviews/batch"),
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
    """Expose one shared pool; trust identity only from the private proxy."""
    from fastapi.responses import JSONResponse
    from starlette.concurrency import run_in_threadpool
    from starlette.requests import Request

    config = yaml.safe_load(access.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise ValueError("El fitxer d’accés ha de ser un mapa YAML.")
    origin = str(config.get("origin", ""))
    url = urlsplit(origin)
    if url.scheme != "https" or not url.hostname or url.username or url.path or url.query or url.fragment:
        raise ValueError("Indica l’origen HTTPS complet de Tailscale Serve, sense camí.")
    collection_id = config.get("collection")
    reviewers = config.get("reviewers")
    if not isinstance(collection_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", collection_id):
        raise ValueError("Indica quina col·lecció es comparteix.")
    if not isinstance(reviewers, dict) or not reviewers or any(
        not isinstance(login, str) or not login.strip()
        or not isinstance(reviewer, str) or not reviewer.strip()
        for login, reviewer in reviewers.items()
    ):
        raise ValueError("Vincula almenys un compte Tailscale a un identificador de revisor.")
    accounts = {login.casefold(): reviewer for login, reviewer in reviewers.items()}
    if len(set(accounts.values())) != len(reviewers):
        raise ValueError("Cada compte necessita un perfil de revisor diferent.")
    references = config.get("reference_maps", [])
    if not isinstance(references, list):
        raise ValueError("Els WMS de referència s’han de declarar com una llista.")
    reference_maps = [_approved_wms(entry) for entry in references]
    primary = config.get("wms")
    wms = _approved_wms(primary) if primary else next(iter(reference_maps), {})

    app = create_app(workspace)
    repo = app.state.repository
    service = ReviewService(repo)
    collection = repo.get_collection(collection_id)
    if collection.review_policy != GENEROUS_REVIEW_POLICY:
        raise ValueError("Configura la revisió Motivada abans de publicar el pilot.")
    _, members, _ = repo.review_pool(collection_id)
    active = {person.reviewer_id: person.display_name for person in repo.list_reviewers()}
    if set(accounts.values()) - (members & active.keys()):
        raise ValueError("Els perfils publicats han de ser participants actius de la revisió Motivada.")
    label = str(config.get("label") or collection.name)
    workspace_id = app.state.catalog.list_workspaces()[0].workspace_id
    prefix = f"/api/workspaces/{workspace_id}"
    collection_prefix = f"/collections/{collection_id}/"

    def private_json(content: Any, status_code: int = 200) -> JSONResponse:
        return JSONResponse(content, status_code=status_code, headers={"Cache-Control": "no-store"})

    @app.middleware("http")
    async def review_access(request: Request, call_next: Any) -> Any:
        login = request.headers.get("Tailscale-User-Login", "").strip().casefold()
        reviewer = accounts.get(login)
        if reviewer is None:
            return private_json({"detail": "Cal un compte Tailscale autoritzat."}, status_code=401)
        path = request.scope["path"]
        method = request.method
        read = method in {"GET", "HEAD"}
        if not read and request.headers.get("Origin") != origin:
            return private_json({"detail": "Origen de la petició no autoritzat."}, status_code=403)
        if read and (path == "/" or path.startswith("/static/")):
            return await call_next(request)
        if read and path == "/api/workspaces":
            return private_json([{
                "workspace_id": workspace_id,
                "label": label,
                "pilot_reviewer_id": reviewer,
            }])
        endpoint = path.removeprefix(prefix) if path.startswith(prefix + "/") else ""
        if read and endpoint == "/reviewers":
            return private_json([{"reviewer_id": reviewer, "display_name": active[reviewer]}])
        if read and endpoint == "/collections":
            return private_json([{
                "collection_id": collection_id, "name": collection.name, "purpose": "mask_output",
                "review_policy": GENEROUS_REVIEW_POLICY,
                "wms": wms, "reference_maps": reference_maps,
            }])
        if read and endpoint == collection_prefix + "workflow":
            summary = await run_in_threadpool(repo.workflow_summary, collection_id)
            summary["reviewers"] = [p for p in summary["reviewers"] if p["reviewer_id"] == reviewer]
            return private_json(summary)
        if read and endpoint == collection_prefix + "original-geometries":
            def assigned_originals() -> dict[str, Any]:
                ids = {item.item_id for item, _ in repo.reviewer_queue(collection_id, reviewer)}
                return service.original_feature_collection(collection_id, assigned_ids=ids)

            return private_json(await run_in_threadpool(assigned_originals))
        if read and endpoint == "/evidence/coverage":
            def public_coverage() -> dict[str, Any]:
                with repo.read_gis_layers():
                    return {**evidence_coverage(repo.path, allowed_layers=_EVIDENCE),
                            "pixel_size_m": workspace_pixel_size(repo.path)}

            return private_json(await run_in_threadpool(public_coverage))
        within_collection = endpoint.startswith(collection_prefix)
        action = endpoint.removeprefix(collection_prefix) if within_collection else ""
        evidence = endpoint.startswith("/evidence/") and endpoint.removeprefix("/evidence/") in _EVIDENCE
        permitted = (
            read and (endpoint in {"/save-status", "/geometry-shapes"} or evidence)
            or method == "POST" and endpoint == "/save-status"
            or within_collection and (read and action in _COLLECTION_READS or (method, action) in _COLLECTION_WRITES)
        )
        if not permitted or (action == "geometry-proposals" and request.query_params.getlist("mine") not in ([], ["true"])):
            return private_json({"detail": "Aquesta ruta no forma part del pilot de Revisió."}, status_code=404)
        request.scope["headers"] = [
            (key, value) for key, value in request.scope["headers"] if key.lower() != b"x-reviewer-id"
        ] + [(b"x-reviewer-id", reviewer.encode("ascii"))]
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    return app
