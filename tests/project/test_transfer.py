"""Project transport must preserve state without depending on the old machine."""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import stat
from typing import Any
import zipfile

from click.testing import CliRunner
import pytest
import yaml
from shapely.geometry import box

import salabret_pipeline.project as project_module
from salabret_pipeline.project import ProjectContext, initialize_project
from salabret_pipeline.transfer import MANIFEST, export_project, import_project
from salabret_review import GeoPackageReviewRepository, ImportItem, ReviewService
from salabret_review.review_workflow import DISTRIBUTED_REVIEW_POLICY, GENEROUS_REVIEW_POLICY
from salabret_web.analysis import workspace_statistics
from scripts.cli import cli


@pytest.fixture
def transport_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProjectContext:
    """Build a tiny project with external data and shared model/imagery caches."""
    repository = tmp_path / "old-machine"
    monkeypatch.setattr(project_module, "REPOSITORY_ROOT", repository)
    context = initialize_project("trees", projects_root=repository / "projects")
    vectors = repository / "res" / "seeds.geojson"
    vectors.parent.mkdir()
    vectors.write_text('{"type":"FeatureCollection","features":[]}', encoding="utf-8")
    imagery = repository / "sandbox" / "imagery-cache"
    imagery.mkdir(parents=True)
    (imagery / "tile.tif").write_bytes(b"cached imagery")
    models = repository / "sandbox" / "models"
    models.mkdir(parents=True)
    (models / "weights.bin").write_bytes(b"model weights")
    (models / "snapshot.bin").symlink_to("weights.bin")
    context = context.with_overrides({
        "pipeline": {
            "source": {"path": "repository://res/seeds.geojson"},
            "imagery": {"sources": [{
                "type": "mgrs_1k_wms", "name": "imagery",
                "cache_root": "repository://sandbox/imagery-cache",
            }]},
        },
    })
    context.layout.config_path.write_text(yaml.safe_dump(context.config), encoding="utf-8")
    (context.layout.cache_dir / "prepared.bin").write_bytes(b"prepared crop")
    context.layout.dist_dir.mkdir(exist_ok=True)
    (context.layout.dist_dir / "run.yaml").write_text(yaml.safe_dump({
        "run": {"project_config_sha256": context.config_sha256,
                "operators": ["operator"], "completed_at": "2026-11-20"},
    }), encoding="utf-8")
    trial = context.layout.test_runs_dir / "trial"
    trial.mkdir(parents=True)
    (trial / "masks.geojson").write_text("test results", encoding="utf-8")
    return context


def test_round_trip_after_removing_the_old_machine(
    transport_project: ProjectContext, tmp_path: Path,
) -> None:
    """Vectors, imagery, weights, tests, WAL decisions and run identity survive."""
    context = transport_project
    original_config = context.layout.config_path.read_bytes()
    database = context.layout.dist_dir / "review.gpkg"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("CREATE TABLE decisions (reviewer TEXT, decision TEXT)")
        connection.execute("INSERT INTO decisions VALUES ('Ada', 'exclude')")
        connection.commit()
        assert Path(f"{database}-wal").is_file()
        archive = export_project(context, tmp_path / "trees.zip")
    assert context.layout.config_path.read_bytes() == original_config
    shutil.rmtree(tmp_path / "old-machine")

    restored = import_project(archive, tmp_path / "new-machine" / "projects")

    pipeline = restored.pipeline_config
    assert restored.resolve_input_path(pipeline["source"]["path"]).is_file()
    cache = restored.resolve_path(pipeline["imagery"]["sources"][0]["cache_root"])
    assert (cache / "tile.tif").read_bytes() == b"cached imagery"
    models = restored.configured_path("model_cache_dir")
    assert (models / "snapshot.bin").read_bytes() == b"model weights"
    assert not (models / "snapshot.bin").is_symlink()
    assert (restored.layout.cache_dir / "prepared.bin").read_bytes() == b"prepared crop"
    assert (restored.layout.test_runs_dir / "trial" / "masks.geojson").is_file()
    assert restored.layout.test_config_path.is_file()
    with closing(sqlite3.connect(restored.layout.dist_dir / "review.gpkg")) as connection:
        assert connection.execute("SELECT * FROM decisions").fetchall() == [("Ada", "exclude")]
    manifest = yaml.safe_load((restored.layout.dist_dir / "run.yaml").read_text())
    assert manifest["run"]["project_config_sha256"] == restored.config_sha256
    assert manifest["run"]["transfer_original_config_sha256"] == context.config_sha256
    assert manifest["run"]["operators"] == ["operator"]


