"""Durable SQLite persistence for control-plane jobs and progress events."""

from __future__ import annotations

import copy
import json
import sqlite3
from collections.abc import Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping
from uuid import uuid4

from salabret_pipeline.project import normalize_operators


_BUSY_TIMEOUT_MS = 30_000
_TERMINAL_STATES = frozenset({"succeeded", "failed", "cancelled"})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


@dataclass(frozen=True)
class JobRecord:
    """An immutable snapshot of one persisted launch job."""

    job_id: str
    project_slug: str
    run_id: str
    operators: tuple[str, ...]
    device: str
    request: dict[str, Any]
    state: str
    stage: str
    completed: int | None
    total: int | None
    message: str | None
    created_at: str
    started_at: str | None
    finished_at: str | None
    worker_pid: int | None
    error: str | None

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible job representation without store details."""
        return {
            "job_id": self.job_id,
            "project_slug": self.project_slug,
            "run_id": self.run_id,
            "operators": list(self.operators),
            "device": self.device,
            "request": copy.deepcopy(self.request),
            "state": self.state,
            "stage": self.stage,
            "completed": self.completed,
            "total": self.total,
            "message": self.message,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "worker_pid": self.worker_pid,
            "error": self.error,
        }


@dataclass(frozen=True)
class ProgressEvent:
    """An immutable, ordered snapshot of a job state or progress change."""

    job_id: str
    sequence: int
    state: str
    stage: str
    completed: int | None
    total: int | None
    message: str | None
    worker_pid: int | None
    error: str | None
    created_at: str

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible event representation."""
        return {
            "job_id": self.job_id,
            "sequence": self.sequence,
            "state": self.state,
            "stage": self.stage,
            "completed": self.completed,
            "total": self.total,
            "message": self.message,
            "worker_pid": self.worker_pid,
            "error": self.error,
            "created_at": self.created_at,
        }


