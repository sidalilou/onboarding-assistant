"""Stockage des références de conversation (installation) et marqueurs « déjà fait ».

- Local / tests : `MemoryConversationStore`.
- Production : `SdkStorageAdapter` enveloppe un stockage du M365 Agents SDK
  (le `FoundryStorage` fourni par l'hôte Activity en hébergement, `MemoryStorage`
  en local) ; les valeurs sont enveloppées dans un `StoreItem`.
"""

from __future__ import annotations

import asyncio
from typing import Any, Protocol


class ConversationStore(Protocol):
    async def get(self, key: str) -> dict[str, Any] | None: ...
    async def set(self, key: str, value: dict[str, Any]) -> None: ...
    async def set_if_absent(self, key: str, value: dict[str, Any]) -> bool: ...
    async def delete(self, key: str) -> None: ...


class MemoryConversationStore:
    def __init__(self) -> None:
        self._data: dict[str, dict[str, Any]] = {}
        self._lock = asyncio.Lock()

    async def get(self, key: str) -> dict[str, Any] | None:
        value = self._data.get(key)
        return dict(value) if value is not None else None

    async def set(self, key: str, value: dict[str, Any]) -> None:
        async with self._lock:
            self._data[key] = dict(value)

    async def set_if_absent(self, key: str, value: dict[str, Any]) -> bool:
        async with self._lock:
            if key in self._data:
                return False
            self._data[key] = dict(value)
            return True

    async def delete(self, key: str) -> None:
        async with self._lock:
            self._data.pop(key, None)


class _JsonItem:
    """Enveloppe `StoreItem` (M365 Agents SDK 1.9) autour d'un dictionnaire JSON."""

    def __init__(self, data: dict[str, Any]) -> None:
        self.data = dict(data)

    def store_item_to_json(self) -> dict[str, Any]:
        return dict(self.data)

    @staticmethod
    def from_json_to_store_item(json_data: dict[str, Any]) -> "_JsonItem":
        return _JsonItem(json_data or {})


def _json_item_cls() -> type:
    try:
        from microsoft_agents.hosting.core.storage import StoreItem
    except ImportError:
        return _JsonItem

    class JsonStoreItem(_JsonItem, StoreItem):
        @staticmethod
        def from_json_to_store_item(json_data: dict[str, Any]) -> "JsonStoreItem":
            return JsonStoreItem(json_data or {})

    return JsonStoreItem


def _is_conflict(exc: BaseException) -> bool:
    return type(exc).__name__ == "FoundryStorageConflictError" or getattr(exc, "status_code", None) == 409


class SdkStorageAdapter:
    """Adaptateur vers un `Storage` du M365 Agents SDK (vérifié sur `microsoft-agents-hosting-core` 1.9).

    API : `read(keys, *, target_cls)` / `write({key: StoreItem})` / `delete(keys)`.
    En hébergement Foundry, l'hôte Activity fournit `FoundryStorage` (même interface).
    """

    def __init__(self, storage: Any) -> None:
        self._storage = storage
        self._lock = asyncio.Lock()
        self._item_cls = _json_item_cls()

    async def get(self, key: str) -> dict[str, Any] | None:
        items = await self._storage.read([key], target_cls=self._item_cls)
        item = (items or {}).get(key)
        return None if item is None else item.store_item_to_json()

    async def set(self, key: str, value: dict[str, Any]) -> None:
        # Deux tours Teams simultanés (installationUpdate + membersAdded + message) peuvent
        # écrire la même clé : le service répond 409 au perdant d'un PUT inconditionnel.
        for attempt in range(4):
            try:
                await self._storage.write({key: self._item_cls(value)})
                return
            except Exception as exc:
                if attempt == 3 or not _is_conflict(exc):
                    raise
                await asyncio.sleep(0.15 * (attempt + 1))

    async def set_if_absent(self, key: str, value: dict[str, Any]) -> bool:
        async with self._lock:
            if await self.get(key) is not None:
                return False
            await self.set(key, value)
            return True

    async def delete(self, key: str) -> None:
        await self._storage.delete([key])
