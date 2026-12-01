"""Configuration serveur du pilote personnel. Aucune donnée de carte ne choisit le compte."""
from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class PilotProfiles:
    tenant: str
    technician: str
    newcomer: str
    employees: frozenset[str]
    # Profil RH facultatif : déclare et suit les arrivées, jamais de droit technicien.
    hr: str | None = None

    @classmethod
    def from_aliases(cls, spec: str, tenant: str | None) -> PilotProfiles | None:
        # Le package du bouchon n'est requis qu'en mode embarqué.
        from mock_api.store import (COLLABORATOR_ID, DEV_USERS, HR_ID, OTHER_COLLABORATOR_ID, SUPPORT_ID,
                                    parse_user_aliases)

        aliases = parse_user_aliases(spec)
        if SUPPORT_ID not in aliases.values():
            return None
        if not tenant or '*' in aliases:
            raise ValueError('Pilote technicien : tenant et alias explicites obligatoires (aucun joker).')
        ids = {str(UUID(k)): v for k, v in aliases.items()}
        if len(ids) != len(aliases) or any(k != str(UUID(k)) or k in DEV_USERS.values() for k in aliases):
            raise ValueError('Les identités Teams doivent être des OID distincts des comptes fictifs.')
        tech = [k for k, v in ids.items() if v == SUPPORT_ID]
        new = [k for k, v in ids.items() if v == OTHER_COLLABORATOR_ID]
        hr = [k for k, v in ids.items() if v == HR_ID]
        if len(tech) != 1 or len(new) != 1 or len(hr) > 1 or set(ids.values()) - set(DEV_USERS.values()):
            raise ValueError('Configurer un alias support, un autre-collaborateur, au plus un alias rh et les '
                             'collaborateurs autorisés.')
        return cls(str(UUID(tenant)), tech[0], new[0],
                   frozenset(k for k, v in ids.items() if v == COLLABORATOR_ID) | {new[0]}, hr[0] if hr else None)
