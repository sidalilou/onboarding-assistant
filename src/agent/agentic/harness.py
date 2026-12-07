"""Agents par profil construits avec le Harness Agent de Microsoft Agent Framework (`create_harness_agent`).

Pourquoi le harness : boucle d'outils bornée, Agent Skills (`SkillsProvider`, chargement progressif des SKILL.md),
compaction du contexte, approbations d'outils et télémétrie OpenTelemetry, sans code d'orchestration maison.
Désactivé volontairement : mémoire fichier (conteneur partagé, données personnelles), recherche web (sources non
validées), outils todo / mode (inutiles dans une conversation Teams), règles d'auto-approbation (aucune écriture ne
doit être approuvée sans clic humain).

Un tour = une session neuve ; l'historique court (8 échanges, 12 h) est rejoué depuis le stockage de l'hôte : un
conteneur redémarré ne perd pas le fil, et une approbation en attente ne reste jamais pendante dans une session.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from ..arrival_parser import long_date
from ..assistant import Reply
from ..telemetry import event
from ..workiq_scheduling import PARIS
from .prompts import COMMON, ROLES, SKILLS
from .tools import DeskToolbox

logger = logging.getLogger(__name__)
SKILLS_DIR = Path(__file__).resolve().parent / 'skills'
SKILL_TOOLS = {'load_skill', 'read_skill_resource'}
HISTORY_TURNS = 8
HISTORY_TTL = 12 * 3600
TURN_TIMEOUT = float(os.getenv('AGENTIC_TURN_TIMEOUT', '75'))
MAX_ITERATIONS = 10
TYPING_EVERY = 4.0
FALLBACK = ('Je n’ai pas pu terminer l’analyse ({reason}). Rien n’a été écrit. Reformulez ou réessayez dans un '
            'instant.')


def history_key(oid: str) -> str:
    return f'agentic-history:{oid}'


class DeskAgent:
    """Agent RH ou technicien : instructions, outils filtrés par rôle et skills propres au profil."""

    def __init__(self, client_factory: Callable[[], Any], store: Any, *, knowledge: Any = None,
                 timeout: float = TURN_TIMEOUT) -> None:
        self._client_factory, self.store, self.knowledge, self.timeout = client_factory, store, knowledge, timeout
        self._client: Any = None
        self._skills: dict[str, Any] = {}

    # ------------------------------------------------------------ montage
    def _chat_client(self) -> Any:
        if self._client is None:
            self._client = self._client_factory()
            config = getattr(self._client, 'function_invocation_configuration', None)
            if isinstance(config, dict):
                config['max_iterations'] = MAX_ITERATIONS
        return self._client

    def _skills_provider(self, role: str) -> Any:
        if role not in self._skills:
            from agent_framework import SkillsProvider

            # Skills internes au dépôt (source de confiance) : lecture sans approbation, aucun script exécutable.
            self._skills[role] = SkillsProvider.from_paths(
                [SKILLS_DIR / name for name in SKILLS[role]], disable_load_skill_approval=True,
                disable_read_skill_resource_approval=True)
        return self._skills[role]

    def build(self, toolbox: DeskToolbox) -> Any:
        from agent_framework import FunctionMiddleware, create_harness_agent, tool

        allowed = toolbox.allowed() | SKILL_TOOLS
        record = toolbox.record

        class RoleGuard(FunctionMiddleware):
            """Défense en profondeur : aucun outil hors de la liste du rôle ne s'exécute, quoi que dise le modèle."""

            async def process(self, context: Any, call_next: Any) -> None:
                name = context.function.name
                if name not in allowed:
                    record.refused.append(name)
                    event('agentic_tool_refused', kind=name)
                    context.result = 'Refusé : outil non autorisé pour ce profil.'
                    return
                if name in SKILL_TOOLS:
                    record.calls.append(f'{name}:{dict(context.arguments or {}).get("skill_name", "")}')
                await call_next()

        tools = [tool(fn, approval_mode='never_require') for fn in toolbox.read_tools()]
        tools += [tool(fn, approval_mode='always_require') for fn in toolbox.write_tools()]
        today = datetime.now(PARIS).date()
        return create_harness_agent(
            self._chat_client(), name=f'accueil-{toolbox.role}', description=f'Assistant {toolbox.role} (POC)',
            harness_instructions='', agent_instructions=COMMON.format(today=long_date(today)) + '\n'
            + ROLES[toolbox.role], tools=tools, skills_provider=self._skills_provider(toolbox.role),
            disable_todo=True, disable_mode=True, disable_file_memory=True, disable_web_search=True,
            disable_tool_auto_approval=True, max_context_window_tokens=200_000, max_output_tokens=6_000,
            middleware=[RoleGuard()], default_options={'store': False})

    # ------------------------------------------------------------ historique
    async def _history(self, oid: str) -> list[tuple[str, str]]:
        try:
            record = await self.store.get(history_key(oid)) or {}
        except Exception:  # noqa: BLE001 — la conversation continue sans historique
            return []
        if time.time() - float(record.get('at', 0)) > HISTORY_TTL:
            return []
        return [(r, t) for r, t in record.get('turns') or [] if r in ('user', 'assistant')][-HISTORY_TURNS * 2:]

    async def _remember(self, oid: str, turns: list[tuple[str, str]], text: str, answer: str) -> None:
        turns = [*turns, ('user', text[:2000]), ('assistant', answer[:4000])][-HISTORY_TURNS * 2:]
        try:
            await self.store.set(history_key(oid), {'turns': [list(t) for t in turns], 'at': time.time()})
        except Exception:  # noqa: BLE001
            logger.warning('agentic_history_unavailable')

    async def forget(self, oid: str) -> None:
        await self.store.delete(history_key(oid))

    async def note(self, oid: str, text: str) -> None:
        """Notification proactive inscrite dans le fil : sert de contexte au tour suivant (« son dossier »)."""
        turns = await self._history(oid)
        turns = [*turns, ('assistant', '[Notification envoyée] ' + text[:1000])][-HISTORY_TURNS * 2:]
        await self.store.set(history_key(oid), {'turns': [list(t) for t in turns], 'at': time.time()})

    # ------------------------------------------------------------ tour
    async def turn(self, desk: Any, role: str, http: Any, identity: Any, text: str,
                   typing: Callable[[], Awaitable[Any]] | None = None) -> tuple[Reply, DeskToolbox]:
        toolbox = DeskToolbox(desk, role, http, identity, knowledge=self.knowledge)
        started = time.monotonic()
        heartbeat = asyncio.create_task(_typing(typing)) if typing else None
        try:
            reply = await asyncio.wait_for(self._run(toolbox, identity.object_id, text), self.timeout)
        except asyncio.TimeoutError:
            event('agentic_timeout', kind=role)
            reply = Reply(FALLBACK.format(reason='délai dépassé'), toolbox.record.cards)
        except Exception as exc:  # noqa: BLE001 — la démo doit toujours répondre
            logger.warning('agentic_turn_failed: %s: %s', type(exc).__name__, str(exc)[:200])
            event('agentic_error', kind=role, code=type(exc).__name__)
            reply = Reply(FALLBACK.format(reason='service du modèle indisponible'), toolbox.record.cards)
        finally:
            if heartbeat:
                heartbeat.cancel()
        logger.info('agentic_turn role=%s ms=%d tools=%s approvals=%s refused=%s', role,
                    int((time.monotonic() - started) * 1000), ','.join(toolbox.record.calls),
                    ','.join(toolbox.record.approvals), ','.join(toolbox.record.refused))
        return reply, toolbox

    async def _run(self, toolbox: DeskToolbox, oid: str, text: str) -> Reply:
        from agent_framework import Message

        history = await self._history(oid)
        agent = self.build(toolbox)
        messages = [Message(r, contents=[t]) for r, t in history] + [Message('user', contents=[text[:2000]])]
        response = await agent.run(messages, session=agent.create_session())
        answer = (response.text or '').strip()
        leads = []
        for request in getattr(response, 'user_input_requests', None) or []:
            call = getattr(request, 'function_call', None)
            if call is None:
                continue
            arguments = call.arguments
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments or '{}')
                except ValueError:
                    arguments = {}
            prepared = await toolbox.approve(call.name, arguments if isinstance(arguments, dict) else {})
            if prepared is not None:
                leads.append(prepared.text)
        if toolbox.record.notes and not leads:
            # Une préparation a été refusée par les contrôles : le modèle l'explique (un seul passage de plus).
            note = '[Note système : préparation refusée par les contrôles — ' + ' ; '.join(toolbox.record.notes) + \
                   '. Explique-le simplement, sans rien inventer, et propose la suite.]'
            retry = await agent.run(messages + [Message('assistant', contents=[answer or '…']),
                                                Message('user', contents=[note])], session=agent.create_session())
            answer = (retry.text or answer).strip()
        if leads:
            cards = '\n'.join(f'- {lead}' for lead in leads)
            answer = (answer + '\n\n' if answer else '') + ('J’ai préparé la carte suivante — rien n’est écrit avant '
                                                           'votre confirmation :\n' if len(leads) == 1 else
                                                           'J’ai préparé ces cartes — rien n’est écrit avant votre '
                                                           'confirmation :\n') + cards
            if toolbox.record.notes:
                answer += '\n\nNon préparé : ' + ' ; '.join(toolbox.record.notes)
        if toolbox.record.consent_url:
            answer += f'\n\n[Connecter Work IQ à votre compte (une seule fois)]({toolbox.record.consent_url})'
        if not answer:
            answer = 'Je n’ai pas obtenu de réponse exploitable. Reformulez votre demande.'
        await self._remember(oid, history, text, answer)
        return Reply(answer, toolbox.record.cards)


async def _typing(send: Callable[[], Awaitable[Any]]) -> None:
    while True:
        try:
            await send()
        except Exception:  # noqa: BLE001 — indicateur facultatif
            return
        await asyncio.sleep(TYPING_EVERY)
