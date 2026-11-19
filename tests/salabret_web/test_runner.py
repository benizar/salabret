"""Tests for subprocess-backed web jobs."""

from __future__ import annotations

import sys
import time
from pathlib import Path

from salabret_web.jobs import JobStore
from salabret_web.runner import JobRunner


def _wait_for_terminal(store: JobStore, job_id: str) -> str:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        state = store.get_job(job_id).state
        if state in {"succeeded", "failed", "cancelled"}:
            return state
        time.sleep(0.01)
    raise AssertionError("job did not reach a terminal state")


def test_runner_command_executes_the_saved_project_configuration(
    tmp_path: Path,
) -> None:
    """CLI dispatch cannot diverge from the editable project configuration."""
    store = JobStore(tmp_path / "jobs.sqlite")
    runner = JobRunner(
        store,
        projects_root=tmp_path / "projects",
        logs_dir=tmp_path / "logs",
    )
    job = store.create_job(
        "sample",
        "full",
        "cuda",
        {
            "overwrite": True,
        },
        operators=("first reviewer", "second reviewer"),
    )

    command = runner._command(job)

    assert command[-4:] == [
        "--operator",
        "first reviewer",
        "--operator",
        "second reviewer",
    ]
    assert "--run-id" not in command
    assert "--prompt-profile" not in command
    assert "--count" not in command
    assert "--model" not in command
    assert "--device" not in command
    assert "--overwrite" not in command
    assert "--no-overwrite" not in command


def test_runner_executes_process_and_captures_log(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """A launched process advances the durable job and preserves its output."""
    store = JobStore(tmp_path / "jobs.sqlite")
    runner = JobRunner(
        store,
        projects_root=tmp_path / "projects",
        logs_dir=tmp_path / "logs",
    )
    job = store.create_job(
        "sample",
        "run",
        "cpu",
        {"all_samples": True},
    )
    monkeypatch.setattr(
        runner,
        "_command",
        lambda _job: [sys.executable, "-c", "print('pipeline output')"],
    )

    launched = runner.launch(job)

    assert launched.state == "running"
    assert _wait_for_terminal(store, job.job_id) == "succeeded"
    assert runner.read_log(job.job_id).strip() == "pipeline output"


def test_runner_records_failed_process_and_preserves_log(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """A failed backend process remains failed with its diagnostic log intact."""
    store = JobStore(tmp_path / "jobs.sqlite")
    runner = JobRunner(
        store,
        projects_root=tmp_path / "projects",
        logs_dir=tmp_path / "logs",
    )
    job = store.create_job(
        "sample",
        "run",
        "cpu",
        {"all_samples": True},
    )
    monkeypatch.setattr(
        runner,
        "_command",
        lambda _job: [
            sys.executable,
            "-c",
            "import sys; print('remote service failed'); sys.exit(7)",
        ],
    )

    runner.launch(job)

    assert _wait_for_terminal(store, job.job_id) == "failed"
    failed = store.get_job(job.job_id)
    assert failed.error == "Pipeline process exited with status 7"
    assert runner.read_log(job.job_id).strip() == "remote service failed"


def test_runner_cancels_its_running_process(tmp_path: Path, monkeypatch) -> None:
    """Cancellation only returns after the local worker has stopped writing."""
    store = JobStore(tmp_path / "jobs.sqlite")
    runner = JobRunner(
        store,
        projects_root=tmp_path / "projects",
        logs_dir=tmp_path / "logs",
    )
    job = store.create_job(
        "sample",
        "run",
        "cpu",
        {"all_samples": True},
    )
    monkeypatch.setattr(
        runner,
        "_command",
        lambda _job: [
            sys.executable,
            "-c",
            (
                "import pathlib, signal, sys, time; "
                f"marker = pathlib.Path({str(tmp_path / 'stopped.txt')!r}); "
                "signal.signal(signal.SIGTERM, lambda *_: "
                "(time.sleep(0.1), marker.write_text('stopped'), sys.exit(0))); "
                "print('ready', flush=True); time.sleep(30)"
            ),
        ],
    )
    runner.launch(job)
    deadline = time.monotonic() + 5
    while "ready" not in runner.read_log(job.job_id):
        if time.monotonic() >= deadline:
            raise AssertionError("worker did not become ready")
        time.sleep(0.01)

    cancelled = runner.cancel(job.job_id)

    assert cancelled.state == "cancelled"
    assert _wait_for_terminal(store, job.job_id) == "cancelled"
    assert (tmp_path / "stopped.txt").read_text(encoding="utf-8") == "stopped"
