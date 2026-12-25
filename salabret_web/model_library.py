"""Server-wide model and task vocabulary library for the local workbench."""

import json
from html import escape
from pathlib import Path
from string import Template
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import parse_qs, quote

import yaml

from salabret_pipeline.config import load_task_defaults, model_config_path
from salabret_pipeline.model_catalog import list_model_manifests, validate_model_record


def _register_definition(source: str) -> None:
    if any(isinstance(token, yaml.AliasToken) for token in yaml.scan(source)):
        raise ValueError("La fitxa del model no pot contindre àlies YAML.")
    record = yaml.safe_load(source)
    if not isinstance(record, dict) or not isinstance(record.get("module"), str):
        raise ValueError("La fitxa necessita un identificador de model al camp «module».")
    json.dumps(record, allow_nan=False)
    name = record["module"]
    path = model_config_path(name)
    validate_model_record(name, record)
    with TemporaryDirectory(dir=path.parent.parent, prefix=".model-") as directory:
        staged = Path(directory) / path.name
        staged.write_text(source, encoding="utf-8")
        try:
            path.parent.mkdir()
        except FileExistsError as error:
            raise FileExistsError(f"Ja existeix el mòdul «{name}».") from error
        try:
            staged.replace(path)
        except OSError:
            path.parent.rmdir()
            raise


def register_model_library(app: Any, assets: Path) -> None:
    """Expose the catalog and its trusted definitions outside any campaign."""
    from starlette.concurrency import run_in_threadpool
    from starlette.requests import Request
    from starlette.responses import FileResponse, HTMLResponse, RedirectResponse, Response

    def render_library(error: str = "", source: str = "", status_code: int = 200) -> HTMLResponse:
        cards = []
        for model in list_model_manifests():
            classes = model["provenance"].get("target_classes")
            scope = ", ".join(map(str, classes)) if isinstance(classes, list) else (
                "Vocabulari obert" if classes == "open vocabulary" else "Segmentació"
            )
            status = "Executable" if model["status"] == "ready" else "Pendent d’integració"
            cards.append(
                f'<li><strong>{escape(model["label"])}</strong> · {escape(scope)} · {status} '
                f'· <a href="/api/control/model-yaml/{quote(model["name"])}">Fitxa YAML</a></li>'
            )
        vocabularies = []
        for key, entry in load_task_defaults()["vocabularies"].items():
            vocabularies.append(
                f'<details><summary>{escape(entry.get("label", key))}</summary>'
                f'<p>Objectes: {escape(", ".join(entry["positive_labels"]))}</p>'
                f'<p>Confusors: {escape(", ".join(entry["negative_labels"]))}</p></details>'
            )
        page = Template((assets / "model-library.html").read_text(encoding="utf-8"))
        return HTMLResponse(page.substitute(
            models="".join(cards), vocabularies="".join(vocabularies),
            error=escape(error), source=escape(source), form_state=" open" if error else "",
        ), status_code=status_code)

    @app.get("/models", include_in_schema=False)
    def model_library() -> HTMLResponse:
        return render_library()

    @app.post("/models", include_in_schema=False)
    async def add_model(request: Request) -> Response:
        if request.headers.get("Origin") != str(request.base_url).rstrip("/"):
            return HTMLResponse("Origen de la petició no autoritzat.", status_code=403)
        if request.headers.get("Content-Type") != "application/x-www-form-urlencoded":
            return HTMLResponse("Format de formulari desconegut.", status_code=415)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 256 * 1024:
                return HTMLResponse("La fitxa YAML és massa gran.", status_code=413)
            body.extend(chunk)
        source = ""
        try:
            source, = parse_qs(body.decode(), max_num_fields=1).get("definition", [""])
            await run_in_threadpool(_register_definition, source)
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError, yaml.YAMLError) as error:
            return await run_in_threadpool(render_library, str(error), source, 400)
        except FileExistsError as error:
            return await run_in_threadpool(render_library, str(error), source, 409)
        except OSError:
            return await run_in_threadpool(render_library, "No es pot escriure al registre de models.", source, 503)
        return RedirectResponse("/models", status_code=303)

    @app.get("/api/control/model-yaml/{name}", include_in_schema=False)
    def model_yaml(name: str) -> FileResponse:
        if name in {model["name"] for model in list_model_manifests()}:
            return FileResponse(model_config_path(name), filename=f"{name}.yaml", media_type="application/yaml")
        raise KeyError("No s’ha trobat el model al catàleg.")
