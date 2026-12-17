"""Subprocess execution for persistent project jobs."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import BinaryIO

from salabret_pipeline.project import REPOSITORY_ROOT
from salabret_pipeline.activity import ProjectActivity

from .jobs import JobRecord, JobStore


class JobRunner:
    """Launch bounded project CLI subprocesses and persist their lifecycle."""

    def __init__(
        self,
        store: JobStore,
        *,
        projects_root: Path,
        logs_dir: Path,
        max_parallel_runs: int = 1,
        cancel_timeout_s: float = 10.0,
    ) -> None:
        self.store = store
        self.projects_root = Path(projects_root).resolve()
        self.logs_dir = Path(logs_dir).resolve()
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.max_parallel_runs = max_parallel_runs
        self.cancel_timeout_s = cancel_timeout_s
        self._processes: dict[str, subprocess.Popen[bytes]] = {}
        self._cancelling: set[str] = set()
        self._lock = threading.RLock()

    def _command(self, job: JobRecord) -> list[str]:
        command = [
            sys.executable,
            "-m",
            "salabret",
            "project",
            "run",
            job.project_slug,
            "--projects-root",
            str(self.projects_root),
        ]
        for operator in job.operators:
            command.extend(["--operator", operator])
        if job.request.get('calada_id', 'inicial') != 'inicial':
            command.extend(['--calada', job.request['calada_id']])
        return command

    def launch(self, job: JobRecord) -> JobRecord:
        """Start one queued job or reject it when worker capacity is full."""
        with self._lock:
            active = sum(process.poll() is None for process in self._processes.values())
            if active >= self.max_parallel_runs:
                raise ValueError("All segmentation workers are busy")
            log_path = self.logs_dir / f"{job.job_id}.log"
            stream = log_path.open("wb")
            try:
                process = subprocess.Popen(
                    self._command(job),
                    cwd=REPOSITORY_ROOT,
                    stdout=stream,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    env={**os.environ, 'SALABRET_JOB_ID': job.job_id, 'SALABRET_JOB_DB': str(self.store.path.resolve())},
                )
            except Exception:
                stream.close()
                raise
            self._processes[job.job_id] = process
            running = self.store.mark_running(job.job_id, process.pid)
            self.store.report(
                job.job_id,
                "pipeline",
                message="Iniciant la preparació de la calada",
            )
            thread = threading.Thread(
                target=self._wait,
                args=(job.job_id, process, stream),
                daemon=True,
                name=f"salabret-job-{job.job_id}",
            )
            thread.start()
            return running

    def _wait(
        self,
        job_id: str,
        process: subprocess.Popen[bytes],
        stream: BinaryIO,
    ) -> None:
        return_code = process.wait()
        stream.close()
        with self._lock:
            self._processes.pop(job_id, None)
            cancelling = job_id in self._cancelling
        if cancelling:
            return
        try:
            current = self.store.get_job(job_id)
            if current.state == "cancelled":
                return
            self.store.finish(
                job_id,
                "succeeded" if return_code == 0 else "failed",
                error=(
                    None
                    if return_code == 0
                    else f"Pipeline process exited with status {return_code}"
                ),
            )
            if sid := current.request.get('session_id'):
                actor = ' · '.join(current.operators)
                ProjectActivity(self.projects_root / current.project_slug).record(
                    {'id':sid,'actor':actor}, 'run', 'finished' if return_code == 0 else 'failed',
                    calada=current.request.get('calada_id','inicial'),ref=job_id)
        except (KeyError, ValueError):
            return

    def cancel(self, job_id: str) -> JobRecord:
        """Cancel a queued job or wait until its local process group stops."""
        current = self.store.get_job(job_id)
        with self._lock:
            process = self._processes.get(job_id)
            if process is not None and process.poll() is None:
                self._cancelling.add(job_id)
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            else:
                return self.store.finish(job_id, "cancelled")
        try:
            process.wait(timeout=self.cancel_timeout_s)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
        finally:
            with self._lock:
                self._processes.pop(job_id, None)
                self._cancelling.discard(job_id)
                current = self.store.get_job(job_id)
                if current.state not in {"succeeded", "failed", "cancelled"}:
                    current = self.store.finish(job_id, "cancelled")
        return current

    def read_log(self, job_id: str, *, limit: int = 50_000) -> str:
        """Read the bounded tail of one known job log."""
        self.store.get_job(job_id)
        path = self.logs_dir / f"{job_id}.log"
        if not path.is_file():
            return ""
        with path.open("rb") as stream:
            size = path.stat().st_size
            stream.seek(max(0, size - limit))
            return stream.read().decode("utf-8", errors="replace")
