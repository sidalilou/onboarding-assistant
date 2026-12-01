"""Outillage commun des tests : bouchon en mémoire + assistant avec modèle factice."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Any

import httpx

from agent.app import build_assistant
from agent.assistant import CollectingSink, OnboardingAssistant
from agent.cards import card_text
from agent.config import Settings
from agent.drafts import DraftStore
from agent.identity import UserIdentity
from agent.orchestrator import ScriptedOrchestrator
from mock_api.app import create_app
from mock_api.store import COLLABORATOR_ID, OTHER_COLLABORATOR_ID, Store, stable_id

BASE_URL = "http://testserver"
COLLABORATOR = UserIdentity(COLLABORATOR_ID, "Collaborateur POC")
OTHER = UserIdentity(OTHER_COLLABORATOR_ID, "Autre collaborateur POC")
POC10_ID = stable_id("ticket:POC-10")

# « confirmé » sous toutes ses formes (le verbe « confirmer » reste permis pour les boutons).
CONFIRMED_WORD = re.compile(r"\bconfirmée?s?\b", re.IGNORECASE)


def run(coro: Any) -> Any:
    return asyncio.run(coro)


@dataclass
class Harness:
    store: Store
    transport: httpx.ASGITransport
    assistant: OnboardingAssistant
    drafts: DraftStore

    async def say(self, text: str, identity: UserIdentity = COLLABORATOR, streaming: bool = False):
        sink = CollectingSink()
        reply = await self.assistant.on_message(identity, text, sink, streaming=streaming)
        return reply, sink

    async def click(self, data: dict[str, Any], identity: UserIdentity = COLLABORATOR):
        sink = CollectingSink()
        reply = await self.assistant.on_card_action(identity, data, sink)
        return reply, sink

    async def support_set_task(self, task_key: str, done: bool, ticket_id: str = POC10_ID) -> None:
        """Simule l'agent support qui coche / décoche une étape (endpoint réservé au support)."""
        async with httpx.AsyncClient(
            transport=self.transport, base_url=BASE_URL, headers={"X-Dev-User": "support"}
        ) as http:
            me = await http.get("/api/me")
            me.raise_for_status()
            token = me.json()["csrfToken"]
            detail = await http.get(f"/api/tickets/{ticket_id}", params={"support": "true"})
            detail.raise_for_status()
            task = next(t for t in detail.json()["tasks"] if t["key"] == task_key)
            response = await http.patch(
                f"/api/tickets/{ticket_id}/tasks/{task['id']}",
                json={"expectedVersion": task["version"], "done": done},
                headers={"X-CSRF-TOKEN": token},
            )
            assert response.status_code == 204, response.text


def make_harness(clock: Any = None) -> Harness:
    store = Store.seeded(rate_limit_per_minute=None)
    transport = httpx.ASGITransport(app=create_app(store))
    drafts = DraftStore(clock=clock) if clock else DraftStore()
    assistant = build_assistant(
        Settings(ticketing_api_base_url=BASE_URL),
        transport=transport,
        orchestrator=ScriptedOrchestrator(),
        drafts=drafts,
    )
    return Harness(store, transport, assistant, drafts)


def find_actions(node: Any) -> list[dict[str, Any]]:
    """Toutes les charges `data` d'actions (Action.Submit / Action.Execute) d'une carte."""
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        data = node.get("data")
        if isinstance(data, dict) and "action" in data:
            found.append(data)
        for value in node.values():
            found.extend(find_actions(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(find_actions(value))
    return found


def action_data(cards: list[dict[str, Any]], action: str) -> dict[str, Any]:
    for card in cards:
        for data in find_actions(card):
            if data.get("action") == action:
                return data
    raise AssertionError(f"Aucune action {action} dans les cartes : {[card_text(c) for c in cards]}")


def all_text(reply: Any, sink: CollectingSink | None = None) -> str:
    parts = [reply.text, *(card_text(c) for c in reply.cards)]
    if sink is not None:
        parts += [sink.streamed_text, *sink.informatives]
        parts += [r.text for r in sink.replies] + [card_text(c) for r in sink.replies for c in r.cards]
    return "\n".join(parts)
