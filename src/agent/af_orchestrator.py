"""Orchestrateur Microsoft Agent Framework + modèle Foundry (Responses API).

API vérifiée sur `agent-framework-core` 1.26.0 et `agent-framework-foundry` 1.16.2 :
- `OpenAIChatClient(model=..., azure_endpoint=<compte Foundry>, credential=...)` (Responses API du compte) ;
- `Agent(client, instructions, name=..., tools=[callables])` ;
- `agent.run(text, stream=True)` → flux asynchrone d'`AgentResponseUpdate` (`.text`).
Seul ce module importe `agent_framework` ; les tests n'en dépendent pas.
"""

from __future__ import annotations

import json
import os
import time
from collections import deque
from collections.abc import AsyncIterator
from typing import Any

from .knowledge import source_markdown
from .prompts import SYSTEM_INSTRUCTIONS
from .tools import OnboardingTools


class AgentFrameworkUnavailable(RuntimeError):
    pass


class AgentFrameworkOrchestrator:
    def __init__(self, project_endpoint: str, deployment_name: str, credential: Any | None = None) -> None:
        if not project_endpoint or not deployment_name:
            raise ValueError("FOUNDRY_PROJECT_ENDPOINT et MODEL_DEPLOYMENT_NAME sont requis en mode 'foundry'.")
        self.project_endpoint = project_endpoint
        self.deployment_name = deployment_name
        self._credential = credential
        self._chat_client: Any | None = None
        # Mémoire courte par utilisateur, persistée sous `history:{oid}` si un stockage est rattaché.
        self._history: dict[str, deque[tuple[str, str]]] = {}
        self._stale: set[str] = set()
        self._store: Any | None = None

    def attach_store(self, store: Any) -> None:
        self._store = store

    def _get_credential(self) -> Any:
        if self._credential is None:
            # Identité managée de l'agent hébergé (aucun secret).
            from azure.identity.aio import DefaultAzureCredential

            self._credential = DefaultAzureCredential()
        return self._credential

    def _build_chat_client(self) -> Any:
        if self._chat_client is None:
            try:
                from agent_framework_openai import OpenAIChatClient
            except ImportError as exc:
                raise AgentFrameworkUnavailable(
                    "Microsoft Agent Framework absent : pip install -e \".[hosted]\"."
                ) from exc
            # Responses API au niveau du compte Foundry : via le point d'accès projet, les modèles de
            # raisonnement récents (gpt-6.x) renvoient une réponse vide ; le compte répond normalement.
            self._chat_client = OpenAIChatClient(
                model=self.deployment_name,
                azure_endpoint=account_endpoint(self.project_endpoint),
                credential=self._get_credential(),
            )
        return self._chat_client

    def new_chat_client(self) -> Any:
        """Client dédié (espaces RH et technicien) : sa configuration de boucle d'outils lui est propre."""
        from agent_framework_openai import OpenAIChatClient

        return OpenAIChatClient(model=self.deployment_name, azure_endpoint=account_endpoint(self.project_endpoint),
                                credential=self._get_credential())

    async def extract_arrival(self, text: str) -> dict[str, Any]:
        """Champs d'une déclaration d'arrivée en JSON ; l'appelant revalide tout et fait confirmer un aperçu."""
        from datetime import date

        from agent_framework import Agent

        instructions = (
            f"Nous sommes le {date.today().isoformat()}. Extrais de la demande la déclaration d'arrivée d'un "
            "nouveau collaborateur. Réponds uniquement par un objet JSON avec les clés name, arrivalDate "
            "(AAAA-MM-JJ), department, location, manager. Mets null pour toute information absente ; "
            "n'invente rien et ne complète aucun nom."
        )
        agent = Agent(self._build_chat_client(), instructions, name="extraction-arrivee")
        raw = "".join([c async for c in _texts(agent.run(text[:500], stream=True))])
        try:
            value, _ = json.JSONDecoder().raw_decode(raw[raw.index("{"):])
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    async def workiq_turn(self, question: str, functions: Any, space: str) -> str:
        """Espaces technicien et RH : question libre traitée par le modèle avec les seules fonctions Work IQ.

        Aucune fonction n'écrit : `propose_event` prépare une carte que la personne confirme elle-même.
        """
        from datetime import date

        from agent_framework import Agent

        from .prompts import WORKIQ_INSTRUCTIONS

        agent = Agent(self._build_chat_client(), WORKIQ_INSTRUCTIONS.format(space=space,
                                                                            today=date.today().isoformat()),
                      name="workiq-espace", tools=functions.as_functions())
        return "".join([c async for c in dedupe_stream(_texts(agent.run(question[:500], stream=True)))])

    async def probe(self) -> str:
        """Diagnostic d'hébergement : un tour sans outil ni donnée utilisateur."""
        from agent_framework import Agent

        agent = Agent(self._build_chat_client(), "Réponds exactement « OK ».", name="sonde")
        return "".join([c async for c in _texts(agent.run("Sonde", stream=True))])

    def _build_agent(self, tools: OnboardingTools) -> Any:
        from agent_framework import Agent

        return Agent(
            self._build_chat_client(),
            SYSTEM_INSTRUCTIONS,
            name="assistant-accueil",
            tools=tools.as_functions(),
        )

    def _messages(self, key: str, text: str) -> Any:
        history = self._history.get(key)
        if not history:
            return text
        try:
            from agent_framework import Message

            return [Message(role, contents=[content]) for role, content in history] + [
                Message("user", contents=[text])
            ]
        except Exception:  # noqa: BLE001 - repli sans historique si l'API diffère
            return text

    async def _load(self, key: str) -> None:
        if key in self._history or self._store is None:
            return
        try:
            record = await self._store.get(history_key(key))
        except Exception:  # noqa: BLE001 - la conversation continue sans historique
            return
        if record and time.time() - float(record.get("at", 0)) <= HISTORY_TTL_SECONDS:
            turns = [(str(r), str(t)) for r, t in record.get("turns") or [] if r in ("user", "assistant")]
            self._history[key] = deque(turns, maxlen=HISTORY_TURNS * 2)
            if record.get("stale"):
                self._stale.add(key)

    async def _save(self, key: str) -> None:
        if self._store is None:
            return
        history = self._history.get(key)
        try:
            if not history:
                await self._store.delete(history_key(key))
            else:
                await self._store.set(
                    history_key(key),
                    {"turns": [list(t) for t in history], "at": time.time(), "stale": key in self._stale},
                )
        except Exception:  # noqa: BLE001
            pass

    def _remember(self, key: str, user_text: str, answer: str) -> None:
        history = self._history.setdefault(key, deque(maxlen=HISTORY_TURNS * 2))
        history.append(("user", user_text))
        if answer.strip():
            history.append(("assistant", answer.strip()[:4000]))

    async def mark_stale(self, key: str) -> None:
        """Le dossier a changé : on garde la conversation, mais l'avancement cité doit être relu."""
        await self._load(key)
        if self._history.get(key):
            self._stale.add(key)
            await self._save(key)

    async def forget(self, key: str) -> None:
        self._history.pop(key, None)
        self._stale.discard(key)
        await self._save(key)

    def _prompt(self, key: str, text: str, tools: OnboardingTools) -> str:
        notes = []
        if key in self._stale:
            notes.append(STALE_NOTE)
        topic = getattr(tools, "context_topic", None)
        if topic and getattr(tools, "draft_allowed", False):
            notes.append(topic_note(topic))
        return "\n".join(notes + [text]) if notes else text

    async def stream(self, text: str, tools: OnboardingTools) -> AsyncIterator[str]:
        key = tools.identity.object_id
        await self._load(key)
        agent = self._build_agent(tools)
        produced = ""
        prompt = self._prompt(key, text, tools)
        async for chunk in dedupe_stream(_texts(agent.run(self._messages(key, prompt), stream=True))):
            produced += chunk
            yield chunk
        tail = sources_tail(tools.artifacts, already_cited="source" in produced.lower())
        if tail:
            produced += tail
            yield tail
        self._stale.discard(key)
        self._remember(key, text, produced)
        await self._save(key)


