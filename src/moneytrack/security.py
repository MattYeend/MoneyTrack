"""Roles and the signed-in principal. Kept free of database imports on purpose."""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

from moneytrack.errors import PermissionDeniedError, ValidationError


class Role(IntEnum):
    VIEWER = 1  # reports and listings
    EDITOR = 2  # imports, rules, products, price checks
    ADMIN = 3  # user management and audit verification

    @classmethod
    def parse(cls, name: str) -> Role:
        try:
            return cls[name.strip().upper()]
        except KeyError as exc:
            raise ValidationError("Role must be viewer, editor or admin") from exc


@dataclass(frozen=True, slots=True)
class Principal:
    """A signed-in user. Create one only through ``auth.authenticate``."""

    username: str
    role: Role


def require(principal: Principal, minimum: Role) -> None:
    """Raise unless ``principal`` holds at least the ``minimum`` role."""
    if principal.role < minimum:
        raise PermissionDeniedError(
            f"This action needs the {minimum.name.lower()} role"
        )
