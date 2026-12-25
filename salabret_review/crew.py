"""Campaign membership, independent of login providers and review assignments."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re
from typing import Any
from uuid import uuid4


class Role(str, Enum):
    """Campaign responsibilities; a round may separately assign adjudication."""

    PATRON = "patron"
    FISHER = "fisher"

    @property
    def label(self) -> str:
        """Return the role shown to the person."""
        return "Patró" if self is Role.PATRON else "Pescador"


@dataclass(frozen=True)
class Member:
    """One stable identity, even after a rename, role change or suspension."""

    reviewer_id: str
    name: str
    role: Role
    active: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.reviewer_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", self.reviewer_id):
            raise ValueError("Identificador de persona incorrecte.")
        if (not isinstance(self.name, str) or not self.name.isprintable()
                or not self.name.strip() or len(self.name) > 120):
            raise ValueError("Indica un nom de fins a 120 caràcters.")
        if not isinstance(self.role, Role) or type(self.active) is not bool:
            raise ValueError("Rol o estat de la persona incorrecte.")

    @classmethod
    def parse(cls, row: object, *, new: bool = False) -> Member:
        """Validate a profile, generating its identifier only on initial enrolment."""
        if not isinstance(row, dict):
            raise ValueError("Perfil de campanya incorrecte.")
        name = row.get("name")
        if not isinstance(name, str):
            raise ValueError("Cal indicar el nom de la persona.")
        try:
            role = Role(row.get("role"))
        except ValueError as error:
            raise ValueError("Tria Patró o Pescador.") from error
        return cls(
            f"reviewer-{uuid4().hex[:12]}" if new else row.get("reviewer_id"),
            " ".join(name.split()), role, row.get("active", True),
        )

    def document(self) -> dict[str, Any]:
        """Return portable membership data without credentials."""
        return {"reviewer_id": self.reviewer_id, "name": self.name, "role": self.role.value, "active": self.active}

    def permissions(self, *, local: bool) -> dict[str, bool]:
        """Restrict project administration to the patron's private workbench."""
        return {"review": self.active, "manage": local and self.active and self.role is Role.PATRON}

    def profile(self, *, local: bool) -> dict[str, Any]:
        """Report the current identity with its permissions for this interface."""
        return {**self.document(), "role_label": self.role.label, "permissions": self.permissions(local=local)}


@dataclass(frozen=True)
class CampaignCrew:
    """A portable roster with one active patron and an immutable creator."""

    campaign_id: str
    creator_id: str
    members: tuple[Member, ...]
    revision: str

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not re.fullmatch("[a-f0-9]{32}", value)
               for value in (self.campaign_id, self.revision)):
            raise ValueError("Identificador o versió de campanya incorrectes.")
        if len({member.reviewer_id for member in self.members}) != len(self.members):
            raise ValueError("Hi ha identificadors de persona repetits.")
        if len({member.name.casefold() for member in self.members}) != len(self.members):
            raise ValueError("Cada persona necessita un nom diferent.")
        if not self.find(self.creator_id):
            raise ValueError("Cal conservar la persona que va crear la campanya.")
        patrons = [member for member in self.members if member.role is Role.PATRON]
        if len(patrons) != 1 or not patrons[0].active:
            raise ValueError("La campanya ha de tindre un únic patró actiu.")

    @classmethod
    def parse(cls, data: object) -> CampaignCrew:
        """Load a published or portable roster without inferring any privileges."""
        if not isinstance(data, dict) or not isinstance(data.get("members"), list):
            raise ValueError("Falta la llista de persones de la campanya.")
        return cls(data.get("campaign_id"), data.get("creator_id"),
                   tuple(Member.parse(row) for row in data["members"]), data.get("revision"))

    @classmethod
    def create(cls, rows: object) -> CampaignCrew:
        """Register the chosen patron as creator of a new campaign."""
        if not isinstance(rows, list) or not rows:
            raise ValueError("Cal indicar qui crea la campanya.")
        members = tuple(Member.parse(row, new=True) for row in rows)
        creator = next((person for person in members if person.role is Role.PATRON), None)
        if creator is None:
            raise ValueError("Tria un patró per a la campanya.")
        return cls(uuid4().hex, creator.reviewer_id, members, uuid4().hex)

    def revise(self, rows: object) -> CampaignCrew:
        """Keep all past identities. Suspending access never reassigns votes."""
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise ValueError("Llista de persones incorrecta.")
        previous = {member.reviewer_id for member in self.members}
        supplied = {row["reviewer_id"] for row in rows if isinstance(row.get("reviewer_id"), str)}
        if supplied != previous:
            raise ValueError("Conserva els perfils existents. Pots desactivar-los sense perdre l’historial.")
        members = tuple(Member.parse(row, new=not row.get("reviewer_id")) for row in rows)
        return CampaignCrew(self.campaign_id, self.creator_id, members, uuid4().hex)

    @property
    def patron(self) -> Member:
        """Return the current coordinator, who may also review."""
        return next(member for member in self.members if member.role is Role.PATRON)

    def find(self, reviewer_id: str) -> Member | None:
        """Resolve an identity solely by its stable identifier."""
        return next((person for person in self.members if person.reviewer_id == reviewer_id), None)

    def participants(self, identifiers: list[str]) -> tuple[Member, ...]:
        """Resolve only active campaign members for a new round or pool enrolment."""
        selected = []
        for identifier in identifiers:
            member = self.find(identifier)
            if not member or not member.active:
                raise ValueError("Tria participants actius de la campanya.")
            selected.append(member)
        return tuple(selected)

    def document(self) -> dict[str, Any]:
        """Serialize roles, creator and revision independently of the provider."""
        return {
            "campaign_id": self.campaign_id, "creator_id": self.creator_id, "revision": self.revision,
            "members": [person.document() for person in self.members],
        }
