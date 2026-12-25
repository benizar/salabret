"""Unified FastAPI shell for segmentation, review, and analysis."""

from __future__ import annotations

from dataclasses import asdict
from html import escape
import math
from pathlib import Path
import tempfile
import shutil
import sqlite3
from contextlib import closing
from string import Template
from threading import Lock
from typing import Any, Mapping

from rasterio.errors import RasterioError
from fiona.errors import FionaError

try:
    from starlette.background import BackgroundTask
    from starlette.concurrency import run_in_threadpool
    from starlette.requests import Request
    from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
except ImportError:  # pragma: no cover - dependency-light CLI installations
    pass

from salabret_pipeline.project import ProjectContext, ProjectLayout, RunSpec, normalize_operators
from salabret_pipeline.calades import calada_layout, new_calada, project_calades
from salabret_pipeline.transfer import export_project, import_project, plan_project_archive
from salabret_pipeline.config import load_task_defaults, model_config_paths
from salabret_pipeline.model_catalog import list_model_manifests
from salabret_review import create_catalog_app
from salabret_review.workspace import source_seed_view

from .analysis import workspace_statistics
from .local_inputs import require_local_inputs, require_local_project
from .startup import initial_draft
from .config import ReferenceMap, WebConfig, load_project_reference_maps
from .project_preferences import project_crew, project_roster, save_preference
from .crew import CrewAdministration
from .device import cuda_available
from salabret_review.workspace import workspace_metadata
from .map_preview import preview_bounds, render_raster_preview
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
    has_initial_plan, inference_draft, project_data_locked, save_project_fields, save_inference_plan,
)
from .runner import JobRunner
from .spatial import SpatialBrowser
from .selection import eligible_count
from salabret_pipeline.activity import ProjectActivity
from .people import people_directory
from .workflow import recorded_calada_fields, stage_permissions
from urllib.parse import urlencode
from .model_library import register_model_library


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
        from fastapi.staticfiles import StaticFiles
        from .project_activity import active_session, local_session, register_sessions, workspace_action
        from fastapi import HTTPException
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
    input_roots = tuple(root.path for root in config.input_roots)
    named_roots = {root.root_id: root.path for root in config.input_roots}
    catalog_cache_lock = Lock()
    preference_lock = Lock()
    catalog_cache: tuple[
        tuple[tuple[str, int, int], ...],
        tuple[tuple[str, str, str | None], ...],
        dict[str, Any],
    ] | None = None

    def project_catalog_revision() -> tuple[tuple[str, int, int], ...]:
        paths = [
            *config.projects_root.glob("*/project.yaml"),
            *config.projects_root.glob("*/dist/run.yaml"),
            *config.projects_root.glob('*/calades/*.yaml'),
            *config.projects_root.glob('*/dist/calades/*/run.yaml'),
            *config.projects_root.glob('*/resources/people.yaml'),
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
        for path in model_config_paths():
            state = path.stat()
            revision.append((f"model:{path}", state.st_mtime_ns, state.st_size))
        return tuple(revision)

    def invalidate_catalog_cache() -> None:
        nonlocal catalog_cache
        with catalog_cache_lock:
            catalog_cache = None

    app.state.job_store = store
    app.state.job_runner = runner
    app.state.web_config = config
    app.state.spatial_browser = spatial_browser

    def load_plan(slug: str, calada: str = 'inicial') -> ProjectContext:
        try:
            return ProjectContext.load(slug, projects_root=config.projects_root, calada_id=calada)
        except FileNotFoundError as error:
            raise KeyError(f'No s’ha trobat l’eixida {calada} de la campanya {slug}.') from error

    register_sessions(app,load_plan)

    def require_mutable_execution(context: ProjectContext, action: str) -> None:
        if context.data_only:
            raise FileExistsError('Desa el pla de l’eixida abans de comprovar-lo o executar-lo.')
        execution = project_execution(context)
        if execution and execution["state"] in _READ_ONLY_EXECUTION_STATES:
            raise FileExistsError(
                f"Cannot {action} a project with an immutable "
                f"{execution['state']} execution; crea una nova eixida a la campanya"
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

    @app.exception_handler(FileNotFoundError)
    async def missing_file_handler(_request: Any, error: FileNotFoundError) -> JSONResponse:
        return JSONResponse(status_code=422, content={'detail':f'Falta un fitxer necessari: {error}'})

    @app.get("/", include_in_schema=False)
    def home() -> RedirectResponse:
        return RedirectResponse("/projects", status_code=307)

    def editor_page(project_view: bool) -> HTMLResponse:
        """Render route identity before first paint; both pages reuse the spatial widgets."""
        html = (assets / 'segment.html').read_text(encoding='utf-8')
        for panel in ('seed-selection', 'execution', 'project-library', 'campaign-review'):
            html = html.replace(f'@{panel}-panel@', (assets / 'panels' / f'{panel}.html').read_text(encoding='utf-8'))
        return HTMLResponse(html.replace('@editor@', 'project' if project_view else 'plan')
                            .replace('@heading@', 'Campanyes' if project_view else 'Eixides')
                            .replace('@project-current@', 'aria-current="page"' if project_view else '')
                            .replace('@plan-current@', '' if project_view else 'aria-current="page"'), headers={'Cache-Control':'no-store'})

    @app.get("/segment", include_in_schema=False)
    def segment_page(project: str = '', calada: str = '', workspace: str = '') -> Any:
        if project.startswith('external:'):
            flow = flow_state(project, calada, workspace)
            workspace_id = flow['workspace_id']
            if flow['project'] != project or not workspace_id or (workspace and workspace != workspace_id):
                raise KeyError('No s’ha trobat l’eixida registrada.')
            fields = recorded_calada_fields(app.state.catalog.workspace_path(workspace_id))
            summary = (
                '<dl class="run-record">' + ''.join(
                    f'<div><dt>{escape(label)}</dt><dd>{escape(value)}</dd></div>'
                    for label, value in fields
                ) + '</dl>' if fields else '<p>El paquet no inclou les metadades de l’eixida.</p>'
            )
            page = Template((assets / 'recorded-calada.html').read_text(encoding='utf-8'))
            return HTMLResponse(page.substitute(
                project_name=escape(flow['project_name']),
                calada_name=escape(flow['calada_name']),
                summary=summary,
            ), headers={'Cache-Control': 'no-store'})
        if not project:
            return RedirectResponse('/projects', status_code=303)
        return editor_page(False)

    @app.get("/analysis", include_in_schema=False)
    def analysis_page() -> FileResponse:
        """Serve the current analysis markup alongside its chart modules."""
        return FileResponse(assets / "analysis.html", headers={"Cache-Control": "no-store"})

    @app.get("/export", include_in_schema=False)
    def export_page() -> FileResponse:
        return FileResponse(assets / "export.html")

    @app.get('/projects', include_in_schema=False)
    def projects_page() -> HTMLResponse:
        """The data editor and the plan editor share field widgets, not save operations."""
        return editor_page(True)

    register_model_library(app, assets)

    @app.get("/brand.svg", include_in_schema=False)
    def brand_icon() -> FileResponse:
        return FileResponse(Path(__file__).resolve().parents[1] / 'res/brand/salabret-dock.svg')

    @app.get("/api/control/projects")
    def projects() -> list[dict[str, Any]]:
        return list_project_descriptors(config.projects_root)

    @app.get('/api/control/startup-draft')
    def startup_draft() -> dict[str, Any] | None:
        """Suggest local inputs for the landing form without creating a project."""
        return initial_draft(spatial_browser, config.startup_drafts)

    @app.get("/api/control/models")
    def models() -> list[dict[str, object]]:
        return model_catalog_descriptors()

    @app.get("/api/control/model-manifests")
    def model_manifests() -> list[dict[str, Any]]:
        return list(list_model_manifests())

    def reference_maps_for(
        project_root: Path | None,
    ) -> tuple[tuple[ReferenceMap, ...], tuple[ReferenceMap, ...], str | None]:
        """Return the effective WMS catalog, its project entries and any load error."""
        if project_root is None:
            return config.reference_maps, (), None
        try:
            project_maps = load_project_reference_maps(project_root)
        except ValueError as error:
            return config.reference_maps, (), str(error)
        if not project_maps:
            return config.reference_maps, (), None
        maps = {(entry.url, entry.layer): entry for entry in (*config.reference_maps, *project_maps)}
        return tuple(maps.values()), project_maps, None

    @app.get("/api/control/projects/{slug}/map-resources")
    def project_map_resources(slug: str) -> dict[str, object]:
        """List web display resources for a saved project, independent of its inputs."""
        maps, project_maps, warning = reference_maps_for(load_plan(slug).root)
        return {
            "reference_maps": [
                {**asdict(entry), "scope": "project" if entry in project_maps else "server"}
                for entry in maps
            ],
            "reference_map_warning": warning,
        }

    @app.post("/api/control/projects/{slug}/map-resources", status_code=201)
    def add_project_map_resource(slug: str, request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """Append a display-only resource without modifying any saved calada."""
        context = load_plan(slug)
        active_session(request, context)
        resource = ReferenceMap.from_mapping(payload)
        with preference_lock:
            existing = load_project_reference_maps(context.root)
            if any((entry.url, entry.layer) == (resource.url, resource.layer) for entry in existing):
                raise FileExistsError("Aquest servei i capa ja són al catàleg de la campanya.")
            save_preference(context.root, "reference-maps.yaml", {"reference_maps": [
                {key: value for key, value in asdict(entry).items() if value is not None}
                for entry in (*existing, resource)
            ]})
        return {**asdict(resource), "scope": "project"}

    @app.get("/api/control/projects/{slug}/people")
    def project_people(slug: str) -> dict[str, list[str]]:
        """Return the editable roster of one saved project."""
        return {"team": project_roster(load_plan(slug))}

    @app.put("/api/control/projects/{slug}/people")
    def update_project_people(slug: str, request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, list[str]]:
        """Update the roster independently of the run and its recorded actors."""
        context = load_plan(slug)
        active_session(request, context)
        if not isinstance(payload.get("team"), list) or not isinstance(payload.get("previous"), list):
            raise ValueError("Cal una llista de noms i la versió que s’està editant.")
        team = list(normalize_operators(payload["team"]))
        with preference_lock:
            if project_crew(context) or slug in config.review_pilots:
                raise FileExistsError("Gestiona els perfils i els rols des de Persones.")
            if project_roster(context) != payload["previous"]:
                raise FileExistsError("La llista de persones ha canviat. Torna a obrir-la abans de desar.")
            save_preference(context.root, "people.yaml", {"team": team})
        invalidate_catalog_cache()
        return {"team": team}

    @app.get("/api/control/projects/{slug}/crew")
    @app.put("/api/control/projects/{slug}/crew")
    def project_crew_admin(
        slug: str, request: Request, payload: dict[str, Any] | None = Body(default=None),
    ) -> JSONResponse:
        """Manage roles only on the private operator workbench with a matching project session."""
        context = load_plan(slug)
        session = active_session(request, context)
        if not session:
            return JSONResponse({"detail": "Obri la campanya des de l’espai local del patró."}, status_code=403)
        with preference_lock:
            admin = CrewAdministration(context, config.review_pilots.get(slug))
            if request.method == "GET":
                result = admin.describe()
            else:
                result = admin.save(payload or {})
                invalidate_catalog_cache()
                ProjectActivity(context.root).record(session, "project", "crew_updated")
        return JSONResponse(result, headers={"Cache-Control": "no-store"})

    @app.get("/api/control/spatial/roots")
    def spatial_roots(project: str = "") -> dict[str, object]:
        maps, _, warning = reference_maps_for(load_plan(project).root if project else None)
        return {
            "roots": spatial_browser.roots(),
            "formats": spatial_browser.formats(),
            "raster_formats": spatial_browser.formats("raster"),
            "reference_maps": maps,
            "reference_map_warning": warning,
        }

    @app.get("/api/control/spatial/entries")
    def spatial_entries(root_id: str, path: str = "", kind: str = "vector") -> dict[str, object]:
        return spatial_browser.list_entries(root_id, path, kind=kind)

    @app.post("/api/control/spatial/inspect")
    def inspect_spatial_dataset(
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, object]:
        value = str(payload['value']) if payload.get('value') else None
        if value and payload.get('project_slug') and not value.startswith('repository://') and not Path(value).is_absolute():
            project = ProjectContext.load(str(payload['project_slug']), projects_root=config.projects_root)
            value = str(project.resolve_path(value))
        return spatial_browser.inspect(
            kind=str(payload.get("kind", "vector")),
            root_id=str(payload["root_id"]) if payload.get("root_id") else None,
            relative_path=str(payload["path"]) if payload.get("path") else None,
            value=value,
        )

    @app.get("/api/control/spatial/raster-preview")
    def raster_preview(
        value: str, crs: str, bbox: str, width: int, height: int, project: str = "",
    ) -> Response:
        try:
            bounds = preview_bounds(crs, bbox, width, height)
            if project and not (value.startswith("repository://") or Path(value).is_absolute()):
                value = str(load_plan(project).resolve_path(value))
            path = spatial_browser.preview_raster(value)
            content = render_raster_preview(path, crs, bounds, width, height)
        except ValueError as error:
            return JSONResponse({"detail": str(error)}, status_code=422)
        except (OSError, RasterioError):
            return JSONResponse({"detail": "No s’ha pogut llegir l’ortofoto local."}, status_code=422)
        if content is None:
            return Response(status_code=204)
        return Response(content, media_type="image/png", headers={"Cache-Control": "no-store"})

    @app.get("/api/control/review-imagery/{workspace_id}")
    def review_imagery(workspace_id: str) -> dict[str, Any]:
        workspace = app.state.catalog.workspace_path(workspace_id)
        descriptor = app.state.catalog.get_descriptor(workspace_id)
        imagery = workspace_metadata(workspace, "imagery")
        sources = imagery.get("sources") or []
        local = None
        for source in sources if isinstance(sources, list) else ():
            if not isinstance(source, dict) or (
                source.get("name"), source.get("type")
            ) != (imagery.get("source"), "geotiff_collection"):
                continue
            folders = source.get("folders")
            if not isinstance(folders, list) or len(folders) != 1 or not isinstance(folders[0], str):
                break
            value = folders[0]
            try:
                if descriptor.project_slug and not (
                    value.startswith("repository://") or Path(value).is_absolute()
                ):
                    value = str(load_plan(descriptor.project_slug).resolve_path(value))
                path = spatial_browser.preview_raster(value, validate=False)
                pantena = spatial_browser.pantena_metadata(path)
            except (KeyError, OSError, ValueError):
                break
            provider = imagery.get("provider") or (pantena or {}).get("provider")
            edition = (
                imagery.get("year") or imagery.get("edition") or imagery.get("date")
                or (pantena or {}).get("year")
            )
            product = imagery.get("product") or "Ortofoto"
            local = {
                "value": str(path),
                "label": " · ".join(str(part) for part in (
                    provider, edition, "Local (Pantena)" if pantena else "Local", product,
                ) if part),
                "provider": provider,
                "product": product,
                "year": edition,
                "attribution": imagery.get("attribution") or "",
                "license": imagery.get("license"),
            }
            break
        projects_root = config.projects_root.resolve()
        project_root = None
        if workspace.is_relative_to(projects_root):
            relative = workspace.relative_to(projects_root)
            if len(relative.parts) > 1:
                root = projects_root / relative.parts[0]
                if (root / "project.yaml").is_file():
                    project_root = root
        maps, _, warning = reference_maps_for(project_root)
        matches = [
            reference for reference in maps
            if all(
                (recorded := imagery.get(key)) is not None
                and (declared := getattr(reference, key)) is not None
                and str(recorded).strip().casefold() == str(declared).casefold()
                for key in ("provider", "product", "year")
            )
        ]
        return {
            "local": local, "reference_maps": maps, "reference_map_warning": warning,
            "matching_reference": matches[0] if matches else None,
        }

    @app.get("/api/control/review-source-seeds/{workspace_id}", response_model=None)
    def review_source_seeds(
        workspace_id: str, minx: float, miny: float, maxx: float, maxy: float,
    ) -> dict[str, object] | JSONResponse:
        bounds = (minx, miny, maxx, maxy)
        if not all(math.isfinite(value) for value in bounds) or not (
            -180 <= minx < maxx <= 180 and -90 <= miny < maxy <= 90
        ):
            return JSONResponse({"detail": "Rectangle de cerca no vàlid."}, status_code=422)
        workspace = app.state.catalog.workspace_path(workspace_id)
        source = workspace_metadata(workspace, "source")
        value, layer = source.get("path"), source.get("layer")
        if not isinstance(value, str) or not isinstance(layer, str) or not layer:
            raise KeyError("Aquest resultat no referencia una font de llavors.")
        candidates = [value]
        if not Path(value).is_absolute() and not value.startswith("repository://"):
            candidates = [f"repository://{value}"]
            slug = app.state.catalog.get_descriptor(workspace_id).project_slug
            if slug:
                try:
                    candidates.insert(0, str(load_plan(slug).resolve_path(value)))
                except (KeyError, ValueError):
                    pass
        for candidate in candidates:
            try:
                path = spatial_browser.preview_vector(candidate)
                return source_seed_view(path, layer, bounds)
            except (FionaError, KeyError, ValueError, OSError):
                continue
        raise KeyError("La font de llavors registrada no està disponible.")

    @app.post("/api/control/projects", status_code=201)
    def new_project(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        layout = ProjectLayout(config.projects_root, str(payload.get('slug', '')))
        require_local_inputs(payload, layout.root, input_roots)
        starter = next((p for p in config.startup_drafts if p.slug == payload.get('starter')), None)
        context = create_project(config.projects_root, payload, input_roots=input_roots, data_only=True, starter=starter)
        invalidate_catalog_cache()
        return {**project_descriptor(context), "session": local_session(context, "create")}

    @app.post("/api/control/projects/import", status_code=201)
    async def restore_project(request: Request) -> dict[str, Any]:
        declared = request.headers.get('content-length')
        if declared is not None:
            upload_bytes = int(declared)
            if upload_bytes > config.project_transfer_max_bytes:
                raise ValueError('Project upload exceeds the transfer size limit')
            if upload_bytes > shutil.disk_usage(tempfile.gettempdir()).free:
                raise ValueError('Espai temporal insuficient per rebre el paquet.')
        with tempfile.TemporaryDirectory(prefix="salabret-upload-") as work:
            path = Path(work) / "project.zip"
            size = 0
            with path.open("wb") as stream:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > config.project_transfer_max_bytes:
                        raise ValueError("Project upload exceeds the transfer size limit")
                    stream.write(chunk)
            context = await run_in_threadpool(
                import_project, path, config.projects_root,
                max_bytes=config.project_transfer_max_bytes, named_roots=named_roots,
            )
        app.state.catalog.refresh()
        invalidate_catalog_cache()
        return {**project_descriptor(context), "session": local_session(context, "import")}

    @app.get("/api/control/projects/{slug}/export")
    def download_project(slug: str, request: Request, mode: str = 'full') -> FileResponse:
        if store.has_active_job(slug):
            raise FileExistsError("Cannot export a project while it is executing")
        try:
            context = ProjectContext.load(slug, projects_root=config.projects_root)
        except FileNotFoundError as error:
            raise KeyError(f"Project not found: {slug}") from error
        session = active_session(request,context)
        temporary = tempfile.TemporaryDirectory(prefix="salabret-download-")
        try:
            path = export_project(
                context, Path(temporary.name) / "project.zip",
                exported_by=(session or {}).get('actor'),
                allowed_input_roots=input_roots, mode=mode, named_roots=named_roots,
                max_bytes=config.project_transfer_max_bytes,
            )
        except Exception:
            temporary.cleanup()
            raise
        if session: ProjectActivity(context.root).record(session,'export','package',ref=mode)
        return FileResponse(
            path, media_type="application/zip", filename=f"{slug}.salabret",
            background=BackgroundTask(temporary.cleanup),
        )

    @app.get('/api/control/projects/{slug}/package-estimate')
    def package_estimate(slug: str, mode: str = 'reference') -> dict[str, Any]:
        """Estimate the selected snapshot from actual file sizes, without writing or hashing tile data."""
        context = load_plan(slug)
        report = plan_project_archive(context, mode=mode, allowed_input_roots=input_roots, named_roots=named_roots).summary()
        free = shutil.disk_usage(config.projects_root).free
        return {**report, 'limit_bytes':config.project_transfer_max_bytes, 'free_bytes':free,
                'fits':report['estimated_bytes'] <= min(free, config.project_transfer_max_bytes)}

    @app.post('/api/control/projects/{slug}/package')
    def package_project(slug: str, request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, str]:
        """Keep a uniquely named portable snapshot alongside the project directories."""
        from uuid import uuid4

        if store.has_active_job(slug):
            raise FileExistsError('Espera que acabe l’eixida abans d’empaquetar la campanya.')
        context = load_plan(slug)
        session = active_session(request,context)
        actor = payload.get('exported_by', (session or {}).get('actor'))
        if project_crew(context):
            actor = session["actor"]
        if not isinstance(actor, str):
            raise ValueError('Indica qui exporta el paquet.')
        mode = payload.get('mode', 'reference')
        if mode not in ('reference', 'linked', 'area', 'full'):
            raise ValueError('Tipus de paquet desconegut.')
        name = f'{context.layout.slug}-{mode}-{uuid4().hex[:12]}.salabret'
        export_project(context, config.projects_root / name, exported_by=actor,
                       allowed_input_roots=input_roots, mode=mode, named_roots=named_roots, max_bytes=config.project_transfer_max_bytes)
        store.remember_package_author(slug, actor.strip())
        ProjectActivity(context.root).record(session,'export','package',actor=actor.strip(),ref=mode)
        return {'filename': name, 'location': f'Carpeta de projectes / {name}', 'exported_by': actor.strip()}

    @app.get("/api/control/projects/{slug}")
    def project(slug: str, calada: str = 'inicial') -> dict[str, Any]:
        return project_descriptor(load_plan(slug, calada))

    @app.get("/api/control/projects/{slug}/calades")
    def project_plans(slug: str) -> list[dict[str, str]]:
        """List the saved eixides for the journal without loading the model catalog."""
        context = load_plan(slug)
        return [
            {
                "calada_id": plan.layout.calada_id,
                "calada_name": plan.config.get("calada", {}).get("name", "Eixida inicial"),
            }
            for plan in project_calades(context)
            if plan is not context or has_initial_plan(context)
        ]

    @app.post('/api/control/projects/{slug}/verify-inputs')
    def verify_project_inputs(slug: str, request: Request, calada: str = 'inicial') -> dict[str, Any]:
        """Explicitly replay only this plan's recorded windows and verify its pinned vectors."""
        from salabret_pipeline.imagery.receipts import verify_inputs
        ctx = load_plan(slug, calada)
        require_local_project(ctx,input_roots)
        session = active_session(request,ctx)
        result = verify_inputs(ctx, (*input_roots,ctx.root))
        if session:
            action = 'verify' if any(result[key] for key in ('vectors', 'windows', 'inventories')) else 'verify_empty'
            ProjectActivity(ctx.root).record(session, 'project', action, calada=calada)
        return result

    @app.post('/api/control/projects/{slug}/calades', status_code=201)
    def add_calada(slug: str, request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """Start another saved plan in the same project, leaving prior results in place."""
        if store.has_active_job(slug):
            raise FileExistsError('Espera que acabe l’eixida en curs.')
        source = load_plan(slug, str(payload.get('source', 'inicial')))
        session = active_session(request,source)
        draft = inference_draft(source, payload['plan']) if 'plan' in payload else source
        if not draft.config['pipeline'].get('models'):
            raise ValueError('Selecciona almenys un model de proposta abans de desar el pla.')
        require_local_project(draft,input_roots)
        if payload.get('base_sha256', source.config_sha256) != source.config_sha256:
            raise FileExistsError('Les dades o el pla han canviat. Torna a obrir-los.')
        result = new_calada(source, str(payload.get('id', '')), payload.get('name', ''), draft=draft)
        ProjectActivity(source.root).record(session,'plan','save_plan',calada=result.layout.calada_id)
        invalidate_catalog_cache()
        return project_descriptor(result)

    @app.put("/api/control/projects/{slug}")
    def edit_project(
        slug: str,
        request: Request,
        payload: dict[str, Any] = Body(...),
        calada: str = 'inicial',
    ) -> dict[str, Any]:
        context = load_plan(slug, calada)
        session = active_session(request,context)
        if store.has_active_job(slug):
            raise FileExistsError("Cannot edit a project while it is executing")
        if calada != 'inicial' or project_data_locked(context):
            raise FileExistsError('Campanya immutable: ja té eixides. Clona-la sense eixides per modificar les dades.')
        require_local_inputs(payload, context.root, input_roots)
        updated = project_descriptor(save_project_fields(context, payload, input_roots))
        ProjectActivity(context.root).record(session,'project','save_data')
        invalidate_catalog_cache()
        return updated

    @app.put('/api/control/projects/{slug}/calades/{calada}')
    def edit_plan(slug: str, calada: str, request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """Save inference parameters only, and only before this execution is frozen."""
        context = load_plan(slug, calada)
        session = active_session(request,context)
        if store.has_active_job(slug):
            raise FileExistsError('La campanya té una eixida en curs.')
        require_mutable_execution(context, 'edit')
        require_local_project(context, input_roots)
        result = save_inference_plan(context, payload)
        ProjectActivity(context.root).record(session,'plan','save_plan',calada=calada)
        invalidate_catalog_cache()
        return project_descriptor(result)

    @app.post("/api/control/projects/{slug}/clone", status_code=201)
    def duplicate_project(
        slug: str,
        request: Request,
        payload: dict[str, Any] = Body(...),
        calada: str = 'inicial',
    ) -> dict[str, Any]:
        context = load_plan(slug)
        session = active_session(request,context)
        cloned = clone_project(context, config.projects_root, payload, input_roots=input_roots)
        ProjectActivity(context.root).record(session,'project','clone',ref=cloned.project_slug)
        invalidate_catalog_cache()
        return {**project_descriptor(cloned), "session": local_session(cloned, "from_clone")}

    @app.delete("/api/control/projects/{slug}", status_code=204)
    def remove_project(
        slug: str,
        request: Request,
        payload: dict[str, Any] = Body(...),
    ) -> None:
        if str(payload.get("confirmation", "")) != slug:
            raise ValueError("Project deletion requires the exact project slug")
        if store.has_active_job(slug):
            raise FileExistsError("Cannot delete a project while it is executing")
        active_session(request, load_plan(slug))
        try:
            delete_project(config.projects_root, slug)
            store.forget_package_authors(slug)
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
        query = urlencode({'project':context.project_slug, 'calada':context.layout.calada_id, 'workspace':workspace_id or ''})
        execution["review_url"] = (
            f"/review?{query}"
            if workspace_id and execution["reviewable"]
            else None
        )
        execution["metrics_url"] = (
            f"/analysis?{query}"
            if workspace_id and execution["reviewable"]
            else None
        )
        return execution, workspace_id

    @app.get("/api/control/projects/{slug}/execution")
    def configured_execution(slug: str, calada: str = 'inicial') -> dict[str, Any] | None:
        context = load_plan(slug, calada)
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
                plans = []
                for plan in project_calades(context):
                    if plan is context and not has_initial_plan(context):
                        continue
                    execution, workspace_id = execution_payload(plan, workspaces)
                    if workspace_id is not None:
                        matched_workspace_ids.add(workspace_id)
                    elif execution is not None and execution['reviewable']:
                        missing_reviewable_workspace = True
                    data = descriptor if plan is context else project_descriptor(plan)
                    plans.append({**data, 'execution': execution})
                initial = next((p for p in plans if p['calada_id'] == 'inicial'), {})
                projects_payload.append({**descriptor, 'execution':initial.get('execution'), 'calades':plans,
                                         'data_locked':bool(plans or descriptor['has_results'])})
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
            "devices": {"cuda_available": cuda_available()},
            'transfer_limit_bytes': config.project_transfer_max_bytes,
            'vocabularies':load_task_defaults()['vocabularies'],
            "model_manifests": list(list_model_manifests()),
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

    @app.get('/api/control/people')
    def people(project: str = '') -> dict[str, list[str]]:
        """Suggestions are local display names, never a new team or an implicit actor."""
        return people_directory(control_catalog(), app.state.catalog, store, project)

    def flow_state(project: str = '', calada: str = '', workspace: str = '') -> dict[str, Any]:
        """Resolve an exact project/run pair or an explicitly opened portable result."""
        catalog = control_catalog()
        chosen = None
        project_name = ''
        external = None
        for parent in catalog['projects']:
            for plan in parent['calades']:
                wid = (plan['execution'] or {}).get('workspace_id')
                if (project == parent['slug'] and (calada or 'inicial') == plan['calada_id']) or (
                    not project and workspace and wid == workspace and (not calada or calada == plan['calada_id'])
                ):
                    chosen = plan
                    project_name = parent['name']
                    break
            if chosen:
                break
        if not chosen and not calada:
            external = next((w for w in catalog['external_workspaces'] if
                             project == 'external:' + w['workspace_id'] or not project and workspace == w['workspace_id']), None)
        key = name = run_id = run_name = ''
        wid = None
        reason = 'Obri una campanya i selecciona una eixida.'
        if chosen:
            key, name, run_id, run_name = chosen['slug'], project_name, chosen['calada_id'], chosen['calada_name']
            result = chosen['execution'] or {}
            wid = result.get('workspace_id')
            reason = '' if result.get('reviewable') else ('Aquesta eixida només ha preparat les imatges.' if result.get('prepare_only')
                     else 'Cal acabar la inferència correctament abans de revisar.')
            last_job = next((j for j in store.list_jobs(key) if j.request.get('calada_id', 'inicial') == run_id), None)
            if last_job and last_job.state in {'queued','running','failed','cancelled'}:
                reason = 'L’eixida encara no ha acabat correctament.'
        elif external:
            wid = external['workspace_id']
            key, name, run_name = 'external:' + wid, external.get('project_name') or external['label'], external.get('run_id') or 'Paquet de revisió'
            reason = ''
        elif project:
            owner = next((p for p in catalog['projects'] if p['slug'] == project), None)
            if owner:
                key, name = owner['slug'], owner['name']
                reason = 'Obri la campanya i selecciona un pla desat.'
        if workspace and wid != workspace:
            reason = 'El resultat no correspon a l’eixida seleccionada.'
        phases = stage_permissions(
            wid, app.state.catalog.workspace_path(wid) if wid else None, reason,
            minimum_accepted=config.minimum_accepted_masks, external=bool(external),
        )
        query = urlencode({**({'project':key} if key else {}), **({'calada':run_id} if run_id else {})})
        project_url = '/projects?' + query if key and not external else '/projects?action=projects'
        return {**phases, 'project':key, 'project_name':name, 'calada':run_id, 'calada_name':run_name,
                 'params':query, 'segment_url': '/segment?' + query if chosen or external else None,
                'project_url':project_url}

    @app.get('/api/control/workflow')
    def current_flow(project: str = '', calada: str = '', workspace: str = '') -> dict[str, Any]:
        return flow_state(project, calada, workspace)

    @app.middleware('http')
    async def enforce_stage(request: Request, call_next: Any) -> Any:
        """Guard direct page URLs and workspace operations in the unified app only."""
        # The desktop listener belongs exclusively to the local operator. The
        # Tailscale proxy must terminate at the separate, scoped review app.
        if "tailscale-user-login" in request.headers or (
            request.method not in {"GET", "HEAD"} and "origin" in request.headers
            and request.headers.getlist("origin") != [str(request.base_url).rstrip("/")]
        ):
            return JSONResponse({"detail": "Espai privat del patró."}, status_code=403)
        path = request.scope["path"]
        if path in {'/review', '/analysis', '/export'}:
            params = request.query_params
            flow = await run_in_threadpool(flow_state, *(params.get(k, '') for k in ('project','calada','workspace')))
            stage = path[1:]
            if not flow[stage]:
                target = flow['segment_url'] or flow['project_url']
                if flow['review'] and stage != 'review':
                    target = ('/analysis?' if stage == 'export' and flow['analysis'] else '/review?') + flow['params']
                return RedirectResponse(target + '&blocked=' + stage, status_code=303)
        else:
            parts = path.split('/')
            wid = parts[3] if path.startswith('/api/workspaces/') and len(parts) >= 5 else None
            if len(parts) > 2 and parts[1] == 'api' and parts[2] in {'collections','reviewers','evidence'}:
                # The standalone review app keeps its API. In the unified app
                # legacy unscoped calls may address only one unambiguous result.
                entries = await run_in_threadpool(app.state.catalog.list_workspaces)
                if len(entries) != 1:
                    return JSONResponse({'detail':'Selecciona una eixida.'}, status_code=409)
                wid = entries[0].workspace_id
            if wid:
                flow = await run_in_threadpool(flow_state, '', '', wid)
                stage = 'export' if path.endswith('/export.geojson') else 'review'
                if not flow[stage]:
                    return JSONResponse({'detail':flow['reasons'][stage]}, status_code=409)
                request.state.reviewed_exports_only = stage == 'export'
                action = workspace_action(path,request.method)
                if flow['project'] and not flow['project'].startswith('external:'):
                    try:
                        crew = await run_in_threadpool(project_crew, config.projects_root / flow["project"])
                    except (KeyError, OSError, ValueError) as error:
                        return JSONResponse({"detail": str(error)}, status_code=409)
                    if crew:
                        member = crew.patron
                        request.state.campaign_crew = crew
                        request.state.authenticated_member = member
                        if request.headers.get("X-Salabret-Member", member.reviewer_id) != member.reviewer_id:
                            return JSONResponse({"detail": "Ha canviat el Patró. Torna a obrir la revisió."}, status_code=409)
                        if request.method not in {"GET", "HEAD"} and "reviewers" in parts:
                            return JSONResponse({"detail": "Gestiona els perfils des de Persones."}, status_code=403)
                        if request.headers.get("X-Reviewer-ID", member.reviewer_id) != member.reviewer_id:
                            return JSONResponse({"detail": "Aquesta revisió correspon al patró."}, status_code=403)
                    if not action:
                        return await call_next(request)
                    project = await run_in_threadpool(load_plan, flow["project"])
                    log = ProjectActivity(project.root)
                    try:
                        session = await run_in_threadpool(active_session, request, project)
                    except FileExistsError as error:
                        return JSONResponse({'detail':str(error)}, status_code=409)
                    except HTTPException as error:
                        return JSONResponse({"detail": error.detail}, status_code=error.status_code)
                    request.state.session_actor = (session or {}).get('actor')
                    response = await call_next(request)
                    if 200 <= response.status_code < 300:
                        await run_in_threadpool(log.record,session,*action,calada=flow['calada'],
                                                actor=getattr(request.state,'activity_actor',None))
                    return response
        return await call_next(request)

    @app.get('/api/control/analysis-options')
    def analysis_options() -> list[dict[str, str]]:
        """Compare results with enough accepted masks, including sibling calades."""
        catalog = control_catalog()
        candidates = [p['execution']['workspace_id'] for parent in catalog['projects'] for p in parent['calades']
                      if p['execution'] and p['execution'].get('workspace_id') and p['execution']['reviewable']]
        candidates.extend(w['workspace_id'] for w in catalog['external_workspaces'])
        return [{'workspace_id':w, 'label':f"{state['project_name']} · {state['calada_name']}"} for w in candidates
                if (state := flow_state(workspace=w))['analysis']]

    @app.post("/api/control/projects/{slug}/preflight")
    def preflight(
        slug: str,
        request: Request,
        payload: dict[str, Any] = Body(default={}),
        calada: str = 'inicial',
    ) -> dict[str, Any]:
        context = load_plan(slug, calada)
        require_mutable_execution(context, "preflight")
        require_local_project(context, input_roots)
        session = active_session(request,context)
        result = preflight_project(context, _run_spec(context, payload), (*input_roots, context.root))
        if session: ProjectActivity(context.root).record(session,'plan','check' if result['ready'] else 'check_blocked',calada=calada)
        return result

    @app.post('/api/control/projects/{slug}/eligible-seeds')
    def eligible_seeds(slug: str, payload: dict[str, Any] = Body(...), calada: str = 'inicial') -> dict[str, int]:
        """Read the plan's vector source; this does not preflight, save or launch a job."""
        return {'count': eligible_count(load_plan(slug, calada), payload, input_roots)}

    @app.post("/api/control/projects/{slug}/preflight-draft")
    def preflight_draft(
        slug: str,
        request: Request,
        payload: dict[str, Any] = Body(...),
        calada: str = 'inicial',
    ) -> dict[str, Any]:
        context = load_plan(slug, calada)
        if store.has_active_job(slug):
            raise FileExistsError("Cannot validate edits while a project is executing")
        session = active_session(request,context)
        new_key = payload.get('new_plan') if 'plan' in payload else None
        if not new_key:
            require_mutable_execution(context, "preflight edits for")
        if 'plan' in payload:
            draft = inference_draft(context, payload['plan'])
            if new_key:
                draft = calada_layout(context, str(new_key), 'Esborrany', draft=draft)
        else:
            require_local_inputs(payload, context.root, input_roots)
            draft = preview_project(context, payload)
        require_local_project(draft, input_roots)
        result = preflight_project(draft, RunSpec.from_config(draft.config), (*input_roots, context.root))
        if session: ProjectActivity(context.root).record(session,'plan','check_draft',calada=new_key or calada,
                                                         ref='Correcte' if result['ready'] else 'Amb incidències')
        return result

    @app.post("/api/control/project-drafts/preflight")
    def preflight_new_draft(
        payload: dict[str, Any] = Body(...),
    ) -> dict[str, Any]:
        layout = ProjectLayout(config.projects_root, str(payload.get('slug', '')))
        require_local_inputs(payload, layout.root, input_roots)
        return preflight_new_project_draft(config.projects_root, payload, (*input_roots, layout.root))

    @app.get("/api/control/jobs")
    def jobs(project_slug: str | None = None) -> list[dict[str, Any]]:
        return [job.as_dict() for job in store.list_jobs(project_slug)]

    @app.post("/api/control/jobs", status_code=202)
    def launch_job(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        slug = str(payload.get("project_slug", "")).strip()
        if not slug:
            raise ValueError("project_slug is required")
        calada = str(payload.get('calada_id', 'inicial'))
        context = load_plan(slug, calada)
        require_mutable_execution(context, "launch")
        session = active_session(request,context)
        if session and (project_crew(context) or not ('operators' in payload or 'operator' in payload)):
            payload = {**payload,'operators':[session['actor']]}
        require_local_project(context, input_roots)
        if not (payload.get('operators') or payload.get('operator')):
            raise ValueError('Indica qui executa aquesta eixida.')
        spec = _run_spec(context, payload)
        if not spec.operators:
            raise ValueError('Indica qui executa aquesta eixida.')
        preflight = preflight_project(context, spec, (*input_roots, context.root))
        if not preflight["ready"]:
            raise ValueError("Project preflight failed")
        launch = asdict(spec)
        launch['calada_id'] = calada
        if session: launch['session_id'] = session['id']
        launch["all_samples"] = bool(spec.source_fids or spec.count is None)
        job = store.create_job(
            slug,
            slug if calada == 'inicial' else calada,
            spec.device,
            launch,
            operators=spec.operators,
        )
        try:
            launched = runner.launch(job).as_dict()
        except Exception as error:
            store.finish(job.job_id, "cancelled", error=str(error))
            raise
        ProjectActivity(context.root).record(session,'run','launch',actor=' · '.join(spec.operators),calada=calada,ref=job.job_id)
        invalidate_catalog_cache()
        return launched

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
    def cancel_job(job_id: str, request: Request) -> dict[str, Any]:
        job = store.get_job(job_id)
        context = load_plan(job.project_slug)
        session = active_session(request,context)
        result = runner.cancel(job_id).as_dict()
        if result['state'] == 'cancelled':
            ProjectActivity(context.root).record(session,'run','cancel',calada=job.request.get('calada_id','inicial'),ref=job_id)
        return result

    @app.get("/api/control/workspaces/{workspace_id}/statistics")
    @app.post('/api/control/workspaces/{workspace_id}/statistics')
    def statistics(workspace_id: str, request: Request) -> dict[str, Any]:
        state = flow_state(workspace=workspace_id)
        if not state['analysis']:
            raise FileExistsError(state['reasons']['analysis'])
        workspace = app.state.catalog.workspace_path(workspace_id)
        project = load_plan(state['project']) if request.method == 'POST' and not state['project'].startswith('external:') else None
        session = active_session(request, project) if project else None
        result = workspace_statistics(workspace)
        if request.method == 'POST':
            after = flow_state(workspace=workspace_id)
            if not after['analysis'] or after['revision'] != state['revision']:
                raise FileExistsError('La revisió ha canviat durant l’anàlisi. Torna a calcular-la.')
            store.record_analysis(workspace_id, after['revision'])
            if project:
                ProjectActivity(project.root).record(session, 'analysis', 'analyse', calada=state['calada'])
        return result

    @app.get('/api/control/workspaces/{workspace_id}/pending')
    def pending_masks(workspace_id: str) -> dict[str, int]:
        """Count masks awaiting a final review across this result's output collections."""
        workspace = app.state.catalog.workspace_path(workspace_id)
        with closing(sqlite3.connect(workspace.as_uri() + '?mode=ro', uri=True)) as db:
            count, = db.execute("""SELECT COUNT(*) FROM gr_items i JOIN gr_collections c
                ON c.collection_id=i.collection_id WHERE c.purpose='mask_output'
                AND i.review_state='pending'""").fetchone()
        return {'pending': count}

    return app