def test_conflicts_never_replace_existing_state(
    transport_project: ProjectContext, tmp_path: Path,
) -> None:
    """Repeated exports/imports fail while keeping existing files unchanged."""
    archive = export_project(transport_project, tmp_path / "trees.zip")
    before = archive.read_bytes()
    with pytest.raises(FileExistsError):
        export_project(transport_project, archive)
    assert archive.read_bytes() == before
    with pytest.raises(FileExistsError):
        import_project(archive, transport_project.layout.projects_root)
    assert transport_project.layout.config_path.is_file()


@pytest.mark.parametrize("policy", [DISTRIBUTED_REVIEW_POLICY, GENEROUS_REVIEW_POLICY])
def test_assigned_review_keeps_queues_and_decisions_after_transfer(
    transport_project: ProjectContext, tmp_path: Path, policy: str,
) -> None:
    """A portable project can resume the same strategy on another installation."""
    path = transport_project.layout.dist_dir / "review.gpkg"
    service = ReviewService(GeoPackageReviewRepository(path))
    collection = service.create_collection("Captures", working_crs="EPSG:25831")
    service.import_items(collection.collection_id, [
        ImportItem("first", box(350000, 4550000, 350005, 4550005)),
        ImportItem("second", box(350010, 4550000, 350015, 4550005)),
    ], source_crs=collection.working_crs)
    ada, bernat = [service.create_reviewer(name, enroll=False) for name in ("Ada", "Bernat")]
    generous = policy == GENEROUS_REVIEW_POLICY
    if generous:
        service.import_items(collection.collection_id, [
            ImportItem("third", box(350020, 4550000, 350025, 4550005)),
            ImportItem("existing", box(350030, 4550000, 350035, 4550005)),
        ], source_crs=collection.working_crs)
        service.accept(collection.collection_id, "existing", expected_version=1)
    service.configure_review_workflow(
        collection.collection_id, [ada.reviewer_id, bernat.reviewer_id],
        policy=policy, batch_size=1 if generous else None,
    )
    if generous:
        for reviewer in (ada, bernat):
            assert service.claim_review_batch(collection.collection_id, reviewer.reviewer_id)["claimed"] == 1
    service.submit_reviews(
        collection.collection_id, ada.reviewer_id, [{"item_id": "first", "assignment_version": 1}],
        decision="include",
    )
    service.submit_reviews(
        collection.collection_id, bernat.reviewer_id, [{"item_id": "second", "assignment_version": 1}],
        decision="uncertain", category="general",
    )

    archive = export_project(transport_project, tmp_path / "trees.zip")
    restored = import_project(archive, tmp_path / "restored" / "projects")
    reopened = GeoPackageReviewRepository(restored.layout.dist_dir / "review.gpkg")
    assert reopened.get_collection(collection.collection_id).review_policy == policy
    first, = reopened.reviewer_queue(collection.collection_id, ada.reviewer_id)
    second, = reopened.reviewer_queue(collection.collection_id, bernat.reviewer_id)
    assert (first[0].item_id, first[0].version, first[1]["own_decision"]) == ("first", 2, "include")
    assert (second[0].item_id, second[1]["state"], second[1]["assignment_version"]) == ("second", "doubt", 2)
    assert reopened.final_review_authors(collection.collection_id) == {"first": ["Ada"]}
    workflow = workspace_statistics(reopened.path)["review_workflow"]
    states = {"awaiting_follow_up": 1, "finalized_assigned": 1}
    if generous:
        states.update(unclaimed=1, finalized_before_pool=1)
        assert reopened.review_pool(collection.collection_id) == (1, {ada.reviewer_id, bernat.reviewer_id}, 1)
        assert reopened.claim_review_batch(collection.collection_id, bernat.reviewer_id) == ["third"]
    assert workflow["item_states"] == states
    assert workflow["outcomes"]["resolutions"] == {"assigned": 1}


