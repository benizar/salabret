"""Names offered by the local workbench, derived from rosters and recorded actions."""

from collections import defaultdict
from contextlib import closing
from functools import lru_cache
import json
from pathlib import Path
import sqlite3
from typing import Any

from salabret_review.catalog import WorkspaceCatalog
from salabret_review.repository import ItemNotFoundError

from .jobs import JobStore


FileStamp = tuple[int, int, int]


def _stamp(path: Path) -> FileStamp | None:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


@lru_cache(maxsize=128)
def _review_names(path: Path, db_stamp: FileStamp, wal_stamp: FileStamp | None) -> frozenset[str]:
    # Include the WAL generation in the key: a review/export in another tab
    # need not change the main file. Never open a repository for writing here.
    names: set[str] = set()
    with closing(sqlite3.connect(f'{path.as_uri()}?mode=ro', uri=True, timeout=1)) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'gr_reviewers' in tables:
            names.update(r[0] for r in db.execute('SELECT display_name FROM gr_reviewers WHERE active=1'))
        if 'gr_audit_events' in tables:
            for (raw,) in db.execute("SELECT payload_json FROM gr_audit_events WHERE action='geojson_exported'"):
                try:
                    receipt = json.loads(raw)
                except (TypeError, ValueError, RecursionError):
                    continue
                if isinstance(receipt, dict) and isinstance(receipt.get('exported_by'), str):
                    names.add(receipt['exported_by'])
    return frozenset(n.strip() for n in names if isinstance(n, str) and n.strip())


def people_directory(
    catalog: dict[str, Any],
    workspaces: WorkspaceCatalog,
    store: JobStore,
    project: str,
) -> dict[str, list[str]]:
    """Return name suggestions and local participants, without exposing anyone's decisions."""
    known: set[str] = set()
    participants: dict[str, set[str]] = defaultdict(set)
    owners = {w['workspace_id']: 'external:' + w['workspace_id'] for w in catalog['external_workspaces']}
    for owner in catalog['projects']:
        known.update(owner['team'])
        for plan in owner['calades']:
            run = plan.get('execution') or {}
            participants[owner['slug']].update(run.get('operators', []))
            if run.get('workspace_id'):
                owners[run['workspace_id']] = owner['slug']
    for wid, slug in owners.items():
        try:
            path = workspaces.workspace_path(wid)
            stamp = _stamp(path)
            if stamp and path.resolve() == path:
                participants[slug].update(_review_names(path, stamp, _stamp(path.with_name(path.name + '-wal'))))
        except (OSError, sqlite3.Error, ItemNotFoundError):
            continue  # An offline workspace does not prevent manual name entry.
    for job in store.list_jobs():
        known.update(job.operators)
        if job.state in ('queued', 'running'):
            participants[job.project_slug].update(job.operators)
    for slug, actor in store.package_authors():
        participants[slug].add(actor)
    for values in participants.values():
        known.update(values)
    return {
        'names': sorted(known, key=lambda n: (n.casefold(), n)),
        'participants': sorted(participants.get(project, ()), key=lambda n: (n.casefold(), n)),
    }
