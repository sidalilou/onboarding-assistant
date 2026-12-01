"""Un agrégat durable pour le dossier pilote ; le reste du bouchon reste indépendant."""
from __future__ import annotations

import json
import os
from contextlib import asynccontextmanager
from typing import Any

from .store import ApiError, Store, stable_id

# Le compteur historique génère uniquement des références décimales sans zéro initial.
REFERENCE = 'POC-0001'
TICKET_ID = stable_id('ticket:' + REFERENCE)
# Demandes créées pendant le pilote : partagées entre conteneurs (chaque session Teams peut avoir le sien).
REQUESTS_KEY = stable_id('requests:pilot')


class CaseConflict(Exception):
    pass


class FoundryCaseBackend:
    def __init__(self, tenant: str) -> None:
        self.name = f'onboarding-pilot-v1-{tenant}'

    @asynccontextmanager
    async def transaction(self, key: str = TICKET_ID):
        from azure.ai.agentserver.core.storage import FoundryStateStore
        from azure.ai.agentserver.core.storage import FoundryStorageConflictError, FoundryStoragePreconditionError

        if not os.environ.get('FOUNDRY_HOSTING_ENVIRONMENT'):
            raise RuntimeError('Stockage partagé hébergé requis (aucun repli fichier).')
        store = await FoundryStateStore.get_or_create(self.name, user_isolation=False)
        async with store:
            item = await store.get_item(key)
            if item is not None and (not item.etag or item.etag == '*'):
                raise RuntimeError('ETag de stockage absent.')

            async def save(data: dict) -> None:
                try:
                    if item is None:
                        await store.create_item(key, data)
                    else:
                        await store.set_item(key, data, if_match=item.etag)
                except (FoundryStorageConflictError, FoundryStoragePreconditionError) as exc:
                    raise CaseConflict from exc

            yield item.value if item else None, save

    async def reset(self) -> bool:
        """Démo : supprime le dossier persisté ; l'état revient à « aucun dossier déclaré »."""
        from azure.ai.agentserver.core.storage import FoundryStateStore

        if not os.environ.get('FOUNDRY_HOSTING_ENVIRONMENT'):
            raise RuntimeError('Stockage partagé hébergé requis (aucun repli fichier).')
        store = await FoundryStateStore.get_or_create(self.name, user_isolation=False)
        removed = False
        async with store:
            # Les demandes créées pendant la démo repartent aussi de zéro.
            for key in (TICKET_ID, REQUESTS_KEY):
                item = await store.get_item(key)
                if item is not None:
                    await store.delete_item(key, if_match=item.etag)
                    removed = removed or key == TICKET_ID
        return removed


class PilotCase:
    def __init__(self, backend: Any) -> None:
        self.backend = backend

    async def reset(self) -> bool:
        return await self.backend.reset()

    @asynccontextmanager
    async def open(self, seed: Store, *, write: bool = False):
        """Instantané isolé par requête ; publier après validation métier et avant le HTTP 2xx."""
        try:
            async with self.backend.transaction() as (saved, commit):
                scope = Store(users=seed.users, categories=seed.categories)
                if saved is not None:
                    scope.tickets[TICKET_ID] = saved['record']
                    scope.idempotency = {tuple(k): v for k, v in saved['idempotency']}
                    scope._event_seq = saved['eventSeq']
                before = scope.tickets[TICKET_ID]['ticket']['version'] if saved is not None else None
                yield scope
                if write and scope.tickets[TICKET_ID]['ticket']['version'] != before:
                    await commit({'record': scope.tickets[TICKET_ID], 'eventSeq': scope._event_seq,
                                  'idempotency': [[list(k), list(v)] for k, v in scope.idempotency.items()]})
        except CaseConflict as exc:
            raise ApiError(409, 'stale_version', 'Dossier modifié entre-temps. Relisez-le.') from exc
        except ApiError:
            raise
        except Exception as exc:
            # Ni repli mémoire, ni succès si la persistance est indisponible ou ambiguë.
            raise ApiError(503, 'case_store_unavailable', 'Le dossier partagé ne peut pas être vérifié.') from exc

    @asynccontextmanager
    async def requests(self, seed: Store, *, write: bool = False):
        """Demandes créées pendant le pilote : même stockage partagé, visibles du support depuis tout conteneur."""
        try:
            async with self.backend.transaction(REQUESTS_KEY) as (saved, commit):
                scope = Store(users=seed.users, categories=seed.categories, next_number=seed.next_number,
                              rate_limit_per_minute=None)
                if saved is not None:
                    scope.tickets = saved['records']
                    scope.idempotency = {tuple(k): tuple(v) for k, v in saved['idempotency']}
                    scope.next_number, scope._event_seq = saved['nextNumber'], saved['eventSeq']
                before = json.dumps(scope.tickets, sort_keys=True, default=str)
                yield scope
                if write and json.dumps(scope.tickets, sort_keys=True, default=str) != before:
                    await commit({'records': scope.tickets, 'nextNumber': scope.next_number,
                                  'eventSeq': scope._event_seq,
                                  'idempotency': [[list(k), list(v)] for k, v in scope.idempotency.items()]})
        except CaseConflict as exc:
            raise ApiError(409, 'stale_version', 'Demande modifiée entre-temps. Réessayez.') from exc
        except ApiError:
            raise
        except Exception as exc:
            raise ApiError(503, 'case_store_unavailable', 'Les demandes partagées ne peuvent pas être vérifiées.') from exc