def test_import_checks_space_for_unpacked_files(transport_project: ProjectContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A ZIP that fits the transfer limit may still be too large for the destination."""
    archive = export_project(transport_project, tmp_path/'trees.salabret')
    destination = tmp_path/'restored'
    usage = shutil.disk_usage(tmp_path)._replace(free=1)
    monkeypatch.setattr(shutil, 'disk_usage', lambda _: usage)
    with pytest.raises(ValueError, match='Espai lliure'):
        import_project(archive,destination)
    assert not list(destination.iterdir())


def _alter_archive(source: Path, target: Path, change: Any) -> None:
    with zipfile.ZipFile(source) as archive:
        contents = {name: archive.read(name) for name in archive.namelist()}
    change(contents)
    with zipfile.ZipFile(target, "w") as archive:
        for name, data in contents.items():
            archive.writestr(name, data)


@pytest.mark.parametrize("damage", ["checksum", "traversal", "symlink", "absolute-input"])
def test_unsafe_or_corrupt_archives_leave_no_project(
    transport_project: ProjectContext, tmp_path: Path, damage: str,
) -> None:
    """Integrity, path boundaries and file types are checked before restoration."""
    archive = export_project(transport_project, tmp_path / "trees.zip")
    damaged = tmp_path / "damaged.zip"

    def alter(contents: dict[str, bytes]) -> None:
        manifest = json.loads(contents[MANIFEST])
        if damage == "checksum":
            contents["project/README.md"] = b"corrupted"
        elif damage == "traversal":
            contents["project/../escaped"] = b"escape"
            manifest["files"]["../escaped"] = {
                "size": 6, "sha256": hashlib.sha256(b"escape").hexdigest(),
            }
        elif damage == "symlink":
            info = zipfile.ZipInfo("project/link")
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            contents[info] = b"/etc/passwd"
            manifest["files"]["link"] = {
                "size": 11, "sha256": hashlib.sha256(b"/etc/passwd").hexdigest(),
            }
        else:
            config = yaml.safe_load(contents["project/project.yaml"])
            config["pipeline"]["source"]["path"] = "/etc/passwd"
            data = yaml.safe_dump(config).encode()
            contents["project/project.yaml"] = data
            manifest["files"]["project.yaml"] = {
                "size": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            }
        contents[MANIFEST] = json.dumps(manifest).encode()

    _alter_archive(archive, damaged, alter)
    root = tmp_path / "new-machine"
    with pytest.raises(ValueError):
        import_project(damaged, root)
    assert list(root.iterdir()) == []
    assert not (root / "escaped").exists()


def test_limits_and_web_input_boundaries(
    transport_project: ProjectContext, tmp_path: Path,
) -> None:
    """Web export cannot read unapproved external datasets; imports have limits."""
    archive = export_project(transport_project, tmp_path / "trees.zip")
    with pytest.raises(ValueError, match="size limit"):
        import_project(archive, tmp_path / "new-machine", max_bytes=100)
    with pytest.raises(ValueError, match="input_roots"):
        export_project(transport_project, tmp_path / "blocked.zip", allowed_input_roots=())
    assert not (tmp_path / "blocked.zip").exists()


def test_test_overrides_and_shapefile_sidecars_are_localized(
    transport_project: ProjectContext, tmp_path: Path,
) -> None:
    """Test-only dependencies and all shapefile components travel together."""
    shape = tmp_path / "input" / "trees.shp"
    shape.parent.mkdir()
    for suffix in (".shp", ".shx", ".dbf", ".prj"):
        shape.with_suffix(suffix).write_bytes(suffix.encode())
    test = transport_project.layout.test_config_path
    test.write_text(yaml.safe_dump({
        "overrides": {"pipeline": {"source": {"path": str(shape)}}},
    }), encoding="utf-8")
    archive = export_project(transport_project, tmp_path / "trees.zip")
    restored = import_project(archive, tmp_path / "new-machine")
    config = yaml.safe_load(restored.layout.test_config_path.read_text())
    path = restored.resolve_path(config["overrides"]["pipeline"]["source"]["path"])
    for suffix in (".shp", ".shx", ".dbf", ".prj"):
        assert path.with_suffix(suffix).read_bytes() == suffix.encode()


def test_export_rejects_links_outside_project(
    transport_project: ProjectContext, tmp_path: Path,
) -> None:
    """Unconfigured file links cannot disclose files outside the project."""
    (transport_project.root / "escape").symlink_to(tmp_path / "old-machine" / "res")
    with pytest.raises(ValueError, match="escapes"):
        export_project(transport_project, tmp_path / "trees.zip")
    assert not (tmp_path / "trees.zip").exists()


def test_cli_exports_and_imports_complete_project(
    transport_project: ProjectContext, tmp_path: Path,
) -> None:
    """The CLI uses the same transport contract as the web application."""
    runner = CliRunner()
    archive = tmp_path / "trees.zip"
    result = runner.invoke(cli, [
        "project", "export", "trees", "--projects-root",
        str(transport_project.layout.projects_root), "--output", str(archive),
    ])
    assert result.exit_code == 0, result.output
    result = runner.invoke(cli, [
        "project", "import", str(archive), "--projects-root", str(tmp_path / "restored"),
    ])
    assert result.exit_code == 0, result.output
    assert (tmp_path / "restored" / "trees" / "project.yaml").is_file()
