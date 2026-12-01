"""Commande de démonstration réservée au bouchon embarqué (données fictives).

`demo_advance` joue le rôle du support : coche l'étape suivante du dossier POC-10
(ou remet le dossier à son état initial quand tout est coché), pour que la
routine de balayage ait un changement à notifier. N'est jamais exposée à l'agent
collaborateur ni au modèle ; refusée si l'API n'est pas le bouchon local.

En hébergement, chaque session Foundry a son propre conteneur, donc son propre
bouchon en mémoire. L'état de démonstration est donc aussi écrit dans le stockage
partagé de l'agent (`DEMO_STATE_KEY`) et rejoué par `DemoCase.sync()` avant chaque
tour Teams et chaque balayage, pour que toutes les sessions voient le même dossier.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx

DEMO_CASE_REFERENCE = "POC-10"
INITIAL_DONE_KEYS = {"account", "hardware"}
DEMO_STATE_KEY = "demo:case-state"


def is_local_api(base_url: str) -> bool:
    return urlparse(base_url).hostname in ("127.0.0.1", "localhost")


class DemoCase:
    def __init__(self, base_url: str, store: Any = None, transport: Any = None) -> None:
        self.base_url = base_url
        self.store = store
        self.transport = transport
        self.applied_version: int | None = None

    def _client(self) -> httpx.AsyncClient:
        if self.transport is None and not is_local_api(self.base_url):
            raise PermissionError("demo_advance n'est disponible qu'avec le bouchon de ticketing embarqué.")
        return httpx.AsyncClient(
            base_url=self.base_url, transport=self.transport, headers={"X-Dev-User": "support"}, timeout=10
        )

    @staticmethod
    async def _load(http: httpx.AsyncClient) -> tuple[str, str, list[dict[str, Any]]]:
        me = await http.get("/api/me")
        me.raise_for_status()
        listing = await http.get("/api/tickets", params={"support": "true", "search": DEMO_CASE_REFERENCE})
        listing.raise_for_status()
        body = listing.json()
        rows = body.get("items", body) if isinstance(body, dict) else body
        case = next(r for r in rows if r.get("reference") == DEMO_CASE_REFERENCE)
        detail = await http.get(f"/api/tickets/{case['id']}", params={"support": "true"})
        detail.raise_for_status()
        return me.json()["csrfToken"], case["id"], detail.json()["tasks"]

    @staticmethod
    async def _apply(http: httpx.AsyncClient, token: str, case_id: str, tasks: list[dict[str, Any]], done: set[str]) -> None:
        for task in tasks:
            wanted = task["key"] in done
            if (task.get("status") == "done") == wanted:
                continue
            response = await http.patch(
                f"/api/tickets/{case_id}/tasks/{task['id']}",
                json={"expectedVersion": task["version"], "done": wanted},
                headers={"X-CSRF-TOKEN": token},
            )
            response.raise_for_status()

    async def advance(self) -> dict[str, Any]:
        async with self._client() as http:
            token, case_id, tasks = await self._load(http)
            state = await self.store.get(DEMO_STATE_KEY) if self.store is not None else None
            current = set(state["done"]) if state else {t["key"] for t in tasks if t.get("status") == "done"}
            pending = [t for t in tasks if t["key"] not in current]
            target = current | {pending[0]["key"]} if pending else set(INITIAL_DONE_KEYS)
            await self._apply(http, token, case_id, tasks, target)
        version = int((state or {}).get("version", 0)) + 1
        if self.store is not None:
            await self.store.set(DEMO_STATE_KEY, {"done": sorted(target), "version": version})
        self.applied_version = version
        return {
            "case": DEMO_CASE_REFERENCE,
            "action": "advanced" if pending else "reset",
            "task": pending[0].get("label") if pending else None,
            "done": len(target),
            "total": len(tasks),
        }

    async def sync(self) -> bool:
        """Rejoue l'état partagé dans le bouchon local s'il a changé depuis la dernière application."""
        if self.store is None or (self.transport is None and not is_local_api(self.base_url)):
            return False
        state = await self.store.get(DEMO_STATE_KEY)
        if not state or state.get("version") == self.applied_version:
            return False
        async with self._client() as http:
            token, case_id, tasks = await self._load(http)
            await self._apply(http, token, case_id, tasks, set(state.get("done") or []))
        self.applied_version = state.get("version")
        return True


async def demo_advance(base_url: str, transport: Any = None, store: Any = None) -> dict[str, Any]:
    return await DemoCase(base_url, store=store, transport=transport).advance()
