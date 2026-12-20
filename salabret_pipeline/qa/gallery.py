"""Publish the local, self-contained gallery and its case index."""

from __future__ import annotations

import html
import json
from importlib.resources import files
from pathlib import Path
from typing import Any, Callable, Iterable

import yaml

from ..config import project_relative_path
from ..grading import CONSENSUS_GRADE_COLORS
from ..imagery.wms import redact_url
from ..types import Consensus, Detection, PreparedSample, Segmentation

from .evidence import (
    _case_grid_dimensions,
    _consensus_grade,
    _count_label,
    _display_models,
    _imagery_label,
    _installation_count,
    _proposal_mask_entries,
    _validation_index,
)
from .figures import render_case, render_final_panel
from .map_layers import _chip_coverage_percent, _chip_layout_label
from .style import DEFAULT_CHIP_GUIDE_WIDTH_RATIO, MODEL_LABELS


GALLERY_STYLE = files(__package__).joinpath("gallery.css").read_text(encoding="utf-8")
GALLERY_SCRIPT = files(__package__).joinpath("viewer.js").read_text(encoding="utf-8")


def render_gallery(
    qa_dir: Path,
    samples: list[PreparedSample],
    detections: list[Detection],
    consensuses: list[Consensus],
    segmentations: list[Segmentation],
    *,
    max_cases: int,
    dpi: int,
    chip_config: dict[str, Any] | None = None,
    model_names: Iterable[str] | None = None,
    imagery_config: dict[str, Any] | None = None,
    proposal_validation_config: dict[str, Any] | None = None,
    chip_guide_width_ratio: float = DEFAULT_CHIP_GUIDE_WIDTH_RATIO,
    chip_display_offset_m: float = 0.8,
    path_serializer: Callable[[Path], str] = project_relative_path,
) -> Path:
    """Render case SVGs and create a responsive offline review gallery."""
    qa_dir.mkdir(parents=True, exist_ok=True)
    display_models = _display_models(detections, model_names)
    map_columns, map_rows = _case_grid_dimensions(len(display_models))
    cards: list[str] = []
    cases: list[dict[str, object]] = []
    selected_samples = samples[:max_cases]
    orthophoto_label = _imagery_label(imagery_config)
    imagery_layer = str((imagery_config or {}).get("layer") or "no indicada")
    imagery_metadata = {
        key: imagery_config.get(key)
        for key in (
            "provider",
            "product",
            "year",
            "layer",
            "service_url",
            "resolution_m",
            "attribution",
            "license",
            "published_at",
            "terms_url",
        )
        if imagery_config is not None and imagery_config.get(key) is not None
    }
    if imagery_metadata.get("service_url") is not None:
        imagery_metadata["service_url"] = redact_url(
            str(imagery_metadata["service_url"])
        )
    for case_index, sample in enumerate(selected_samples):
        case_dir = qa_dir / "cases" / sample.sample_id
        svg_path = case_dir / "summary.svg"
        png_path = case_dir / "summary.png"
        final_svg_path = case_dir / "final.svg"
        render_case(
            sample,
            detections,
            consensuses,
            segmentations,
            svg_path,
            dpi=dpi,
            chip_config=chip_config,
            model_names=display_models,
            imagery_config=imagery_config,
            proposal_validation_config=proposal_validation_config,
            chip_guide_width_ratio=chip_guide_width_ratio,
            chip_display_offset_m=chip_display_offset_m,
            preview_path=png_path,
        )
        render_final_panel(
            sample,
            detections,
            consensuses,
            segmentations,
            final_svg_path,
            dpi=dpi,
            proposal_validation_config=proposal_validation_config,
        )
        sample_detections = [
            item
            for item in detections
            if item.sample_id == sample.sample_id
        ]
        sample_consensus = [
            item
            for item in consensuses
            if item.sample_id == sample.sample_id
        ]
        sample_masks = [
            item
            for item in segmentations
            if item.sample_id == sample.sample_id
        ]
        chip_dimensions = [
            {
                "chip_id": chip.chip_id,
                "width_m": round(
                    chip.geometry.bounds[2] - chip.geometry.bounds[0],
                    3,
                ),
                "height_m": round(
                    chip.geometry.bounds[3] - chip.geometry.bounds[1],
                    3,
                ),
                "width_px": chip.width,
                "height_px": chip.height,
            }
            for chip in sorted(sample.chips, key=lambda item: item.chip_id)
        ]
        validation_by_source = _validation_index(sample_detections)
        proposal_by_id = {
            item.detection_id: item
            for item in sample_detections
            if item.appearance.get("validation_source_detection_id") is None
        }
        clear_proposal_score = float(
            (proposal_validation_config or {}).get("clear_proposal_score", 0.70)
        )
        consensus_grade_counts = {
            grade: sum(
                _consensus_grade(
                    item,
                    validation_by_source,
                    proposal_by_id,
                    clear_proposal_score,
                )
                == grade
                for item in sample_consensus
            )
            for grade in CONSENSUS_GRADE_COLORS
        }
        proposal_mask_count = len(
            _proposal_mask_entries(
                sample_consensus,
                sample_detections,
                sample_masks,
                {
                    item.consensus_id: _consensus_grade(
                        item,
                        validation_by_source,
                        proposal_by_id,
                        clear_proposal_score,
                    )
                    for item in sample_consensus
                },
            )
        )
        metadata = {
            "sample_id": sample.sample_id,
            "source_fid": sample.seed.source_fid,
            "source_fids": [
                seed.source_fid for seed in sample.source_seeds
            ],
            "source_seed_ids": list(sample.source_seed_ids),
            "point": [sample.seed.point.x, sample.seed.point.y],
            "points": [
                [seed.point.x, seed.point.y]
                for seed in sample.source_seeds
            ],
            "grouping_type": sample.grouping_type,
            "grouping_id": sample.grouping_id,
            "building_count": len(sample.buildings),
            "chip_count": len(sample.chips),
            "chip_coverage_percent": round(_chip_coverage_percent(sample), 2),
            "chip_layout": _chip_layout_label(sample, chip_config),
            "chips": chip_dimensions,
            "orthophoto": imagery_metadata,
            "composition": {
                "svg": svg_path.name,
                "png_preview": png_path.name,
                "card_svg": final_svg_path.name,
                "language": "en",
                "layout": f"{map_columns + 1}x{map_rows}",
                "columns": map_columns + 1,
                "rows": map_rows,
                "map_columns": map_columns,
                "photointerpreted_point_panel": "chip_index",
                "chip_guide_width_ratio": chip_guide_width_ratio,
                "chip_display_offset_m": chip_display_offset_m,
            },
            "models_displayed": list(display_models),
            **(
                {
                    "seed_priority_reliability": (
                        sample.seed.priority_reliability
                    )
                }
                if sample.seed.priority_reliability is not None
                else {}
            ),
            "detections": [
                {
                    "id": item.detection_id,
                    "model": item.model,
                    "label": item.label,
                    "score": item.score,
                    "chip_id": item.chip_id,
                    "appearance": item.appearance,
                }
                for item in sample_detections
            ],
            "accepted_consensus": sum(
                item.accepted_for_segmentation for item in sample_consensus
            ),
            "consensus_grade_counts": consensus_grade_counts,
            "proposal_mask_count": proposal_mask_count,
            "masks_count": len(sample_masks),
            "installation_count": _installation_count(sample_masks),
            "masks": [
                {
                    "id": item.mask_id,
                    "segmenter": item.segmenter,
                    "installation_id": item.installation_id,
                    "area_m2": item.area_m2,
                    "prompt_area_m2": item.prompt_area_m2,
                    "axis_aligned_rectangularity": (
                        item.axis_aligned_rectangularity
                    ),
                    "rotated_rectangularity": item.rotated_rectangularity,
                    "boundary_complexity": item.boundary_complexity,
                    "mask_to_prompt_area_ratio": (
                        item.mask_to_prompt_area_ratio
                    ),
                    "prompt_overlap_fraction": item.prompt_overlap_fraction,
                    "box_like_flag": item.box_like_flag,
                    **(
                        {
                            "seed_priority_distance_m": (
                                item.seed_centroid_distance_m
                            ),
                            "seed_priority_rank": item.result_rank,
                            "seed_priority_first": item.is_primary,
                        }
                        if item.seed_centroid_distance_m is not None
                        else {}
                    ),
                    "raw_mask_path": (
                        path_serializer(item.raw_mask_path)
                        if item.raw_mask_path
                        else None
                    ),
                }
                for item in sample_masks
            ],
        }
        case_dir.mkdir(parents=True, exist_ok=True)
        with (case_dir / "metadata.yaml").open("w", encoding="utf-8") as stream:
            yaml.safe_dump(metadata, stream, sort_keys=False, allow_unicode=True)
        model_counts = {
            model: sum(item.model == model for item in sample_detections)
            for model in display_models
        }
        model_count_label = " | ".join(
            f"{MODEL_LABELS.get(model, model)} {model_counts[model]}"
            for model in display_models
        )
        light_surface_count = sum(
            bool(item.appearance.get("light_surface_flag"))
            for item in sample_detections
        )
        relative_base = f"cases/{sample.sample_id}"
        source_label = (
            f"FID {sample.seed.source_fid}"
            if len(sample.source_seeds) == 1
            else _count_label(
                len(sample.source_seeds),
                "llavor d’origen",
                "llavors d’origen",
            )
        )
        chip_dimension_label = " · ".join(
            f"{html.escape(str(item['chip_id']))}: "
            f"{item['width_m']:g}×{item['height_m']:g} m · "
            f"{item['width_px']}×{item['height_px']} px"
            for item in chip_dimensions
        )
        cases.append(
            {
                "id": sample.sample_id,
                "fid": sample.seed.source_fid,
                "fids": [seed.source_fid for seed in sample.source_seeds],
                "svg": f"{relative_base}/summary.svg",
                "png": f"{relative_base}/summary.png",
                "thumbnail": f"{relative_base}/final.svg",
                "metadata": f"{relative_base}/metadata.yaml",
                "orthophoto": orthophoto_label,
            }
        )
        cards.append(
            f"""
            <article class="case-card">
              <button class="case-thumb" type="button" data-open-case="{case_index}"
                       aria-label="Obri el visor de la mostra {case_index + 1}">
                <span class="thumb-frame">
                  <img loading="lazy" src="{relative_base}/final.svg"
                       alt="Màscares de proposta per confiança de {html.escape(sample.sample_id)}">
                </span>
              </button>
              <div class="card-body">
                <div class="card-actions">
                   <a class="action" href="{relative_base}/summary.svg" target="_blank">Composició completa</a>
                   <a class="action" href="{relative_base}/metadata.yaml">Metadades</a>
                </div>
                <details class="card-details">
                   <summary><span>Mostra {case_index + 1:02d} · {source_label}</span><span>Detalls</span></summary>
                  <div class="details-content">
                    <p class="sample-id">{html.escape(sample.sample_id)}</p>
                    <div class="metrics">
                       <span class="metric">{consensus_grade_counts['green']} alta · {consensus_grade_counts['orange']} mitjana · {consensus_grade_counts['red']} baixa</span>
                       <span class="metric">{_count_label(proposal_mask_count, 'màscara de proposta', 'màscares de proposta')}</span>
                       <span class="metric">{_count_label(_installation_count(sample_masks), 'instal·lació candidata', 'instal·lacions candidates')}</span>
                       <span class="metric">{_chip_coverage_percent(sample):.0f}% de cobertura del context</span>
                    </div>
                     <p class="models">{html.escape(model_count_label)} · {_count_label(len(sample.chips), 'xip', 'xips')} · {_count_label(light_surface_count, 'superfície clara', 'superfícies clares')}</p>
                    <p class="models">{chip_dimension_label}</p>
                  </div>
                </details>
              </div>
            </article>
            """
        )
    case_json = json.dumps(cases, ensure_ascii=False).replace("</", "<\\/")
    empty_state = (
        "<p class=\"empty\">No s’ha seleccionat cap mostra per a la galeria.</p>"
        if not cards
        else ""
    )
    gallery = f"""<!doctype html>
<html lang="ca"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Salabret · Galeria de mostres</title><style>{GALLERY_STYLE}</style></head>
<body><main class="gallery-shell">
  <header class="gallery-header">
    <div><p class="eyebrow">Salabret · inspecció visual</p>
      <h1>Galeria de mostres</h1>
      <p class="intro">Cada fitxa mostra en daurat les màscares natives de proposta. El contorn i l’etiqueta
      indiquen la confiança automàtica. Selecciona una imatge per inspeccionar la composició vectorial completa
      i navegar entre mostres. Ortofoto: {html.escape(orthophoto_label)};
      capa: {html.escape(imagery_layer)}. L’estrela marró de l’índex de xips marca la llavor d’origen.
      La llavor orienta la cerca i no és una referència d’avaluació.</p></div>
    <div class="case-total"><strong>{len(cases)}</strong><span>{'mostra disponible' if len(cases) == 1 else 'mostres disponibles'}</span></div>
  </header>
  <section class="case-grid" aria-label="Mostres analitzades">{''.join(cards)}</section>{empty_state}
</main>
<dialog class="viewer" id="case-viewer" aria-labelledby="viewer-title">
  <div class="viewer-layout">
    <header class="viewer-toolbar">
      <div class="viewer-heading"><strong id="viewer-title">Mostra</strong><span id="viewer-position"></span></div>
      <div class="viewer-controls" aria-label="Controls de zoom">
        <button class="viewer-button" id="zoom-out" type="button" aria-label="Allunya la imatge">−</button>
        <span class="zoom-value" id="zoom-value">100%</span>
        <button class="viewer-button" id="zoom-in" type="button" aria-label="Acosta la imatge">+</button>
        <button class="viewer-button" id="zoom-width" type="button" aria-label="Ajusta la mostra a l’amplada del visor">Amplada</button>
        <button class="viewer-button" id="zoom-fit" type="button" aria-label="Ajusta la mostra completa al visor">Enquadra</button>
      </div>
      <div class="viewer-links">
        <a id="viewer-svg-link" target="_blank">SVG editable</a>
        <a id="viewer-metadata-link">Metadades</a>
        <button class="viewer-button" id="viewer-close" type="button" aria-label="Tanca">×</button>
      </div>
    </header>
    <section class="viewer-stage" id="viewer-stage" aria-live="polite">
      <button class="case-nav previous" type="button" data-case-step="-1" aria-label="Mostra anterior">‹</button>
      <div class="viewer-canvas" id="viewer-canvas"><img class="viewer-image" id="viewer-image" alt=""></div>
      <button class="case-nav next" type="button" data-case-step="1" aria-label="Mostra següent">›</button>
    </section>
  </div>
</dialog>
<script id="case-data" type="application/json">{case_json}</script>
<script>{GALLERY_SCRIPT}</script></body></html>"""
    index_path = qa_dir / "index.html"
    index_path.write_text(gallery, encoding="utf-8")
    return index_path
