"""Identité de l'utilisateur Teams et propagation vers l'API de ticketing.

L'identité provient **uniquement** de l'activité entrante (`from.aadObjectId`),
jamais d'un texte saisi par l'utilisateur ni d'une sortie du modèle.

La façon de la transmettre à l'API sur site dépend d'ADR-002 (encore ouverte) :
elle est isolée derrière `IdentityPropagator`. L'implémentation provisoire
`ObjectIdHeaderPropagator` envoie l'en-tête `X-User-Object-Id` ; elle pourra être
remplacée (jeton OBO, en-tête signé par la passerelle...) sans toucher au reste.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Protocol


class IdentityError(ValueError):
    """Identité absente ou invalide : aucune requête ne doit partir."""


@dataclass(frozen=True)
class UserIdentity:
    object_id: str
    name: str = ""
    tenant_id: str = ""

    def __post_init__(self) -> None:
        try:
            normalized = str(uuid.UUID(str(self.object_id)))
        except (ValueError, TypeError, AttributeError):
            raise IdentityError("aadObjectId absent ou invalide.") from None
        object.__setattr__(self, "object_id", normalized)
        object.__setattr__(self, "tenant_id", (self.tenant_id or "").strip().lower())

    @classmethod
    def from_activity_sender(
        cls,
        aad_object_id: str | None,
        name: str | None,
        tenant_id: str | None = None,
        expected_tenant_id: str | None = None,
    ) -> "UserIdentity":
        """ADR-002 : l'identité est le couple (tenantId, aadObjectId).

        Si `expected_tenant_id` est fourni (variable `EXPECTED_TENANT_ID`), toute
        activité d'un autre tenant — ou sans tenant — est refusée.
        """
        if not aad_object_id:
            raise IdentityError("L'activité ne contient pas d'aadObjectId.")
        if expected_tenant_id and (tenant_id or "").strip().lower() != expected_tenant_id.strip().lower():
            raise IdentityError("Tenant inattendu.")
        return cls(aad_object_id, name or "", tenant_id or "")


class IdentityPropagator(Protocol):
    def headers(self, identity: UserIdentity) -> dict[str, str]: ...


class ObjectIdHeaderPropagator:
    """Provisoire (ADR-002) : la passerelle de confiance relaie `X-User-Object-Id`."""

    header_name = "X-User-Object-Id"

    def headers(self, identity: UserIdentity) -> dict[str, str]:
        return {self.header_name: identity.object_id}
