"""Passerelle ITSM : outils `itsm_*` appelés par le code de l'agent hébergé (jamais par un modèle).

Chaque appel exige le jeton applicatif de l'identité de l'agent (`EntraTokenVerifier`, `kind=agent`) ET l'en-tête
utilisateur signé (`agent_auth`). Le rôle vient du ticketing (alias du pilote), jamais de l'agent : opérations
collaborateur pour tous, opérations RH et technicien seulement pour ces rôles. Les notes internes ne sortent
que pour le support. Chaque appel est journalisé (opération, rôle, statut ; pas d'OID ni de contenu).
"""
from __future__ import annotations

import logging
from typing import Any

import httpx
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations

from .agent_auth import SCOPE_KEY
from .auth import AGENT
from .itsm import OPERATIONS

log = logging.getLogger(__name__)
PREFIX = 'itsm_'
COLLABORATOR = frozenset({'session', 'categories', 'list_tickets', 'ticket', 'create_request', 'comment',
                          'respond_handover'})
ROLE_OPS = {
    'collaborator': COLLABORATOR,
    # Les RH déclarent l'arrivée et pilotent la réunion de remise ; aucune étape technique.
    'hr': COLLABORATOR | {'people', 'create_onboarding', 'propose_handover'},
    'support': frozenset(OPERATIONS) | {'demo_reset'},
}
ARRIVAL_FIELDS = ('name', 'arrivalDate', 'department', 'location', 'arrivingUserId', 'managerId')


def is_agent_call() -> bool:
    token = get_access_token()
    return token is not None and (token.claims or {}).get('kind') == AGENT


class GatewayMCP(FastMCP):
    """Chaque appelant ne voit que ses outils : `itsm_*` pour l'agent, les autres pour Copilot."""

    async def list_tools(self):
        tools = await super().list_tools()
        agent = is_agent_call()
        return [t for t in tools if t.name.startswith(PREFIX) == agent]


def sanitize(detail: Any) -> Any:
    """Défense en profondeur : aucune note interne ni synthèse support hors rôle support."""
    if not isinstance(detail, dict):
        return detail
    clean = dict(detail)
    clean['assistantSummary'] = None
    clean['comments'] = [c for c in detail.get('comments') or [] if c.get('visibility') == 'public']
    clean['events'] = [e for e in detail.get('events') or [] if e.get('visibility') == 'public']
    return clean