HISTORY_TURNS = 8
HISTORY_TTL_SECONDS = 12 * 3600
STALE_NOTE = (
    "[Note système : le dossier a pu changer depuis les messages précédents. Pour toute question "
    "d'avancement, relis-le avec get_my_onboarding_progress au lieu de reprendre une ancienne réponse.]"
)


def account_endpoint(project_endpoint: str) -> str:
    """`https://<compte>.services.ai.azure.com/api/projects/<projet>` → `https://<compte>.services.ai.azure.com`."""
    return os.environ.get("MODEL_ENDPOINT") or project_endpoint.split("/api/projects/")[0].rstrip("/")


def history_key(oid: str) -> str:
    return f"history:{oid}"


def topic_note(topic: dict[str, Any]) -> str:
    source = f" (source déjà proposée : {topic['citation']})" if topic.get("citation") else ""
    return (
        f"[Contexte : sujet de support en cours « {topic.get('text', '')} »{source}. Si l'utilisateur demande "
        "un ticket sans autre précision, prépare directement le brouillon sur ce sujet avec draft_ticket, en "
        "mentionnant dans la description la solution documentée déjà essayée ; ne redemande pas le besoin.]"
    )
_NON_DOCUMENT_SOURCES = ("api de ticketing",)


async def _texts(updates: AsyncIterator[Any]) -> AsyncIterator[str]:
    async for update in updates:
        chunk = getattr(update, "text", None)
        if chunk:
            yield str(chunk)