class JobStore:
    """Persist jobs and their ordered transition events in one SQLite file."""

    def __init__(self, path: Path) -> None:
        """Open or initialize the store at ``path``."""
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    @contextmanager
    def _connection(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(
            self.path,
            timeout=_BUSY_TIMEOUT_MS / 1000,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
        if write:
            connection.execute("BEGIN IMMEDIATE")
        try:
            yield connection
            if write:
                connection.commit()
        except Exception:
            if write:
                connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize(self) -> None:
        connection = sqlite3.connect(
            self.path,
            timeout=_BUSY_TIMEOUT_MS / 1000,
            isolation_level=None,
        )
        try:
            connection.execute(f"PRAGMA busy_timeout = {_BUSY_TIMEOUT_MS}")
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("BEGIN IMMEDIATE")
            connection.execute('''CREATE TABLE IF NOT EXISTS analysed_workspaces (
                workspace_id TEXT PRIMARY KEY, revision TEXT NOT NULL)''')
            connection.execute('''CREATE TABLE IF NOT EXISTS package_authors (
                project_slug TEXT NOT NULL, name TEXT NOT NULL, PRIMARY KEY(project_slug, name))''')
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY,
                    project_slug TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    operators_json TEXT NOT NULL DEFAULT '[]',
                    device TEXT NOT NULL,
                    request_json TEXT NOT NULL,
                    state TEXT NOT NULL CHECK (
                        state IN (
                            'queued', 'running', 'succeeded', 'failed',
                            'cancelled'
                        )
                    ),
                    stage TEXT NOT NULL,
                    completed INTEGER CHECK (
                        completed IS NULL OR completed >= 0
                    ),
                    total INTEGER CHECK (total IS NULL OR total >= 0),
                    message TEXT,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    worker_pid INTEGER,
                    error TEXT,
                    CHECK (
                        completed IS NULL OR total IS NULL OR completed <= total
                    )
                )
                """
            )
            columns = {
                str(row[1])
                for row in connection.execute("PRAGMA table_info(jobs)")
            }
            if "operators_json" not in columns:
                connection.execute("ALTER TABLE jobs ADD COLUMN operators_json TEXT")
                legacy_rows = connection.execute(
                    "SELECT job_id, operator FROM jobs"
                ).fetchall()
                for job_id, legacy_operator in legacy_rows:
                    operator = str(legacy_operator or "").strip()
                    connection.execute(
                        "UPDATE jobs SET operators_json = ? WHERE job_id = ?",
                        (json.dumps([operator] if operator else []), job_id),
                    )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS job_events (
                    job_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL CHECK (sequence >= 1),
                    state TEXT NOT NULL CHECK (
                        state IN (
                            'queued', 'running', 'succeeded', 'failed',
                            'cancelled'
                        )
                    ),
                    stage TEXT NOT NULL,
                    completed INTEGER,
                    total INTEGER,
                    message TEXT,
                    worker_pid INTEGER,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (job_id, sequence),
                    FOREIGN KEY (job_id) REFERENCES jobs(job_id) ON DELETE CASCADE
                )
                """
            )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS jobs_project_created_idx
                ON jobs(project_slug, created_at DESC)
                """
            )
            connection.execute(
                """
                CREATE TRIGGER IF NOT EXISTS jobs_request_immutable
                BEFORE UPDATE OF request_json ON jobs
                WHEN NEW.request_json IS NOT OLD.request_json
                BEGIN
                    SELECT RAISE(ABORT, 'job request is immutable');
                END
                """
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _job_from_row(row: sqlite3.Row) -> JobRecord:
        request = json.loads(str(row["request_json"]))
        if not isinstance(request, dict):
            raise ValueError("Persisted job request must be a JSON object")
        keys = set(row.keys())
        raw_operators: object = None
        if "operators_json" in keys and row["operators_json"] is not None:
            try:
                raw_operators = json.loads(str(row["operators_json"]))
            except json.JSONDecodeError as error:
                raise ValueError("Persisted job operators must be valid JSON") from error
        if raw_operators is None and "operator" in keys:
            legacy_operator = str(row["operator"] or "").strip()
            raw_operators = [legacy_operator] if legacy_operator else []
        if not isinstance(raw_operators, list):
            raise ValueError("Persisted job operators must be a JSON list")
        operators = normalize_operators(raw_operators)
        request.pop("operator", None)
        request["operators"] = list(operators)
        return JobRecord(
            job_id=str(row["job_id"]),
            project_slug=str(row["project_slug"]),
            run_id=str(row["run_id"]),
            operators=operators,
            device=str(row["device"]),
            request=request,
            state=str(row["state"]),
            stage=str(row["stage"]),
            completed=(
                int(row["completed"]) if row["completed"] is not None else None
            ),
            total=int(row["total"]) if row["total"] is not None else None,
            message=(
                str(row["message"]) if row["message"] is not None else None
            ),
            created_at=str(row["created_at"]),
            started_at=(
                str(row["started_at"])
                if row["started_at"] is not None
                else None
            ),
            finished_at=(
                str(row["finished_at"])
                if row["finished_at"] is not None
                else None
            ),
            worker_pid=(
                int(row["worker_pid"])
                if row["worker_pid"] is not None
                else None
            ),
            error=str(row["error"]) if row["error"] is not None else None,
        )

    @staticmethod
    def _event_from_row(row: sqlite3.Row) -> ProgressEvent:
        return ProgressEvent(
            job_id=str(row["job_id"]),
            sequence=int(row["sequence"]),
            state=str(row["state"]),
            stage=str(row["stage"]),
            completed=(
                int(row["completed"]) if row["completed"] is not None else None
            ),
            total=int(row["total"]) if row["total"] is not None else None,
            message=(
                str(row["message"]) if row["message"] is not None else None
            ),
            worker_pid=(
                int(row["worker_pid"])
                if row["worker_pid"] is not None
                else None
            ),
            error=str(row["error"]) if row["error"] is not None else None,
            created_at=str(row["created_at"]),
        )

    def _require_job(
        self,
        connection: sqlite3.Connection,
        job_id: str,
    ) -> JobRecord:
        row = connection.execute(
            "SELECT * FROM jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"Unknown job: {job_id}")
        return self._job_from_row(row)

    def _append_event(
        self,
        connection: sqlite3.Connection,
        job: JobRecord,
        created_at: str,
    ) -> ProgressEvent:
        sequence = int(
            connection.execute(
                """
                SELECT COALESCE(MAX(sequence), 0) + 1
                FROM job_events
                WHERE job_id = ?
                """,
                (job.job_id,),
            ).fetchone()[0]
        )
        connection.execute(
            """
            INSERT INTO job_events (
                job_id, sequence, state, stage, completed, total, message,
                worker_pid, error, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job.job_id,
                sequence,
                job.state,
                job.stage,
                job.completed,
                job.total,
                job.message,
                job.worker_pid,
                job.error,
                created_at,
            ),
        )
        return ProgressEvent(
            job_id=job.job_id,
            sequence=sequence,
            state=job.state,
            stage=job.stage,
            completed=job.completed,
            total=job.total,
            message=job.message,
            worker_pid=job.worker_pid,
            error=job.error,
            created_at=created_at,
        )

    def create_job(
        self,
        project_slug: str,
        run_id: str,
        device: str,
        request: Mapping[str, Any],
        operators: Sequence[str] = (),
    ) -> JobRecord:
        """Create a queued job and its initial event."""
        canonical_operators = normalize_operators(tuple(operators))
        canonical_request = dict(request)
        canonical_request.pop("operator", None)
        canonical_request["operators"] = list(canonical_operators)
        request_json = json.dumps(
            canonical_request,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        job_id = str(uuid4())
        with self._connection(write=True) as connection:
            active = connection.execute(
                """
                SELECT job_id FROM jobs
                WHERE project_slug = ? AND state IN ('queued', 'running')
                LIMIT 1
                """,
                (project_slug,),
            ).fetchone()
            if active is not None:
                raise ValueError(
                    f"Project {project_slug} already has an active execution"
                )
            created_at = _now()
            connection.execute(
                """
                INSERT INTO jobs (
                    job_id, project_slug, run_id, operators_json, device,
                    request_json, state, stage, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'queued', 'queued', ?)
                """,
                (
                    job_id,
                    project_slug,
                    run_id,
                    json.dumps(list(canonical_operators)),
                    device,
                    request_json,
                    created_at,
                ),
            )
            job = self._require_job(connection, job_id)
            self._append_event(connection, job, created_at)
        return job

    def list_jobs(self, project_slug: str | None = None) -> list[JobRecord]:
        """List jobs, optionally restricted to one project."""
        with self._connection() as connection:
            if project_slug is None:
                rows = connection.execute(
                    "SELECT * FROM jobs ORDER BY created_at DESC, job_id DESC"
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT * FROM jobs
                    WHERE project_slug = ?
                    ORDER BY created_at DESC, job_id DESC
                    """,
                    (project_slug,),
                ).fetchall()
        return [self._job_from_row(row) for row in rows]

    def has_active_job(self, project_slug: str) -> bool:
        """Return whether a project currently has a queued or running job."""
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM jobs
                WHERE project_slug = ? AND state IN ('queued', 'running')
                LIMIT 1
                """,
                (project_slug,),
            ).fetchone()
        return row is not None

    def remember_package_author(self, slug: str, name: str) -> None:
        """Index a published package's author without reopening large ZIP files."""
        with self._connection(write=True) as db:
            db.execute('INSERT OR IGNORE INTO package_authors VALUES (?, ?)', (slug, name))

    def package_authors(self) -> list[tuple[str, str]]:
        """Return known names from successful local package exports."""
        with self._connection() as db:
            return [(row[0], row[1]) for row in db.execute('SELECT project_slug, name FROM package_authors')]

    def forget_package_authors(self, slug: str) -> None:
        """A later project reusing a deleted draft's slug has its own participants."""
        with self._connection(write=True) as db:
            db.execute('DELETE FROM package_authors WHERE project_slug=?', (slug,))

    def analysis_current(self, workspace_id: str, revision: str) -> bool:
        """Whether analysis was calculated for this exact review revision."""
        with self._connection() as db:
            return db.execute('SELECT 1 FROM analysed_workspaces WHERE workspace_id=? AND revision=?',
                              (workspace_id, revision)).fetchone() is not None

    def record_analysis(self, workspace_id: str, revision: str) -> None:
        """Unlock dataset export only after statistics complete successfully."""
        with self._connection(write=True) as db:
            db.execute('INSERT OR REPLACE INTO analysed_workspaces VALUES (?,?)', (workspace_id, revision))

    def get_job(self, job_id: str) -> JobRecord:
        """Return one job or raise ``KeyError`` when it does not exist."""
        with self._connection() as connection:
            return self._require_job(connection, job_id)

    def mark_running(self, job_id: str, pid: int) -> JobRecord:
        """Transition a queued job to running and record its worker PID."""
        with self._connection(write=True) as connection:
            current = self._require_job(connection, job_id)
            if current.state != "queued":
                raise ValueError(
                    f"Cannot mark job {job_id} running from {current.state}"
                )
            started_at = _now()
            connection.execute(
                """
                UPDATE jobs
                SET state = 'running', started_at = ?, worker_pid = ?
                WHERE job_id = ?
                """,
                (started_at, pid, job_id),
            )
            job = self._require_job(connection, job_id)
            self._append_event(connection, job, started_at)
        return job

    def report(
        self,
        job_id: str,
        stage: str,
        completed: int | None = None,
        total: int | None = None,
        message: str | None = None,
    ) -> JobRecord:
        """Record a progress snapshot for a running job."""
        with self._connection(write=True) as connection:
            current = self._require_job(connection, job_id)
            if completed is not None and completed < 0:
                raise ValueError("completed must not be negative")
            if total is not None and total < 0:
                raise ValueError("total must not be negative")
            if completed is not None and total is not None and completed > total:
                raise ValueError("completed must not exceed total")
            if current.state != "running":
                raise ValueError(
                    f"Cannot report progress for job {job_id} in {current.state}"
                )
            created_at = _now()
            connection.execute(
                """
                UPDATE jobs
                SET stage = ?, completed = ?, total = ?, message = ?
                WHERE job_id = ?
                """,
                (stage, completed, total, message, job_id),
            )
            job = self._require_job(connection, job_id)
            self._append_event(connection, job, created_at)
        return job

    def finish(
        self,
        job_id: str,
        state: str,
        error: str | None = None,
    ) -> JobRecord:
        """Finish a running job, or cancel a queued job."""
        with self._connection(write=True) as connection:
            current = self._require_job(connection, job_id)
            if state not in _TERMINAL_STATES:
                raise ValueError(f"Invalid terminal state: {state}")
            allowed = current.state == "running" or (
                current.state == "queued" and state == "cancelled"
            )
            if not allowed:
                raise ValueError(
                    f"Cannot finish job {job_id} from {current.state} as {state}"
                )
            finished_at = _now()
            connection.execute(
                """
                UPDATE jobs
                SET state = ?, finished_at = ?, error = ?
                WHERE job_id = ?
                """,
                (state, finished_at, error, job_id),
            )
            job = self._require_job(connection, job_id)
            self._append_event(connection, job, finished_at)
        return job

    def list_events(self, job_id: str) -> list[ProgressEvent]:
        """List all events for a job in per-job sequence order."""
        with self._connection() as connection:
            self._require_job(connection, job_id)
            rows = connection.execute(
                """
                SELECT * FROM job_events
                WHERE job_id = ?
                ORDER BY sequence
                """,
                (job_id,),
            ).fetchall()
        return [self._event_from_row(row) for row in rows]
