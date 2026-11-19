"""Unified FastAPI shell for segmentation, review, and analysis."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from threading import Lock
from typing import Any, Mapping

from salabret_pipeline.project import ProjectContext, RunSpec, normalize_operators
from salabret_review import create_catalog_app

from .analysis import workspace_statistics
from .config import WebConfig
from .jobs import JobStore
from .projects import (
    clone_project,
    create_project,
    delete_project,
    list_project_descriptors,
    model_catalog_descriptors,
    preflight_new_project_draft,
    preflight_project,
    preview_project,
    project_descriptor,
    project_execution,
    update_project,
)
from .resources import ResourceCatalogStore
from .runner import JobRunner
from .spatial import SpatialBrowser


_READ_ONLY_EXECUTION_STATES = frozenset(
    {"completed", "prepared", "reviewable", "stale"}
)


def _run_spec(context: ProjectContext, payload: Mapping[str, Any]) -> RunSpec:
    """Build an execution spec from the saved project plus launch metadata."""
    operators: tuple[str, ...] | None = None
    if "operators" in payload:
        raw_operators = payload["operators"]
        if not isinstance(raw_operators, (list, tuple)):
            raise ValueError("operators must be a list")
        operators = normalize_operators(raw_operators)
    elif payload.get("operator") not in (None, ""):
        operators = normalize_operators((payload["operator"],))
    return RunSpec.from_config(
        context.config,
        operators=operators,
    )


def create_web_app(config: WebConfig) -> Any:
    """Create the unified application while preserving reviewer independence."""
    try:
        from fastapi import Body
        from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
        from fastapi.staticfiles import StaticFiles
    except ImportError as error:  # pragma: no cover - optional web dependencies
        raise RuntimeError("FastAPI and uvicorn are required for the web UI") from error

    assets = Path(__file__).with_name("static")
    app = create_catalog_app(config.review_roots, index_path="/review")
    app.title = "salabret"
    app.mount("/web-static", StaticFiles(directory=assets), name="web-static")
    store = JobStore(config.jobs_database)
    runner = JobRunner(
        store,
        projects_root=config.projects_root,
        logs_dir=config.logs_dir,
        max_parallel_runs=config.max_parallel_runs,
    )
    spatial_browser = SpatialBrowser(config.input_roots)
    resource_store = ResourceCatalogStore(dict(config.resource_catalogs))
    catalog_cache_lock = Lock()
    catalog_cache: tuple[
        tuple[tuple[str, int, int], ...],
        tuple[tuple[str, str, str | None], ...],
        dict[str, Any],
    ] | None = None

    def project_catalog_revision() -> tuple[tuple[str, int, int], ...]:
        paths = [
            *config.projects_root.glob("*/project.yaml"),
            *config.projects_root.glob("*/dist/run.yaml"),
        ]
        revision = []
        for path in sorted(paths):
            try:
                stat = path.stat()
            except FileNotFoundError:
                continue
            revision.append(
                (
                    path.relative_to(config.projects_root).as_posix(),
                    stat.st_mtime_ns,
                    stat.st_size,
                )
            )
        return tuple(revision)

    def invalidate_catalog_cache() -> None:
        nonlocal catalog_cache
        with catalog_cache_lock:
            catalog_cache = None

    app.state.job_store = store
    app.state.job_runner = runner
    app.state.web_config = config
    app.state.spatial_browser = spatial_browser
    app.state.resource_store = resource_store

    def require_mutable_execution(context: ProjectContext, action: str) -> None:
        execution = project_execution(context)
        if execution and execution["state"] in _READ_ONLY_EXECUTION_STATES:
            raise FileExistsError(
                f"Cannot {action} a project with an immutable "
                f"{execution['state']} execution; duplicate it instead"
            )

    @app.exception_handler(KeyError)
    async def key_error_handler(_request: Any, error: KeyError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(error)})

    @app.exception_handler(FileExistsError)
    async def file_exists_handler(
        _request: Any,
        error: FileExistsError,
    ) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(error)})

    @app.get("/", include_in_schema=False)
    def home() -> RedirectResponse:
        return RedirectResponse("/segment", status_code=307)

    @app.get("/segment", include_in_schema=False)
    def segment_page() -> FileResponse:
        return FileResponse(assets / "segment.html")

    @app.get("/analysis", include_in_schema=False)
    def analysis_page() -> FileResponse:
        return FileResponse(assets / "analysis.html")

    @app.get("/api/control/projects")
    def projects() -> list[dict[str, Any]]:
        return list_project_descriptors(config.projects_root)

    @app.get("/api/control/models")
    def models() -> list[dict[str, object]]:
        return model_catalog_descriptors()

    @app.post("/api/control/resource-catalogs/{kind}", status_code=201)
    def add_resource(
        kind: str,
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, object]:
        result = resource_store.add(kind, payload)
        invalidate_catalog_cache()
        return result

    @app.get("/api/control/spatial/roots")
    def spatial_roots() -> dict[str, object]:
        return {
            "roots": spatial_browser.roots(),
            "formats": spatial_browser.formats(),
        }

    @app.get("/api/control/spatial/entries")
    def spatial_entries(root_id: str, path: str = "") -> dict[str, object]:
        return spatial_browser.list_entries(root_id, path)

    @app.post("/api/control/spatial/inspect")
    def inspect_spatial_dataset(
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, object]:
        return spatial_browser.inspect(
            root_id=str(payload["root_id"]) if payload.get("root_id") else None,
            relative_path=str(payload["path"]) if payload.get("path") else None,
            value=str(payload["value"]) if payload.get("value") else None,
        )

    @app.post("/api/control/projects", status_code=201)
    def new_project(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        context = create_project(config.projects_root, payload)
        invalidate_catalog_cache()
        return project_descriptor(context)

    @app.get("/api/control/projects/{slug}")
    def project(slug: str) -> dict[str, Any]:
        try:
            context = ProjectContext.load(slug, projects_root=config.projects_root)
        except FileNotFoundError as error:
            raise KeyError(f"Project not found: {slug}") from error
        return project_descriptor(context)

    @app.put("/api/control/projects/{slug}")
    def edit_project(
        slug: str,
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        try:
            context = ProjectContext.load(slug, projects_root=config.projects_root)
        except FileNotFoundError as error:
            raise KeyError(f"Project not found: {slug}") from error
        if store.has_active_job(slug):
            raise FileExistsError("Cannot edit a project while it is executing")
        require_mutable_execution(context, "edit")
        updated = project_descriptor(update_project(context, payload))
        invalidate_catalog_cache()
        return updated

    @app.post("/api/control/projects/{slug}/clone", status_code=201)
    def duplicate_project(
        slug: str,
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        try:
            context = ProjectContext.load(slug, projects_root=config.projects_root)
        except FileNotFoundError as error:
            raise KeyError(f"Project not found: {slug}") from error
        cloned = clone_project(context, config.projects_root, payload)
        invalidate_catalog_cache()
        return project_descriptor(cloned)

    @app.delete("/api/control/projects/{slug}", status_code=204)
    def remove_project(
        slug: str,
        payload: dict[str, Any] = Body(...),
    ) -> None:
        if str(payload.get("confirmation", "")) != slug:
            raise ValueError("Project deletion requires the exact project slug")
        if store.has_active_job(slug):
            raise FileExistsError("Cannot delete a project while it is executing")
        try:
            delete_project(config.projects_root, slug)
        except FileNotFoundError as error:
            raise KeyError(f"Project not found: {slug}") from error
        app.state.catalog.refresh()
        invalidate_catalog_cache()

    def execution_payload(
        context: ProjectContext,
        workspaces: list[dict[str, Any]],
    ) -> tuple[dict[str, Any] | None, str | None]:
        execution = project_execution(context)
        if execution is None:
            return None, None
        workspace_id = None
        target = (context.configured_path("output_dir") / "review.gpkg").resolve()
        for workspace in workspaces:
            candidate_id = str(workspace["workspace_id"])
            if app.state.catalog.workspace_path(candidate_id).resolve() == target:
                workspace_id = candidate_id
                break
        execution["workspace_id"] = workspace_id
        execution["review_url"] = (
            f"/review?project={context.project_slug}&workspace={workspace_id}"
            if workspace_id and execution["reviewable"]
            else None
        )
        execution["metrics_url"] = (
            f"/analysis?project={context.project_slug}&workspace={workspace_id}"
            if workspace_id and execution["reviewable"]
            else None
        )
        return execution, workspace_id

    @app.get("/api/control/projects/{slug}/execution")
    def configured_execution(slug: str) -> dict[str, Any] | None:
        try:
            context = ProjectContext.load(slug, projects_root=config.projects_root)
        except FileNotFoundError as error:
            raise KeyError(f"Project not found: {slug}") from error
        workspaces = [
            descriptor.as_dict()
            for descriptor in app.state.catalog.list_workspaces()
        ]
        return execution_payload(context, workspaces)[0]

    def build_control_catalog() -> dict[str, Any]:
        workspaces = [
            descriptor.as_dict()
            for descriptor in app.state.catalog.list_workspaces(refresh=False)
        ]

        def project_payloads() -> tuple[list[dict[str, Any]], set[str], bool]:
            projects_payload = []
            matched_workspace_ids: set[str] = set()
            missing_reviewable_workspace = False
            for descriptor in list_project_descriptors(config.projects_root):
                context = ProjectContext.load(
                    descriptor["slug"],
                    projects_root=config.projects_root,
                )
                execution, workspace_id = execution_payload(context, workspaces)
                if workspace_id is not None:
                    matched_workspace_ids.add(workspace_id)
                elif execution is not None and execution["reviewable"]:
                    missing_reviewable_workspace = True
                projects_payload.append({**descriptor, "execution": execution})
            return (
                projects_payload,
                matched_workspace_ids,
                missing_reviewable_workspace,
            )

        projects_payload, matched_workspace_ids, missing_workspace = (
            project_payloads()
        )
        if missing_workspace:
            workspaces = [
                descriptor.as_dict()
                for descriptor in app.state.catalog.list_workspaces()
            ]
            projects_payload, matched_workspace_ids, _ = project_payloads()
        return {
            "models": model_catalog_descriptors(),
            "resource_catalogs": resource_store.catalogs(),
            "projects": projects_payload,
            "external_workspaces": [
                item
                for item in workspaces
                if item["workspace_id"] not in matched_workspace_ids
            ],
        }

    @app.get("/api/control/catalog")
    def control_catalog() -> dict[str, Any]:
        nonlocal catalog_cache
        with catalog_cache_lock:
            project_revision = project_catalog_revision()
            job_revision = tuple(
                (job.job_id, job.state, job.finished_at)
                for job in store.list_jobs()
            )
            if (
                catalog_cache is not None
                and catalog_cache[0] == project_revision
                and catalog_cache[1] == job_revision
            ):
                return catalog_cache[2]
            payload = build_control_catalog()
            catalog_cache = (project_revision, job_revision, payload)
            return payload

    @app.post("/api/control/projects/{slug}/preflight")
    def preflight(
        slug: str,
        payload: dict[str, Any] = Body(default={}),
    ) -> dict[str, Any]:
        try:
            context = ProjectContext.load(slug, projects_root=config.projects_root)
        except FileNotFoundError as error:
            raise KeyError(f"Project not found: {slug}") from error
        require_mutable_execution(context, "preflight")
        return preflight_project(context, _run_spec(context, payload))

    @app.post("/api/control/projects/{slug}/preflight-draft")
    def preflight_draft(
        slug: str,
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        try:
            context = ProjectContext.load(slug, projects_root=config.projects_root)
        except FileNotFoundError as error:
            raise KeyError(f"Project not found: {slug}") from error
        if store.has_active_job(slug):
            raise FileExistsError("Cannot validate edits while a project is executing")
        require_mutable_execution(context, "preflight edits for")
        draft = preview_project(context, payload)
        return preflight_project(draft, RunSpec.from_config(draft.config))

    @app.post("/api/control/project-drafts/preflight")
    def preflight_new_draft(
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        return preflight_new_project_draft(config.projects_root, payload)

    @app.get("/api/control/jobs")
    def jobs(project_slug: str | None = None) -> list[dict[str, Any]]:
        return [job.as_dict() for job in store.list_jobs(project_slug)]

    @app.post("/api/control/jobs", status_code=202)
    def launch_job(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        slug = str(payload.get("project_slug", "")).strip()
        if not slug:
            raise ValueError("project_slug is required")
        try:
            context = ProjectContext.load(slug, projects_root=config.projects_root)
        except FileNotFoundError as error:
            raise KeyError(f"Project not found: {slug}") from error
        require_mutable_execution(context, "launch")
        spec = _run_spec(context, payload)
        preflight = preflight_project(context, spec)
        if not preflight["ready"]:
            raise ValueError("Project preflight failed")
        request = asdict(spec)
        request["all_samples"] = bool(spec.source_fids or spec.count is None)
        job = store.create_job(
            slug,
            slug,
            spec.device,
            request,
            operators=spec.operators,
        )
        try:
            launched = runner.launch(job).as_dict()
            invalidate_catalog_cache()
            return launched
        except Exception as error:
            store.finish(job.job_id, "cancelled", error=str(error))
            raise

    @app.get("/api/control/jobs/{job_id}")
    def job(job_id: str) -> dict[str, Any]:
        return store.get_job(job_id).as_dict()

    @app.get("/api/control/jobs/{job_id}/events")
    def job_events(job_id: str) -> list[dict[str, Any]]:
        return [event.as_dict() for event in store.list_events(job_id)]

    @app.get("/api/control/jobs/{job_id}/log")
    def job_log(job_id: str) -> dict[str, str]:
        return {"log": runner.read_log(job_id)}

    @app.post("/api/control/jobs/{job_id}/cancel")
    def cancel_job(job_id: str) -> dict[str, Any]:
        return runner.cancel(job_id).as_dict()

    @app.get("/api/control/workspaces/{workspace_id}/statistics")
    def statistics(workspace_id: str) -> dict[str, Any]:
        workspace = app.state.catalog.workspace_path(workspace_id)
        return workspace_statistics(workspace)

    return app