async def dedupe_stream(chunks: AsyncIterator[str]) -> AsyncIterator[str]:
    """Supprime les répétitions du flux Agent Framework.

    Le flux renvoie des deltas puis, en fin de tour, une mise à jour contenant tout le texte :
    on n'émet que la partie nouvelle (ou rien si elle est déjà envoyée).
    """
    acc = ""
    async for chunk in chunks:
        if acc and chunk.startswith(acc):
            chunk = chunk[len(acc):]
        elif len(chunk) >= 12 and acc.endswith(chunk):
            continue
        elif len(chunk) >= 12 and chunk in acc:
            continue
        if chunk:
            acc += chunk
            yield chunk


def document_citations(citations: list[str]) -> list[str]:
    seen: list[str] = []
    for citation in citations:
        if any(marker in citation.lower() for marker in _NON_DOCUMENT_SOURCES):
            continue
        if citation not in seen:
            seen.append(citation)
    return seen


def linked_sources(artifacts: Any) -> list[str]:
    """Citations documentaires en liens Markdown vers la procédure complète (SharePoint)."""
    links = getattr(artifacts, "citation_links", {}) or {}
    result: list[str] = []
    for citation in document_citations(artifacts.citations):
        rendered = source_markdown(citation, links.get(citation, ""))
        if rendered not in result:
            result.append(rendered)
    return result


def sources_tail(artifacts: Any, *, already_cited: bool = False) -> str:
    """Pied de réponse : citations cliquables, même si le modèle a déjà écrit une ligne « Source »."""
    links = getattr(artifacts, "citation_links", {}) or {}
    citations = document_citations(artifacts.citations)
    if not citations:
        return ""
    if not already_cited:
        return "\n\nSource : " + " ; ".join(linked_sources(artifacts))
    per_document: dict[str, str] = {}
    for citation in citations:
        url = links.get(citation)
        if url and url not in per_document:
            per_document[url] = source_markdown(citation, url)
    return "\n\n📄 Procédure complète : " + " ; ".join(per_document.values()) if per_document else ""