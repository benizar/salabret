"""Tests for the durable web control-plane job store."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import FrozenInstanceError
from datetime import datetime
from pathlib import Path
from uuid import UUID

import pytest

from salabret_web.jobs import JobRecord, JobStore, ProgressEvent


def _new_job(store: JobStore, *, project: str = "vila-seca") -> JobRecord:
    """Create the standard queued test job."""
    return store.create_job(
        project,
        "full",
        "cpu",
        {
            "project_slug": project,
            "run_id": "full",
            "device": "cpu",
            "selection": {"limit": 5},
        },
        operators=("test-user", "second-user"),
    )


def test_initialization_creates_wal_store_and_immutable_request(
    tmp_path: Path,
) -> None:
    """Initialization is repeatable and requests remain durable snapshots."""
    path = tmp_path / "nested" / "jobs.sqlite3"
    store = JobStore(path)
    request = {"project": "alpha", "options": {"limit": 3}}
    job = store.create_job("alpha", "run-1", "cpu", request)
    request["options"]["limit"] = 99

    UUID(job.job_id)
    assert job.state == "queued"
    assert job.stage == "queued"
    assert job.request == {
        "operators": [],
        "options": {"limit": 3},
        "project": "alpha",
    }
    assert job.started_at is None
    assert job.finished_at is None
    assert job.worker_pid is None
    assert isinstance(job, JobRecord)
    assert isinstance(store.list_events(job.job_id)[0], ProgressEvent)
    assert store.list_events(job.job_id)[0].sequence == 1
    assert "path" not in job.as_dict()
    assert "path" not in store.list_events(job.job_id)[0].as_dict()
    json.dumps(job.as_dict())

    with pytest.raises(FrozenInstanceError):
        job.state = "running"  # type: ignore[misc]

    with sqlite3.connect(path) as connection:
        journal_mode = connection.execute("PRAGMA journal_mode").fetchone()[0]
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            connection.execute(
                "UPDATE jobs SET request_json = '{}' WHERE job_id = ?",
                (job.job_id,),
            )

    assert journal_mode == "wal"
    assert {"jobs", "job_events"}.issubset(tables)
    JobStore(path)


def test_legacy_operator_column_migrates_without_rewriting_old_requests(
    tmp_path: Path,
) -> None:
    """Existing scalar job rows decode canonically and new rows use JSON lists."""
    path = tmp_path / "legacy-jobs.sqlite3"
    with sqlite3.connect(path) as connection:
        connection.execute(
            """
            CREATE TABLE jobs (
                job_id TEXT PRIMARY KEY,
                project_slug TEXT NOT NULL,
                run_id TEXT NOT NULL,
                operator TEXT,
                device TEXT NOT NULL,
                request_json TEXT NOT NULL,
                state TEXT NOT NULL,
                stage TEXT NOT NULL,
                completed INTEGER,
                total INTEGER,
                message TEXT,
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                worker_pid INTEGER,
                error TEXT
            )
            """
        )
        connection.execute(
            """
            INSERT INTO jobs (
                job_id, project_slug, run_id, operator, device, request_json,
                state, stage, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "legacy-job",
                "legacy-project",
                "legacy-run",
                " legacy operator ",
                "cpu",
                json.dumps({"operator": "legacy operator", "run_id": "legacy-run"}),
                "cancelled",
                "queued",
                "2026-08-30T00:00:00+00:00",
            ),
        )

    store = JobStore(path)
    legacy = store.get_job("legacy-job")
    fresh = store.create_job(
        "fresh-project",
        "fresh-run",
        "cpu",
        {"operator": "must-not-be-written"},
        operators=("one", "two"),
    )

    assert legacy.operators == ("legacy operator",)
    assert legacy.request == {
        "operators": ["legacy operator"],
        "run_id": "legacy-run",
    }
    assert legacy.as_dict()["operators"] == ["legacy operator"]
    assert "operator" not in legacy.as_dict()
    assert fresh.operators == ("one", "two")
    assert fresh.request == {"operators": ["one", "two"]}
    with sqlite3.connect(path) as connection:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(jobs)")
        }
        fresh_row = connection.execute(
            "SELECT operator, operators_json FROM jobs WHERE job_id = ?",
            (fresh.job_id,),
        ).fetchone()
    assert "operators_json" in columns
    assert fresh_row == (None, '["one", "two"]')


def test_jobs_persist_across_instances_and_filter_by_project(
    tmp_path: Path,
) -> None:
    """Independent store instances see the same jobs and project filter."""
    path = tmp_path / "jobs.sqlite3"
    first_store = JobStore(path)
    alpha_first = _new_job(first_store, project="alpha")
    alpha_first = first_store.finish(alpha_first.job_id, "cancelled")
    alpha_second = first_store.create_job(
        "alpha", "second", "cuda", {"run_id": "second"}
    )
    beta = _new_job(first_store, project="beta")

    second_store = JobStore(path)

    assert second_store.get_job(alpha_first.job_id) == alpha_first
    assert {job.job_id for job in second_store.list_jobs()} == {
        alpha_first.job_id,
        alpha_second.job_id,
        beta.job_id,
    }
    assert {job.job_id for job in second_store.list_jobs("alpha")} == {
        alpha_first.job_id,
        alpha_second.job_id,
    }
    assert second_store.list_jobs("missing") == []


