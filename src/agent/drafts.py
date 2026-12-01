"""Brouillons en attente de confirmation (ticket ou commentaire public).

Garde-fou uniforme : aucune écriture dans l'API sans confirmation explicite
via une action de carte (`confirm_ticket` / `confirm_comment` + `draftId`).
Chaque brouillon porte sa clé d'idempotence et un verrou : un double clic ou un
rejeu de l'action ne crée jamais de doublon.

Stockage mémoire (POC, une seule instance). En production multi-instance, il
faudra un stockage partagé (point ouvert).
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

DraftKind = Literal["ticket", "comment"]
PENDING, DONE, CANCELLED = "pending", "done", "cancelled"


@dataclass
class Draft:
    id: str
    kind: DraftKind
    owner: str
    payload: dict[str, Any]
    idempotency_key: str
    created_at: float
    status: str = PENDING
    result: dict[str, Any] | None = None
    attempted: bool = False
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)


class DraftStore:
    def __init__(self, ttl_seconds: float = 1800, clock: Callable[[], float] = time.monotonic) -> None:
        self.ttl_seconds = ttl_seconds
        self.clock = clock
        self._drafts: dict[str, Draft] = {}

    def _purge(self) -> None:
        now = self.clock()
        expired = [k for k, d in self._drafts.items() if now - d.created_at > self.ttl_seconds]
        for key in expired:
            del self._drafts[key]

    def create(self, kind: DraftKind, owner: str, payload: dict[str, Any]) -> Draft:
        self._purge()
        draft = Draft(
            id=str(uuid.uuid4()),
            kind=kind,
            owner=owner,
            payload=dict(payload),
            idempotency_key=str(uuid.uuid4()),
            created_at=self.clock(),
        )
        self._drafts[draft.id] = draft
        return draft

    def get(self, draft_id: Any, owner: str, kind: DraftKind | None = None) -> Draft | None:
        self._purge()
        draft = self._drafts.get(str(draft_id or ""))
        if draft is None or draft.owner != owner or (kind is not None and draft.kind != kind):
            return None
        return draft

    def discard(self, draft: Draft) -> None:
        draft.status = CANCELLED
        self._drafts.pop(draft.id, None)

    @staticmethod
    def update_payload(draft: Draft, payload: dict[str, Any]) -> bool:
        """Modification avant toute tentative d'envoi : nouvelle clé (le contenu change).

        Après une tentative (même en échec), le contenu est figé pour qu'un rejeu
        réutilise la même clé et ne crée jamais de doublon.
        """
        if draft.status != PENDING or draft.attempted:
            return payload == draft.payload
        if payload != draft.payload:
            draft.payload = dict(payload)
            draft.idempotency_key = str(uuid.uuid4())
        return True
