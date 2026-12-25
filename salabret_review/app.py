"""Optional FastAPI application for the browser review interface."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, AsyncIterator, Iterable

from shapely.geometry import shape
from shapely.geometry.base import BaseGeometry

from .catalog import WorkspaceCatalog
from .export import ExportTopologyError
from .geometry_audit import geometry_usage, parse_geometry_tools
from .geometry_tools import GeometryCut, geometry_preview
from .models import ImportItem
from .repository import (
    GeoPackageReviewRepository,
    ItemNotFoundError,
    ReviewRepositoryError,
    VersionConflictError,
)
from .review_workflow import MANAGED_REVIEW_POLICY
from .service import ReviewService
from .shape_catalog import load_shape_catalog
from .workspace import (
    evidence_coverage, evidence_feature_collection, list_evidence_layers, workspace_pixel_size,
)

try:
    from fastapi import Body, FastAPI, Query, Request
    from fastapi.responses import FileResponse, JSONResponse
    from fastapi.staticfiles import StaticFiles
    from starlette.concurrency import run_in_threadpool
    from starlette.middleware.gzip import GZipMiddleware
except ImportError:  # pragma: no cover - exercised in dependency-light installs
    FastAPI = None  # type: ignore[assignment,misc]

_AUTOSAVE_INTERVAL_SECONDS = 4


def _collection_json(collection) -> dict[str, Any]:
    return {
        "collection_id": collection.collection_id,
        "name": collection.name,
        "working_crs": collection.working_crs,
        "wms": collection.wms,
        "purpose": collection.purpose,
        "created_at": collection.created_at,
        "review_policy": collection.review_policy,
    }


def _event_json(event) -> dict[str, Any]:
    return {
        "event_id": event.event_id,
        "collection_id": event.collection_id,
        "item_id": event.item_id,
        "action": event.action,
        "version": event.version,
        "payload": event.payload,
        "created_at": event.created_at,
        "actor_reviewer_id": event.actor_reviewer_id,
        "assignment_id": event.assignment_id,
    }


def _reviewer_json(reviewer) -> dict[str, Any]:
    return {
        "reviewer_id": reviewer.reviewer_id,
        "display_name": reviewer.display_name,
        "active": reviewer.active,
        "created_at": reviewer.created_at,
    }


def _version(payload: dict[str, Any], key: str = "version") -> int:
    if key not in payload:
        raise ValueError(f"{key} is required")
    try:
        version = int(payload[key])
    except (TypeError, ValueError) as error:
        raise ValueError(f"{key} must be an integer") from error
    if version < 1:
        raise ValueError(f"{key} must be at least 1")
    return version


def _edit_decision(payload: dict[str, Any], accept: bool) -> dict[str, str | None]:
    action = payload.get("review_action")
    if action is not None and (not isinstance(action, str) or not action or accept and action != "accept"):
        raise ValueError("Invalid review decision for the geometry edit")
    return {
        "review_action": action,
        **{key: str(payload[key]) if payload.get(key) is not None else None
           for key in ("reason", "category", "note")},
    }


def _item_versions(payload: dict[str, Any]) -> list[tuple[str, int]]:
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        raise ValueError("items must be a non-empty list")
    selected = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Every selected item must be an object")
        item_id = str(item.get("item_id", "")).strip()
        if not item_id:
            raise ValueError("Every selected item requires item_id")
        selected.append((item_id, _version(item)))
    return selected


def _geometry(payload: dict[str, Any], key: str = "geometry") -> BaseGeometry:
    if not isinstance(payload.get(key), dict):
        raise ValueError(f"{key} is required")
    return shape(payload[key])


def _geometry_cuts(payload: dict[str, Any]) -> list[GeometryCut]:
    if "cuts" not in payload:
        return [(0, _geometry(payload, "line"))]
    cuts = payload["cuts"]
    if not isinstance(cuts, list) or not cuts:
        raise ValueError("Indica almenys una línia de tall.")
    result = []
    for cut in cuts:
        if not isinstance(cut, dict) or type(cut.get("part")) is not int:
            raise ValueError("Cada línia de tall ha d’indicar la peça seleccionada.")
        result.append((cut["part"], _geometry(cut, "line")))
    return result


def _create_application(
    catalog: WorkspaceCatalog,
    *,
    static_dir: Path | None = None,
    direct_repository: GeoPackageReviewRepository | None = None,
    index_path: str = "/",
) -> Any:
    """Create a FastAPI app backed by a portable workspace catalog."""
    if FastAPI is None:
        raise RuntimeError(
            "FastAPI is optional; install fastapi and uvicorn to run review UI"
        )
    active_workspace_id: ContextVar[str | None] = ContextVar(
        "active_review_workspace",
        default=None,
    )

    def current_handle():
        workspace_id = active_workspace_id.get()
        return (
            catalog.open(workspace_id)
            if workspace_id is not None
            else catalog.open_unscoped()
        )

    def request_reviewer_id(request: Request) -> str:
        member = getattr(request.state, "authenticated_member", None)
        reviewer_id = member.reviewer_id if member else request.headers.get("X-Reviewer-ID", "").strip()
        if not reviewer_id:
            raise ValueError("Selecciona un revisor per carregar les tasques assignades.")
        if request.method != 'GET' and hasattr(request.state, 'session_actor'):
            request.state.activity_actor = member.name if member else current_handle().repository.get_reviewer(reviewer_id).display_name
        return reviewer_id

    class RepositoryProxy:
        def __getattr__(self, name: str) -> Any:
            return getattr(current_handle().repository, name)

    class ServiceProxy:
        def __getattr__(self, name: str) -> Any:
            return getattr(current_handle().service, name)

    repository = RepositoryProxy()
    service = ServiceProxy()
    assets = static_dir or Path(__file__).with_name("static")

    async def synchronize_review_periodically(stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=_AUTOSAVE_INTERVAL_SECONDS)
            except TimeoutError:
                await run_in_threadpool(catalog.flush_open_repositories, only_pending=True)

    @asynccontextmanager
    async def lifespan(_application: Any) -> AsyncIterator[None]:
        stop = asyncio.Event()
        autosave = asyncio.create_task(synchronize_review_periodically(stop))
        try:
            yield
        finally:
            stop.set()
            await autosave
            await run_in_threadpool(catalog.flush_open_repositories)

    app = FastAPI(title="salabret review", version="1", lifespan=lifespan)
    app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=5)
    app.state.catalog = catalog
    if direct_repository is not None:
        app.state.repository = direct_repository
        app.state.service = ReviewService(direct_repository)
    @app.get('/static/salabret.svg', include_in_schema=False)
    def salabret_icon() -> FileResponse:
        """Use the same scalable mark as the native launcher."""
        return FileResponse(Path(__file__).resolve().parents[1] / 'res/brand/salabret-dock.svg')

    app.mount("/static", StaticFiles(directory=assets), name="static")

    @app.middleware("http")
    async def prevent_ui_asset_cache(request: Request, call_next: Any) -> Any:
        """Scope API requests and prevent stale browser application assets."""
        original_path = str(request.scope["path"])
        token = None
        parts = original_path.split("/")
        if len(parts) >= 5 and parts[1:3] == ["api", "workspaces"]:
            token = active_workspace_id.set(parts[3])
            request.scope["path"] = f"/api/{'/'.join(parts[4:])}"
        try:
            response = await call_next(request)
        finally:
            if token is not None:
                active_workspace_id.reset(token)
            request.scope["path"] = original_path
        if original_path == index_path or original_path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(ItemNotFoundError)
    async def not_found_handler(
        request: Request,
        error: ItemNotFoundError,
    ) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(error)})

    @app.exception_handler(VersionConflictError)
    async def conflict_handler(
        request: Request,
        error: VersionConflictError,
    ) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={
                "detail": str(error),
                "expected_version": error.expected,
                "current_version": error.actual,
            },
        )

    @app.exception_handler(ValueError)
    async def value_error_handler(
        request: Request,
        error: ValueError,
    ) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(error)})

    @app.exception_handler(ExportTopologyError)
    async def topology_error_handler(
        request: Request,
        error: ExportTopologyError,
    ) -> JSONResponse:
        pairs = ", ".join(
            f"{overlap.first_item_id}/{overlap.second_item_id} ({overlap.intersection_area:.9g})"
            for overlap in error.report.overlaps[:5]
        )
        return JSONResponse(status_code=422, content={
            "detail": f"Hi ha màscares solapades a l’exportació. Corregeix-les en Revisió: {pairs}.",
        })

    @app.exception_handler(ReviewRepositoryError)
    async def repository_error_handler(
        request: Request,
        error: ReviewRepositoryError,
    ) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(error)})

    @app.get(index_path, include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(assets / "index.html")

    @app.get("/api/workspaces")
    def list_workspaces() -> list[dict[str, Any]]:
        return [item.as_dict() for item in catalog.list_workspaces()]

    @app.get("/api/workspaces/{workspace_id}")
    def get_workspace(workspace_id: str) -> dict[str, Any]:
        return catalog.get_descriptor(workspace_id).as_dict()

    @app.get("/api/collections")
    def list_collections() -> list[dict[str, Any]]:
        return [_collection_json(item) for item in repository.list_collections()]

    @app.get("/api/save-status")
    def save_status() -> dict[str, bool]:
        """Report whether committed review state still needs synchronization."""
        return repository.save_status()

    @app.post("/api/save-status")
    def synchronize_review() -> dict[str, bool]:
        """Synchronize the workspace and report any work still pending."""
        return repository.synchronize_review()

    @app.get("/api/reviewers")
    def list_reviewers() -> list[dict[str, Any]]:
        return [_reviewer_json(item) for item in repository.list_reviewers()]

    @app.post("/api/reviewers", status_code=201)
    def create_reviewer(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        enroll = payload.get("enroll", True)
        if type(enroll) is not bool:
            raise ValueError("enroll must be a boolean")
        collection_id = payload.get("collection_id")
        if collection_id is not None and (not isinstance(collection_id, str) or not collection_id):
            raise ValueError("collection_id must be a non-empty string")
        reviewer = service.create_reviewer(
            str(payload.get("display_name", "")), enroll=enroll, collection_id=collection_id,
        )
        return _reviewer_json(reviewer)

    @app.delete("/api/reviewers/{reviewer_id}")
    def delete_reviewer(reviewer_id: str) -> dict[str, str]:
        service.delete_reviewer(reviewer_id)
        return {"reviewer_id": reviewer_id, "status": "deleted"}

    @app.get("/api/evidence/layers")
    def evidence_layers() -> list[str]:
        with repository.read_gis_layers():
            return list_evidence_layers(repository.path)

    @app.get("/api/evidence/coverage")
    def coverage() -> dict[str, object]:
        with repository.read_gis_layers():
            return {**evidence_coverage(repository.path), "pixel_size_m": workspace_pixel_size(repository.path)}

    @app.get("/api/evidence/{layer}")
    def evidence_layer(
        layer: str,
        minx: float | None = Query(default=None),
        miny: float | None = Query(default=None),
        maxx: float | None = Query(default=None),
        maxy: float | None = Query(default=None),
        sample_id: list[str] = Query(default=[]),
        limit: int | None = Query(default=None, ge=1, le=25_000),
    ) -> dict[str, object]:
        values = (minx, miny, maxx, maxy)
        if any(value is None for value in values) and any(
            value is not None for value in values
        ):
            raise ValueError("Evidence bbox requires minx, miny, maxx, and maxy")
        bbox = (
            None
            if all(value is None for value in values)
            else tuple(float(value) for value in values if value is not None)
        )
        with repository.read_gis_layers():
            return evidence_feature_collection(
                repository.path,
                layer,
                bbox_wgs84=bbox,  # type: ignore[arg-type]
                sample_ids=set(sample_id) or None,
                limit=limit,
            )

    @app.post("/api/collections", status_code=201)
    def create_collection(
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        collection = service.create_collection(
            str(payload.get("name", "")),
            working_crs=str(payload.get("working_crs", "")),
            wms=payload.get("wms") or {},
            collection_id=payload.get("collection_id"),
            purpose=str(payload.get("purpose", "mask_output")),
        )
        return _collection_json(collection)

    @app.get("/api/collections/{collection_id}")
    def get_collection(collection_id: str) -> dict[str, Any]:
        return _collection_json(repository.get_collection(collection_id))

    @app.get("/api/collections/{collection_id}/workflow")
    def workflow_summary(collection_id: str, request: Request) -> dict[str, Any]:
        summary = repository.workflow_summary(collection_id)
        crew = getattr(request.state, "campaign_crew", None)
        if crew:
            profiles = [
                {"reviewer_id": person.reviewer_id, "display_name": person.name, "role_label": person.role.label}
                for person in crew.members if person.active
            ]
            summary["available_members"] = profiles
            if not summary["configured"]:
                summary["reviewers"] = profiles
        return summary

    @app.post("/api/collections/{collection_id}/workflow")
    def configure_workflow(
        collection_id: str,
        request: Request,
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        reviewer_ids = payload.get("reviewer_ids")
        if not isinstance(reviewer_ids, list):
            raise ValueError("reviewer_ids must be a list")
        crew = getattr(request.state, "campaign_crew", None)
        if crew:
            repository.register_members(crew.participants(reviewer_ids))
        service.configure_review_workflow(
            collection_id,
            [str(value) for value in reviewer_ids],
            policy=str(payload.get("policy", MANAGED_REVIEW_POLICY)),
            batch_size=payload.get("batch_size"),
        )
        return workflow_summary(collection_id, request)

    @app.post("/api/collections/{collection_id}/review-queue/claim")
    def claim_batch(collection_id: str, request: Request, include_context: bool = False) -> dict[str, Any]:
        return service.claim_review_batch(
            collection_id, request_reviewer_id(request), include_context=include_context,
        )

    @app.post("/api/collections/{collection_id}/workflow/participants")
    def add_workflow_participant(
        collection_id: str, request: Request, payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        reviewer_id = str(payload.get("reviewer_id", ""))
        crew = getattr(request.state, "campaign_crew", None)
        if crew:
            repository.register_members(crew.participants([reviewer_id]))
        return service.add_review_pool_member(collection_id, reviewer_id)

    @app.get("/api/collections/{collection_id}/review-queue")
    def reviewer_queue(collection_id: str, request: Request, include_context: bool = False) -> JSONResponse:
        reviewer_id = request_reviewer_id(request)
        return JSONResponse(
            content=service.reviewer_feature_collection(
                collection_id,
                reviewer_id,
                include_context=include_context,
            )
        )

    @app.post("/api/collections/{collection_id}/reviews/batch")
    def submit_reviews(
        collection_id: str,
        request: Request,
        payload: dict[str, Any] = Body(...),
    ) -> JSONResponse:
        reviewer_id = request_reviewer_id(request)
        items = payload.get("items")
        if not isinstance(items, list):
            raise ValueError("items must be a list")
        return JSONResponse(
            content=service.submit_reviews(
                collection_id,
                reviewer_id,
                [dict(value) for value in items],
                decision=str(payload.get("decision", "")),
                reason=(
                    str(payload["reason"])
                    if payload.get("reason") is not None
                    else None
                ),
                category=(
                    str(payload["category"])
                    if payload.get("category") is not None
                    else None
                ),
                note=(
                    str(payload["note"])
                    if payload.get("note") is not None
                    else None
                ),
            )
        )

    @app.post("/api/collections/{collection_id}/items/import", status_code=201)
    def import_items(
        collection_id: str,
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        document = payload.get("geojson", payload)
        source_crs = payload.get("source_crs")
        if not source_crs:
            raise ValueError("source_crs is required for import")
        if document.get("type") != "FeatureCollection":
            raise ValueError("Expected a GeoJSON FeatureCollection")
        items = []
        for index, feature in enumerate(document.get("features", [])):
            properties = dict(feature.get("properties") or {})
            item_id = feature.get("id") or properties.get("id") or str(index)
            items.append(
                ImportItem(
                    item_id=str(item_id),
                    geometry=_geometry(feature),
                    properties=properties,
                    source_id=str(item_id),
                )
            )
        imported = service.import_items(
            collection_id,
            items,
            source_crs=str(source_crs),
        )
        return service.feature_collection(collection_id, imported)

    @app.post("/api/collections/{collection_id}/items/duplicate", status_code=201)
    def duplicate_capture(
        collection_id: str, request: Request, payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        """Append a positioned copy to its creator's pending queue."""
        managed = repository.get_collection(collection_id).review_policy != "single"
        return service.duplicate_capture(
            collection_id, str(payload.get("item_id", "")), _version(payload), _geometry(payload),
            geometry_crs=str(payload.get("crs", "EPSG:4326")),
            reviewer_id=request_reviewer_id(request) if managed else None,
            operator=getattr(request.state, "session_actor", None),
        )

    @app.post("/api/collections/{collection_id}/items/manual", status_code=201)
    def create_manual(
        collection_id: str,
        request: Request,
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        if not payload.get("crs"):
            raise ValueError("crs is required for manual geometry")
        accept = payload.get("accept", False)
        if type(accept) is not bool:
            raise ValueError("accept must be a boolean")
        audit = {
            "tools": parse_geometry_tools(payload.get("geometry_tools")),
            "operator": getattr(request.state, "session_actor", None),
        }
        if repository.get_collection(collection_id).review_policy != "single":
            proposal = service.propose_new_geometry(
                collection_id,
                request_reviewer_id(request),
                _geometry(payload),
                geometry_crs=str(payload["crs"]),
                properties=dict(payload.get("properties") or {}),
                accept=accept,
                **audit,
            )
            return service.geometry_proposal_feature_collection(
                collection_id,
                [proposal],
            )["features"][0]
        item = service.create_manual(
            collection_id,
            _geometry(payload),
            geometry_crs=str(payload["crs"]),
            properties=dict(payload.get("properties") or {}),
            accept=accept,
            **audit,
        )
        return service.feature_collection(collection_id, [item])["features"][0]

    @app.get("/api/collections/{collection_id}/items")
    def list_items(
        collection_id: str,
        decision: str | None = Query(default=None),
        review_state: str | None = Query(default=None),
    ) -> Any:
        items = repository.list_items(
            collection_id,
            decision=decision,
            review_state=review_state,
        )
        return JSONResponse(
            content=service.feature_collection(collection_id, items)
        )

    @app.get("/api/collections/{collection_id}/original-geometries")
    def original_geometries(collection_id: str, request: Request) -> dict[str, Any]:
        """Return read-only comparison contours without review decisions."""
        member = getattr(request.state, "authenticated_member", None)
        remote = member and not getattr(request.state, "campaign_crew", None)
        return service.original_feature_collection(collection_id, reviewer_id=member.reviewer_id if remote else None)

    @app.get("/api/collections/{collection_id}/items/{item_id}")
    def get_item(collection_id: str, item_id: str) -> dict[str, Any]:
        item = repository.get_item(collection_id, item_id)
        return service.feature_collection(collection_id, [item])["features"][0]

    @app.get("/api/geometry-shapes")
    def geometry_shapes(automatic_only: bool = False) -> list[dict[str, Any]]:
        """List template icons, optionally omitting shapes retained only for explicit API calls."""
        return [
            {"id": template.shape_id, "label": template.label,
             "vertices": list(template.polygon.exterior.coords)[:-1]}
            for template in load_shape_catalog().values() if not automatic_only or template.automatic
        ]

    def preview_margin(operation: str, payload: dict[str, Any]) -> float | None:
        if operation not in {"buffer", "auto_edit"}:
            return None
        pixels = payload.get("pixels", 1) if operation == "auto_edit" else payload.get("pixels")
        if operation == "auto_edit" and (type(pixels) is not int or not -1000 <= pixels <= 1000):
            raise ValueError("Indica un marge entre −1.000 i 1.000 píxels per a l’autoforma.")
        if operation == "buffer" and (type(pixels) is not int or not 1 <= abs(pixels) <= 1000):
            raise ValueError("Indica entre 1 i 1.000 píxels per ampliar o reduir el contorn.")
        if not pixels:
            return None
        size = workspace_pixel_size(repository.path)
        if size is None:
            raise ValueError("La calada no té una mida de píxel registrada.")
        return size * pixels

    @app.post("/api/collections/{collection_id}/geometry-preview")
    def preview_geometry(
        collection_id: str, payload: dict[str, Any] = Body(...)
    ) -> dict[str, Any]:
        """Preview a simpler contour without editing the collection."""
        operation = str(payload.get("operation", ""))
        return service.preview_geometry(
            collection_id, _geometry(payload), operation=operation,
            maximum_vertices=payload.get("maximum_vertices"),
            angle=payload.get("angle"), buffer_distance_m=preview_margin(operation, payload),
            shape_operation=str(payload.get("shape_operation", "auto_shape")),
            cuts=_geometry_cuts(payload) if operation == "split" else (),
        )

    @app.post("/api/collections/{collection_id}/geometry-preview/batch")
    def preview_autoforms(
        collection_id: str, payload: dict[str, Any] = Body(...)
    ) -> list[dict[str, Any]]:
        """Preview an autoform independently for every contour in the selection."""
        items = payload.get("items")
        if not isinstance(items, list) or not items or any(
            not isinstance(item, dict) for item in items
        ):
            raise ValueError("Cal seleccionar les captures que s’han d’editar.")
        margin = preview_margin("auto_edit", payload)
        shape_operation = str(payload.get("shape_operation", "auto_shape"))
        crs = repository.get_collection(collection_id).working_crs
        results = []
        for item in items:
            try:
                results.append(geometry_preview(
                    _geometry(item), crs, operation="auto_edit",
                    shape_operation=shape_operation, buffer_distance_m=margin,
                ))
            except ValueError as error:
                raise ValueError(f"{item.get('item_id', '')}: {error}") from error
        return results

    @app.put("/api/collections/{collection_id}/items/{item_id}/split")
    def split_geometry(
        collection_id: str, item_id: str, request: Request,
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        if not payload.get("crs"):
            raise ValueError("crs is required for split geometries")
        accept = payload.get("accept", False)
        if type(accept) is not bool:
            raise ValueError("accept must be a boolean")
        items = service.split_geometry(
            collection_id, item_id, _version(payload), _geometry(payload),
            _geometry_cuts(payload), geometry_crs=str(payload["crs"]),
            tools=parse_geometry_tools(payload.get("geometry_tools")),
            operator=getattr(request.state, "session_actor", None),
            **_edit_decision(payload, accept),
        )
        return service.feature_collection(collection_id, items)

    @app.put("/api/collections/{collection_id}/items/batch/geometry")
    def edit_geometries(
        collection_id: str,
        request: Request,
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        if not payload.get("crs"):
            raise ValueError("crs is required for edited geometries")
        accept = payload.get("accept", False)
        if type(accept) is not bool:
            raise ValueError("accept must be a boolean")
        decision = _edit_decision(payload, accept)
        if payload.get("preserve_review", False) is not False:
            raise ValueError("Cal acceptar les captures per desar-ne els contorns editats.")
        selected = _item_versions(payload)
        raw_items = payload["items"]
        audit = {
            "tools_by_item": {
                item_id: parse_geometry_tools(raw_item.get("geometry_tools"))
                for (item_id, _), raw_item in zip(selected, raw_items, strict=True)
            },
            "operator": getattr(request.state, "session_actor", None),
        }
        policy = repository.get_collection(collection_id).review_policy
        if policy != "single" and accept:
            return service.accept_review_geometries(
                collection_id,
                request_reviewer_id(request),
                [
                    (
                        item_id, version, _version(raw_item, "assignment_version"),
                        _geometry(raw_item) if "geometry" in raw_item else None,
                    )
                    for (item_id, version), raw_item in zip(selected, raw_items, strict=True)
                ],
                geometry_crs=str(payload["crs"]),
                **audit,
            )
        if policy != "single":
            if accept or decision["review_action"]:
                raise ValueError("En una ronda independent, cal presentar la proposta geomètrica i votar per separat.")
            proposals = service.propose_geometry_edits(
                collection_id,
                request_reviewer_id(request),
                [
                    (item_id, version, _geometry(raw_item))
                    for (item_id, version), raw_item in zip(
                        selected,
                        raw_items,
                        strict=True,
                    )
                ],
                geometry_crs=str(payload["crs"]),
                **audit,
            )
            return service.geometry_proposal_feature_collection(
                collection_id,
                proposals,
            )
        edited = service.edit_geometries(
            collection_id,
            [
                (item_id, version, _geometry(raw_item) if "geometry" in raw_item else None)
                for (item_id, version), raw_item in zip(
                    selected,
                    raw_items,
                    strict=True,
                )
            ],
            geometry_crs=str(payload["crs"]),
            accept=accept,
            **decision,
            **audit,
        )
        return service.feature_collection(collection_id, edited)

    @app.get("/api/collections/{collection_id}/geometry-proposals")
    def geometry_proposals(
        collection_id: str,
        request: Request,
        mine: bool = Query(default=True),
        state: str | None = Query(default=None),
    ) -> dict[str, Any]:
        reviewer_id = request_reviewer_id(request) if mine else None
        proposals = repository.list_geometry_proposals(
            collection_id,
            reviewer_id=reviewer_id,
            state=state,
        )
        return service.geometry_proposal_feature_collection(
            collection_id,
            proposals,
        )

    @app.post(
        "/api/collections/{collection_id}/geometry-proposals/{proposal_id}/accept"
    )
    def accept_geometry_proposal(
        collection_id: str,
        proposal_id: str,
        request: Request,
    ) -> dict[str, Any]:
        proposal = service.resolve_geometry_proposal(
            collection_id,
            proposal_id,
            request_reviewer_id(request),
            accept=True,
        )
        return service.geometry_proposal_feature_collection(
            collection_id,
            [proposal],
        )["features"][0]

    @app.post(
        "/api/collections/{collection_id}/geometry-proposals/{proposal_id}/reject"
    )
    def reject_geometry_proposal(
        collection_id: str,
        proposal_id: str,
        request: Request,
    ) -> dict[str, Any]:
        proposal = service.resolve_geometry_proposal(
            collection_id,
            proposal_id,
            request_reviewer_id(request),
            accept=False,
        )
        return service.geometry_proposal_feature_collection(
            collection_id,
            [proposal],
        )["features"][0]

    @app.post("/api/collections/{collection_id}/items/batch/undo")
    def undo_items(
        collection_id: str,
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        latest_only = payload.get("latest_only", False)
        if type(latest_only) is not bool:
            raise ValueError("latest_only must be a boolean")
        items = service.undo_many(collection_id, _item_versions(payload), latest_only=latest_only)
        return service.feature_collection(collection_id, items)

    @app.get("/api/collections/{collection_id}/undo-target")
    def undo_target(collection_id: str) -> dict[str, Any]:
        """Return the versioned items affected by the latest undoable review change."""
        collection = repository.get_collection(collection_id)
        targets = repository.latest_undo_target(collection_id) if collection.review_policy == "single" else []
        return {"items": [{"item_id": item_id, "version": version} for item_id, version in targets]}

    @app.post("/api/collections/{collection_id}/items/batch/{action}")
    def review_items(
        collection_id: str,
        action: str,
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        items = service.review_many(
            collection_id,
            _item_versions(payload),
            action=action,
            reason=(
                str(payload["reason"])
                if payload.get("reason") is not None
                else None
            ),
            category=(
                str(payload["category"])
                if payload.get("category") is not None
                else None
            ),
            note=(
                str(payload["note"])
                if payload.get("note") is not None
                else None
            ),
        )
        return service.feature_collection(collection_id, items)

    @app.post("/api/collections/{collection_id}/items/{item_id}/accept")
    def accept_item(
        collection_id: str,
        item_id: str,
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        item = service.accept(
            collection_id,
            item_id,
            expected_version=_version(payload),
        )
        return service.feature_collection(collection_id, [item])["features"][0]

    @app.post("/api/collections/{collection_id}/items/{item_id}/remove")
    def remove_item(
        collection_id: str,
        item_id: str,
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        item = service.remove(
            collection_id,
            item_id,
            reason=str(payload.get("reason", "")),
            expected_version=_version(payload),
        )
        return service.feature_collection(collection_id, [item])["features"][0]

    @app.post("/api/collections/{collection_id}/items/{item_id}/restore")
    def restore_item(
        collection_id: str,
        item_id: str,
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        item = service.restore(
            collection_id,
            item_id,
            expected_version=_version(payload),
        )
        return service.feature_collection(collection_id, [item])["features"][0]

    @app.post("/api/collections/{collection_id}/items/{item_id}/follow-up")
    def flag_item_for_follow_up(
        collection_id: str,
        item_id: str,
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        item = service.flag_for_follow_up(
            collection_id,
            item_id,
            category=str(payload.get("category", "")),
            note=(
                str(payload["note"])
                if payload.get("note") is not None
                else None
            ),
            expected_version=_version(payload),
        )
        return service.feature_collection(collection_id, [item])["features"][0]

    @app.put("/api/collections/{collection_id}/items/{item_id}/geometry")
    def edit_geometry(
        collection_id: str,
        item_id: str,
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        if not payload.get("crs"):
            raise ValueError("crs is required for edited geometry")
        item = service.edit_geometry(
            collection_id,
            item_id,
            _geometry(payload),
            geometry_crs=str(payload["crs"]),
            expected_version=_version(payload),
        )
        return service.feature_collection(collection_id, [item])["features"][0]

    @app.get("/api/collections/{collection_id}/events")
    def list_events(
        collection_id: str,
        item_id: str | None = Query(default=None),
    ) -> list[dict[str, Any]]:
        return [
            _event_json(event)
            for event in repository.list_audit_events(
                collection_id,
                item_id=item_id,
            )
        ]

    @app.get("/api/collections/{collection_id}/geometry-usage")
    def editing_usage(collection_id: str) -> dict[str, Any]:
        """Summarize saved edit tools and their sequences for this collection."""
        return geometry_usage(repository.list_audit_events(collection_id))

    @app.get("/api/collections/{collection_id}/export.geojson")
    def export_geojson(
        collection_id: str,
        request: Request,
        reviewed_only: bool = Query(default=False),
        overlap_area_tolerance: float = Query(default=0.0, ge=0.0),
    ) -> dict[str, Any]:
        return service.export_feature_collection(
            collection_id,
            reviewed_only=reviewed_only or getattr(request.state, "reviewed_exports_only", False),
            overlap_area_tolerance=overlap_area_tolerance,
        )

    @app.post('/api/collections/{collection_id}/export.geojson')
    def export_reviewed_by(collection_id: str, request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """Export accepted masks with a named receipt after the normal topology checks."""
        actor = payload.get('exported_by', getattr(request.state,'session_actor',None))
        if getattr(request.state, "campaign_crew", None):
            actor = request.state.authenticated_member.name
        if not isinstance(actor, str):
            raise ValueError('Indica qui exporta les màscares.')
        document = service.export_feature_collection(collection_id, reviewed_only=True, exported_by=actor)
        repository.record_geojson_export(collection_id, document['salabret_export'])
        request.state.activity_actor = document['salabret_export']['exported_by']
        return document

    return app


def create_app(
    workspace_path: Path,
    *,
    static_dir: Path | None = None,
    index_path: str = "/",
) -> Any:
    """Create the backward-compatible app for one review GeoPackage."""
    repository = GeoPackageReviewRepository(
        Path(workspace_path),
        defer_layer_sync=True,
    )
    catalog = WorkspaceCatalog.from_repository(repository)
    return _create_application(
        catalog,
        static_dir=static_dir,
        direct_repository=repository,
        index_path=index_path,
    )


def create_catalog_app(
    roots: Iterable[Path],
    *,
    static_dir: Path | None = None,
    index_path: str = "/",
) -> Any:
    """Create an app that discovers portable review packages below roots."""
    return _create_application(
        WorkspaceCatalog(roots),
        static_dir=static_dir,
        index_path=index_path,
    )
