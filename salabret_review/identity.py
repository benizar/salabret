"""Private Tailscale identity bindings, kept separate from portable campaign data."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
from threading import Lock
from typing import Any

import yaml

from .crew import CampaignCrew, Member, Role
from .repository import GeoPackageReviewRepository, ReviewRepositoryError
from .review_workflow import ReviewStrategy


_LOGGER = logging.getLogger(__name__)


class _UniqueKeysLoader(yaml.SafeLoader):
    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        """Reject ambiguous grants rather than silently accepting the last key."""
        mapping = super().construct_mapping(node, deep)
        if len(node.value) != len(mapping):
            raise ValueError("El fitxer d’accés conté claus repetides.")
        return mapping


def read_access(path: Path) -> dict[str, Any]:
    """Read the operator's private access file without accepting duplicate logins."""
    if path.is_symlink() or not path.is_file():
        raise ValueError("Cal un fitxer d’accés privat.")
    try:
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueKeysLoader)
    except yaml.YAMLError as error:
        raise ValueError("Revisa el format del fitxer d’accés.") from error
    if not isinstance(data, dict):
        raise ValueError("El fitxer d’accés ha de ser un mapa YAML.")
    return data


@dataclass(frozen=True)
class PublishedAccounts:
    """One explicit mapping from proxy identities to campaign members."""

    logins: dict[str, str]
    crew: CampaignCrew | None

    @classmethod
    def parse(cls, config: dict[str, Any]) -> PublishedAccounts:
        """Reject unknown members and multiple bindings for the same identity."""
        crew = CampaignCrew.parse(config["crew"]) if "crew" in config else None
        reviewers = config.get("reviewers")
        if not isinstance(reviewers, dict):
            raise ValueError("El fitxer d’accés ha d’incloure un mapa de revisors.")
        accounts: dict[str, str] = {}
        for key, reviewer in reviewers.items():
            if not isinstance(key, str) or not isinstance(reviewer, str) or not reviewer.strip():
                raise ValueError("Vincula cada compte de Tailscale amb un perfil de revisió.")
            login = key.strip().casefold()
            if not login or not login.isprintable() or " " in login or len(login) > 254:
                raise ValueError("Indica el nom de compte complet de Tailscale.")
            if login in accounts or reviewer in accounts.values():
                raise ValueError("Cada compte necessita un perfil de revisor diferent.")
            if crew and not crew.find(reviewer):
                raise ValueError("El compte no pertany a aquesta campanya.")
            accounts[login] = reviewer
        return cls(accounts, crew)


class PilotAccounts:
    """Resolve each request against current grants, membership and round eligibility."""

    def __init__(
        self, path: Path, repository: GeoPackageReviewRepository, config: dict[str, Any],
    ) -> None:
        self.path = path
        self.repository = repository
        self.collection_id = config["collection"]
        self.strategy = ReviewStrategy(repository.get_collection(self.collection_id).review_policy)
        self._scope = (config["origin"], self.collection_id, config.get("campaign"))
        self._lock = Lock()
        self._stamp: tuple[int, ...] | None = None
        self._accounts: PublishedAccounts | None = None
        self._campaign_id: str | None = None
        self._set_accounts(config)

    def _set_accounts(self, config: dict[str, Any]) -> None:
        scope = (config.get("origin"), config.get("collection"), config.get("campaign"))
        if scope != self._scope:
            raise ValueError("Ha canviat l’àmbit de la publicació.")
        directory = PublishedAccounts.parse(config)
        if self._campaign_id and (not directory.crew or directory.crew.campaign_id != self._campaign_id):
            raise ValueError("La campanya publicada ha canviat.")
        if directory.crew:
            if self.strategy.shared_pool:
                self.repository.register_members(directory.crew.members, pool=self.collection_id)
            else:
                participants = {entry.reviewer_id for entry in self.repository.list_assignments(self.collection_id)}
                self.repository.register_members([p for p in directory.crew.members if p.reviewer_id in participants])
            self._campaign_id = directory.crew.campaign_id
        self._accounts = directory

    def authenticate(self, login: str) -> Member | None:
        """Fail closed on a malformed update, revoked account or inactive assignment roster."""
        if not login:
            return None
        with self._lock:
            try:
                info = self.path.stat()
                stamp = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size)
                if self._stamp != stamp:
                    self._accounts = None
                    self._set_accounts(read_access(self.path))
                    self._stamp = stamp
            except (OSError, ValueError, ReviewRepositoryError):
                _LOGGER.warning("El pilot ha tancat l’accés: revisa el fitxer d’identitats.")
                return None
            directory = self._accounts
        reviewer_id = directory.logins.get(login.strip().casefold()) if directory else None
        if not reviewer_id:
            return None
        name = self.repository.active_participant_name(self.collection_id, reviewer_id)
        if name is None:
            return None
        person = directory.crew.find(reviewer_id) if directory.crew else Member(reviewer_id, name, Role.FISHER)
        return person if person and person.permissions(local=False)["review"] else None
