"""Portable project activity, separate from immutable plans and blind per-mask reviews."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import re
import secrets
import sqlite3
import stat
from typing import Any, Iterator
from uuid import uuid4


ANONYMOUS = 'Furtiu'
ACTIVITY_FILE = 'activity.sqlite'
_APPLICATION = 0x53414C41


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='microseconds')


def actor_name(value: object) -> str:
    """Normalize a voluntary display name; an empty name selects anonymous work."""
    if not isinstance(value, str) or len(value.strip()) > 120 or (value.strip() and not value.strip().isprintable()):
        raise ValueError('El nom de sessió ha de ser un text de fins a 120 caràcters.')
    return value.strip() or ANONYMOUS


def _key(token: str) -> str:
    if not re.fullmatch('[a-f0-9]{64}', token):
        raise FileExistsError('Sessió no vàlida per a aquest projecte. Torna a obrir-lo.')
    return hashlib.sha256(token.encode('ascii')).hexdigest()


def _validate_db(db: sqlite3.Connection) -> None:
    if db.execute('PRAGMA application_id').fetchone()[0] != _APPLICATION or db.execute('PRAGMA user_version').fetchone()[0] != 1:
        raise ValueError('Format del registre de sessions no compatible.')
    tables = set(db.execute("SELECT name FROM sqlite_master WHERE type='table'"))
    if {r[0] for r in tables} != {'project_sessions','phase_events'} or db.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('trigger','view') OR upper(sql) LIKE 'CREATE VIRTUAL%' LIMIT 1"
    ).fetchone():
        raise ValueError('Esquema del registre de sessions no vàlid.')


def detach_activity_snapshot(db: sqlite3.Connection) -> None:
    """Keep history in a backup, never the ability to resume a source-machine session."""
    db.execute('PRAGMA trusted_schema=OFF')
    _validate_db(db)
    db.execute('PRAGMA secure_delete=ON')
    db.execute('UPDATE project_sessions SET token_hash=NULL WHERE token_hash IS NOT NULL')
    db.commit()


class ProjectActivity:
    """A session is project-scoped and self-declared, not authentication or a review assignment."""

    def __init__(self, root: Path) -> None:
        if root.resolve() != root or (root/'project.yaml').is_symlink() or not (root/'project.yaml').is_file():
            raise ValueError('El registre necessita un projecte local desat.')
        self.path = root / ACTIVITY_FILE

    @contextmanager
    def _db(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        for suffix in ('','-wal','-shm','-journal'):
            file = self.path.with_name(self.path.name + suffix)
            try:
                info = file.lstat()
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError('El registre d’activitat ha de ser propi del projecte.')
        db = sqlite3.connect(self.path.as_uri() + ('?mode=rwc' if write else '?mode=ro'), uri=True, timeout=8)
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA trusted_schema=OFF'); db.execute('PRAGMA foreign_keys=ON')
            if write:
                db.execute('BEGIN IMMEDIATE')
                if not db.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchone():
                    db.execute(f'PRAGMA application_id={_APPLICATION}'); db.execute('PRAGMA user_version=1')
                    db.execute('''CREATE TABLE project_sessions(id TEXT PRIMARY KEY, actor TEXT NOT NULL,
                        started_at TEXT NOT NULL, last_at TEXT NOT NULL, ended_at TEXT, token_hash TEXT UNIQUE)''')
                    db.execute('''CREATE TABLE phase_events(seq INTEGER PRIMARY KEY, at TEXT NOT NULL,
                        session_id TEXT REFERENCES project_sessions(id), actor TEXT, phase TEXT NOT NULL,
                        action TEXT NOT NULL, calada TEXT, ref TEXT)''')
                    db.execute('CREATE INDEX events_by_session ON phase_events(session_id,seq)')
            _validate_db(db)
            yield db
            if write: db.commit()
        finally:
            db.close()

    def start(
        self, action: str = 'open', *, actor: str = ANONYMOUS, member_id: str | None = None,
    ) -> dict[str, Any]:
        """Start a fresh local session with the operator specified for this visit."""
        actor = actor_name(actor)
        sid, token, at = uuid4().hex, secrets.token_hex(32), _now()
        with self._db(write=True) as db:
            db.execute('INSERT INTO project_sessions VALUES (?,?,?,?,NULL,?)',(sid,actor,at,at,_key(token)))
            db.execute('INSERT INTO phase_events(at,session_id,actor,phase,action,ref) VALUES (?,?,?,?,?,?)',
                       (at,sid,actor,'project',action,member_id))
        return {'id':sid,'actor':actor,'token':token}

    def current(self, token: str | None, *, member_id: str | None = None) -> dict[str, str] | None:
        """Resolve a write token on this project only. Never return tokens in history."""
        if token is None: return None
        key = _key(token)
        if self.path.is_file():
            with self._db() as db:
                row = db.execute('SELECT id,actor FROM project_sessions WHERE token_hash=? AND ended_at IS NULL',(key,)).fetchone()
                if row:
                    if member_id is not None:
                        opening = db.execute(
                            'SELECT ref FROM phase_events WHERE session_id=? ORDER BY seq LIMIT 1', (row['id'],),
                        ).fetchone()
                        if not opening or opening['ref'] != member_id:
                            raise FileExistsError('Ha canviat el perfil local. Torna a obrir la campanya.')
                    return dict(row)
        raise FileExistsError('La sessió ha acabat o pertany a un altre projecte.')

    def change(self, token: str, actor: str | None) -> dict[str, str]:
        """Identify the session from now on, or explicitly end it. Earlier events retain their actor."""
        key = _key(token)
        if not self.path.is_file(): raise FileExistsError('Sessió desconeguda.')
        with self._db(write=True) as db:
            row = db.execute('SELECT id,actor FROM project_sessions WHERE token_hash=?',(key,)).fetchone()
            if not row: raise FileExistsError('Sessió desconeguda.')
            name, at = row['actor'] if actor is None else actor_name(actor), _now()
            if actor is None:
                db.execute('UPDATE project_sessions SET token_hash=NULL,ended_at=?,last_at=? WHERE id=?',(at,at,row['id']))
            else:
                db.execute('UPDATE project_sessions SET actor=?,last_at=? WHERE id=?',(name,at,row['id']))
            db.execute('INSERT INTO phase_events(at,session_id,actor,phase,action) VALUES (?,?,?,?,?)',
                       (at,row['id'],name,'project','close' if actor is None else 'identify'))
        return {'id':row['id'],'actor':name}

    def record(self, session: dict[str, str] | None, phase: str, action: str, *, actor: str | None = None,
               calada: str | None = None, ref: str | None = None) -> None:
        """Append a confirmed domain operation with its effective actor and public session ID."""
        at = _now(); sid = session['id'] if session else None
        with self._db(write=True) as db:
            db.execute('INSERT INTO phase_events(at,session_id,actor,phase,action,calada,ref) VALUES (?,?,?,?,?,?,?)',
                       (at,sid,actor or (session['actor'] if session else None),phase,action,calada,ref))
            if sid: db.execute('UPDATE project_sessions SET last_at=? WHERE id=? AND ended_at IS NULL',(at,sid))

    def history(self, *, before: int = 0, session_id: str = '', limit: int = 50) -> dict[str, Any]:
        """Read an event page and session summaries. Reading never creates an audit file."""
        if not 1 <= limit <= 100 or before < 0: raise ValueError('Pàgina d’activitat no vàlida.')
        if not self.path.exists(): return {'sessions':[], 'events':[], 'next':None}
        with self._db() as db:
            sessions = [dict(r) for r in db.execute('''SELECT id,actor,started_at,last_at,ended_at FROM project_sessions
                ORDER BY started_at DESC LIMIT 100''')]
            events = [dict(r) for r in db.execute('''SELECT * FROM phase_events WHERE (?=0 OR seq<?)
                AND (?='' OR session_id=?) ORDER BY seq DESC LIMIT ?''',(before,before,session_id,session_id,limit+1))]
        return {'sessions':sessions, 'events':events[:limit], 'next':events[limit-1]['seq'] if len(events)>limit else None}