def test_project_allows_only_one_active_execution(tmp_path: Path) -> None:
    """Queued and running work excludes another execution for that project."""
    store = JobStore(tmp_path / "jobs.sqlite3")
    first = _new_job(store, project="alpha")

    assert store.has_active_job("alpha") is True
    with pytest.raises(ValueError, match="already has an active execution"):
        _new_job(store, project="alpha")

    store.finish(first.job_id, "cancelled")
    assert store.has_active_job("alpha") is False
    assert _new_job(store, project="alpha").state == "queued"


def test_transitions_set_timestamps_and_append_ordered_events(
    tmp_path: Path,
) -> None:
    """State and progress transitions persist matching timestamps and order."""
    store = JobStore(tmp_path / "jobs.sqlite3")
    created = _new_job(store)
    running = store.mark_running(created.job_id, 4321)
    store.report(
        created.job_id,
        "detection",
        completed=2,
        total=5,
        message="Detecting roofs",
    )
    reported = store.report(
        created.job_id,
        "export",
        completed=5,
        total=5,
        message="Writing outputs",
    )
    finished = store.finish(created.job_id, "succeeded")
    events = store.list_events(created.job_id)

    assert running.started_at is not None
    assert running.worker_pid == 4321
    assert reported.stage == "export"
    assert finished.state == "succeeded"
    assert finished.stage == "export"
    assert finished.finished_at is not None
    assert finished.completed == 5
    assert [event.sequence for event in events] == [1, 2, 3, 4, 5]
    assert [event.state for event in events] == [
        "queued",
        "running",
        "running",
        "running",
        "succeeded",
    ]
    assert [event.stage for event in events] == [
        "queued",
        "queued",
        "detection",
        "export",
        "export",
    ]
    assert events[1].created_at == running.started_at
    assert events[-1].created_at == finished.finished_at
    assert datetime.fromisoformat(created.created_at) <= datetime.fromisoformat(
        running.started_at
    )
    assert datetime.fromisoformat(running.started_at) <= datetime.fromisoformat(
        finished.finished_at
    )


def test_unknown_jobs_and_invalid_transitions_are_rejected(
    tmp_path: Path,
) -> None:
    """Missing IDs and transitions outside the lifecycle fail explicitly."""
    store = JobStore(tmp_path / "jobs.sqlite3")

    with pytest.raises(KeyError):
        store.get_job("missing")
    with pytest.raises(KeyError):
        store.mark_running("missing", 10)
    with pytest.raises(KeyError):
        store.report("missing", "stage")
    with pytest.raises(KeyError):
        store.finish("missing", "succeeded")
    with pytest.raises(KeyError):
        store.list_events("missing")

    queued = _new_job(store)
    with pytest.raises(ValueError):
        store.report(queued.job_id, "detection")
    with pytest.raises(ValueError):
        store.finish(queued.job_id, "succeeded")
    with pytest.raises(ValueError):
        store.finish(queued.job_id, "running")

    store.mark_running(queued.job_id, 10)
    with pytest.raises(ValueError):
        store.mark_running(queued.job_id, 11)
    store.finish(queued.job_id, "cancelled")
    with pytest.raises(ValueError):
        store.report(queued.job_id, "late")
    with pytest.raises(ValueError):
        store.finish(queued.job_id, "failed")

    cancelled = _new_job(store)
    result = store.finish(cancelled.job_id, "cancelled")
    assert result.started_at is None
    assert result.finished_at is not None


def test_failed_job_retains_error_and_last_progress(tmp_path: Path) -> None:
    """Failure details are available on both the job and terminal event."""
    store = JobStore(tmp_path / "jobs.sqlite3")
    job = _new_job(store)
    store.mark_running(job.job_id, 15)
    store.report(job.job_id, "segmentation", 3, 8, "Segmenting")

    failed = store.finish(job.job_id, "failed", error="model process exited 2")
    terminal = store.list_events(job.job_id)[-1]

    assert failed.state == "failed"
    assert failed.stage == "segmentation"
    assert failed.completed == 3
    assert failed.total == 8
    assert failed.message == "Segmenting"
    assert failed.error == "model process exited 2"
    assert terminal.state == "failed"
    assert terminal.error == failed.error
    assert failed.as_dict()["error"] == failed.error


def test_multiple_store_instances_allocate_monotonic_event_sequences(
    tmp_path: Path,
) -> None:
    """Interleaved writers share one gap-free per-job event sequence."""
    path = tmp_path / "jobs.sqlite3"
    stores = [JobStore(path) for _ in range(3)]
    job = _new_job(stores[0])
    stores[1].mark_running(job.job_id, 99)

    for completed in range(1, 13):
        stores[completed % len(stores)].report(
            job.job_id,
            "processing",
            completed=completed,
            total=12,
        )

    stores[2].finish(job.job_id, "succeeded")
    events = stores[0].list_events(job.job_id)

    assert [event.sequence for event in events] == list(
        range(1, len(events) + 1)
    )
    assert [event.completed for event in events[2:-1]] == list(range(1, 13))