def register_gateway_tools(mcp: FastMCP, itsm: Any) -> None:
    def caller(ctx: Context, op: str, *, support: bool = False, internal: bool = False) -> tuple[str, str]:
        if not is_agent_call():
            raise ToolError('Outil réservé à l’agent hébergé.')
        request = ctx.request_context.request
        scope = getattr(request, 'scope', None) or {}
        oid = (scope.get('state') or {}).get(SCOPE_KEY)
        if not oid:
            raise ToolError('Identité utilisateur signée absente.')
        role = itsm.role(oid)
        if role is None:
            log.warning('itsm_denied op=%s role=none', op)
            raise ToolError('Votre compte ne fait pas partie du pilote.')
        if op not in ROLE_OPS[role] or (role != 'support' and (support or internal)):
            log.warning('itsm_denied op=%s role=%s', op, role)
            raise ToolError('Opération non autorisée pour votre profil.')
        return oid, role

    async def run(ctx: Context, op: str, *, support: bool = False, internal: bool = False,
                  **kwargs: Any) -> dict[str, Any]:
        oid, role = caller(ctx, op, support=support, internal=internal)
        result = await itsm.call(oid, op, **kwargs)
        body = result.body
        if op == 'ticket' and role != 'support' and result.status == 200:
            body = sanitize(body)
        log.info('itsm_call op=%s role=%s status=%s', op, role, result.status)
        return {'status': result.status, 'body': body}

    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
    write = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)

    @mcp.tool(annotations=read)
    async def itsm_session(ctx: Context) -> dict[str, Any]:
        """Session et rôle de l'utilisateur signé."""
        return await run(ctx, 'session')

    @mcp.tool(annotations=read)
    async def itsm_categories(ctx: Context) -> dict[str, Any]:
        """Catégories de demande."""
        return await run(ctx, 'categories')

    @mcp.tool(annotations=read)
    async def itsm_people(ctx: Context) -> dict[str, Any]:
        """Annuaire fictif du pilote (RH et support)."""
        return await run(ctx, 'people')

    @mcp.tool(annotations=read)
    async def itsm_list_tickets(ctx: Context, search: str = '', support: bool = False) -> dict[str, Any]:
        """Tickets visibles ; `support=true` (file complète) réservé au support."""
        if len(search) > 100:
            raise ToolError('Recherche limitée à 100 caractères.')
        return await run(ctx, 'list_tickets', support=support, query={'search': search, 'support': support or None})

    @mcp.tool(annotations=read)
    async def itsm_ticket(ctx: Context, ticket_id: str, support: bool = False) -> dict[str, Any]:
        """Détail d'un ticket ; notes internes seulement pour le support."""
        return await run(ctx, 'ticket', support=support, path={'ticket_id': ticket_id},
                         query={'support': support or None})

    @mcp.tool(annotations=write)
    async def itsm_create_request(ctx: Context, category_id: str, title: str, description: str,
                                  idempotency_key: str) -> dict[str, Any]:
        """Crée une demande au nom de l'utilisateur signé (rejouée sans doublon pour la même clé)."""
        return await run(ctx, 'create_request', idempotency_key=idempotency_key,
                         body={'categoryId': category_id, 'title': title, 'description': description})

    @mcp.tool(annotations=write)
    async def itsm_comment(ctx: Context, ticket_id: str, body: str, internal: bool = False,
                           support: bool = False) -> dict[str, Any]:
        """Commentaire public ; note interne (`internal=true`) réservée au support."""
        return await run(ctx, 'comment', support=support, internal=internal, path={'ticket_id': ticket_id},
                         query={'support': support or None}, body={'body': body, 'internal': internal})

    @mcp.tool(annotations=write)
    async def itsm_update_ticket(ctx: Context, ticket_id: str, expected_version: int, status: str | None = None,
                                 priority: str | None = None, take_ownership: bool = False) -> dict[str, Any]:
        """Support : statut, priorité, prise en charge."""
        return await run(ctx, 'update_ticket', path={'ticket_id': ticket_id}, body={
            'expectedVersion': expected_version, 'status': status, 'priority': priority,
            'takeOwnership': take_ownership})

    @mcp.tool(annotations=write)
    async def itsm_update_task(ctx: Context, ticket_id: str, task_id: str, expected_version: int,
                               done: bool) -> dict[str, Any]:
        """Support : coche ou décoche une étape d'un dossier d'arrivée."""
        return await run(ctx, 'update_task', path={'ticket_id': ticket_id, 'task_id': task_id},
                         body={'expectedVersion': expected_version, 'done': done})

    @mcp.tool(annotations=write)
    async def itsm_create_onboarding(ctx: Context, arrival: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
        """RH ou support : déclare une arrivée (rejouée sans doublon pour la même clé)."""
        unknown = set(arrival) - set(ARRIVAL_FIELDS)
        if unknown:
            raise ToolError(f'Champs non autorisés : {sorted(unknown)}.')
        return await run(ctx, 'create_onboarding', idempotency_key=idempotency_key, body=dict(arrival))

    @mcp.tool(annotations=write)
    async def itsm_propose_handover(ctx: Context, ticket_id: str, expected_version: int, start_at: str,
                                    end_at: str) -> dict[str, Any]:
        """RH (support en repli) : propose un créneau de remise du PC (jamais une réservation d'agenda)."""
        return await run(ctx, 'propose_handover', path={'ticket_id': ticket_id},
                         body={'expectedVersion': expected_version, 'startAt': start_at, 'endAt': end_at})

    @mcp.tool(annotations=write)
    async def itsm_respond_handover(ctx: Context, ticket_id: str, expected_version: int, accept: bool,
                                    note: str | None = None, on_behalf: bool = False) -> dict[str, Any]:
        """Nouvel arrivant : accepte le créneau proposé ou en demande un autre ; RH : répond pour lui
        (`on_behalf=true`, accord obtenu par téléphone). Le ticketing vérifie le bénéficiaire et le rôle."""
        if note is not None and len(note) > 300:
            raise ToolError('Précision limitée à 300 caractères.')
        body: dict[str, Any] = {'expectedVersion': expected_version, 'accept': accept, 'onBehalf': on_behalf}
        if note:
            body['note'] = note
        return await run(ctx, 'respond_handover', path={'ticket_id': ticket_id}, body=body)

    @mcp.tool(annotations=read)
    async def itsm_ready(ctx: Context) -> dict[str, Any]:
        """Support : disponibilité du ticketing."""
        return await run(ctx, 'ready')

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False))
    async def itsm_demo_reset(ctx: Context) -> dict[str, Any]:
        """Support, démo uniquement : supprime le dossier pilote et les demandes créées pendant la démo."""
        caller(ctx, 'demo_reset')
        removed = await itsm.reset()
        log.info('itsm_call op=demo_reset role=support status=200')
        return {'status': 200, 'body': {'removed': removed}}


class LocalCopilot:
    """Outils Copilot servis par la passerelle : données de l'adaptateur ITSM, notifications Teams par le pont.

    Même interface que `AgentBridge.call` : `register_copilot_tools` ne change pas.
    """

    def __init__(self, itsm: Any, once: Any, bridge: Any = None) -> None:
        from agent.copilot_ops import CopilotOps

        self.bridge = bridge
        self.ops = CopilotOps(itsm.base_url, itsm.transport, once, self._notify if bridge is not None else None)

    async def _notify(self, oid: str, event: dict[str, Any]) -> bool:
        result = await self.bridge.call(oid, 'notify', {'event': event})
        return bool(result.get('notified'))

    async def call(self, oid: str, op: str, args: dict[str, Any]) -> dict[str, Any]:
        from agent.copilot_ops import OpsError

        try:
            result = await self.ops.run(oid, op, args)
        except OpsError as exc:
            log.info('copilot_call op=%s status=%s', op, exc.status)
            raise ToolError(exc.message) from None
        except httpx.HTTPError as exc:
            log.warning('copilot_call op=%s error=%s', op, type(exc).__name__)
            raise ToolError('Le ticketing ne répond pas pour le moment. Réessayez dans un instant.') from None
        log.info('copilot_call op=%s status=200', op)
        return result
