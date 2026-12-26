"""Rôles, permissions et contrôle d'accès documentaire."""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    LECTEUR = "lecteur"
    TECHNICIEN = "technicien"
    SUPERVISEUR = "superviseur"
    ADMIN = "admin"


class Permission(StrEnum):
    ASK = "question:poser"
    READ_HISTORY = "historique:lire"
    READ_TICKETS = "tickets:lire"
    PREPARE_TICKET = "tickets:preparer"
    APPROVE_TICKET = "tickets:valider"
    APPROVE_CRITICAL = "tickets:valider_critique"
    MANAGE_DOCUMENTS = "documents:gerer"
    READ_AUDIT = "audit:lire"
    MANAGE_USERS = "utilisateurs:gerer"


class Classification(StrEnum):
    PUBLIC = "public"
    INTERNE = "interne"
    RESTREINT = "restreint"


_LECTEUR = {Permission.ASK, Permission.READ_HISTORY, Permission.READ_TICKETS}
_TECHNICIEN = _LECTEUR | {Permission.PREPARE_TICKET, Permission.APPROVE_TICKET}
_SUPERVISEUR = _TECHNICIEN | {Permission.APPROVE_CRITICAL, Permission.READ_AUDIT}

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.LECTEUR: frozenset(_LECTEUR),
    Role.TECHNICIEN: frozenset(_TECHNICIEN),
    Role.SUPERVISEUR: frozenset(_SUPERVISEUR),
    Role.ADMIN: frozenset(Permission),
}

ROLE_CLASSIFICATIONS: dict[Role, tuple[Classification, ...]] = {
    Role.LECTEUR: (Classification.PUBLIC,),
    Role.TECHNICIEN: (Classification.PUBLIC, Classification.INTERNE),
    Role.SUPERVISEUR: tuple(Classification),
    Role.ADMIN: tuple(Classification),
}


def can(role: str, permission: Permission) -> bool:
    return permission in ROLE_PERMISSIONS[Role(role)]


def allowed_classifications(role: str) -> list[str]:
    return [c.value for c in ROLE_CLASSIFICATIONS[Role(role)]]


def can_approve(role: str, priority: str) -> bool:
    """Un ticket critique exige un superviseur ; les autres, au moins un technicien."""
    needed = Permission.APPROVE_CRITICAL if priority == "critique" else Permission.APPROVE_TICKET
    return can(role, needed)
