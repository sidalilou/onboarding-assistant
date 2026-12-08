"""Work IQ appelé directement depuis l'agent (sans toolbox Foundry) : MCP streamable HTTP + jeton délégué.

Même interface que `WorkIQScheduler` (ask, availability, invite, block_personal, find_meeting_times,
create_event, send_mail) : les espaces technicien et RH, la recherche et le parcours « Bloquer dans mon agenda » ne
changent pas. Chaque appel porte `Authorization: Bearer <jeton délégué de l'utilisateur du tour>` vers :
- le serveur Work IQ (`https://workiq.svc.cloud.microsoft/mcp`) : fetch et ask (lecture seule) ;
- les serveurs Agenda et Mail d'Agent 365 (`.../servers/mcp_CalendarTools`, `mcp_MailTools`) : FindMeetingTimes,
  CreateEvent, SendEmailWithAttachments.

Aucune permission applicative : sans jeton de l'utilisateur, l'appel lève `WorkIQConsentRequired` avec le lien de
connexion, comme le chemin toolbox.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx

from .workiq_auth import (CALENDAR_SCOPE, MAIL_SCOPE, WORKIQ_SCOPE, WORKIQ_SERVER_URL, DelegatedTokens,
                          calendar_server_url, current_user, mail_server_url)
from .workiq_scheduling import WorkIQScheduler, WorkIQUnavailable

logger = logging.getLogger(__name__)
PROTOCOL_VERSION = '2025-06-18'
MAX_SESSIONS = 256


def _messages(response: httpx.Response) -> list[dict[str, Any]]:
    """Réponse JSON ou flux SSE (`data: {...}`) du transport MCP streamable HTTP."""
    if response.headers.get('content-type', '').startswith('text/event-stream'):
        out, data = [], []
        for line in response.text.splitlines() + ['']:
            if line.startswith('data:'):
                data.append(line[5:].lstrip())
            elif not line.strip() and data:
                try:
                    value = json.loads('\n'.join(data))
                except ValueError:
                    value = None
                if isinstance(value, dict):
                    out.append(value)
                data = []
        return out
    try:
        value = response.json()
    except ValueError:
        return []
    return [v for v in (value if isinstance(value, list) else [value]) if isinstance(v, dict)]


def _reply(response: httpx.Response, rpc_id: int) -> dict[str, Any]:
    for message in _messages(response):
        if message.get('id') == rpc_id and ('result' in message or 'error' in message):
            return message
    raise WorkIQUnavailable('mcp_no_reply')


class DirectWorkIQ(WorkIQScheduler):
    def __init__(self, tokens: DelegatedTokens, *, workiq_url: str = WORKIQ_SERVER_URL, calendar_url: str = '',
                 shared_calendars: tuple[str, ...] = (), workiq_scope: str = WORKIQ_SCOPE,
                 calendar_scope: str = CALENDAR_SCOPE, transport: httpx.AsyncBaseTransport | None = None,
                 mail_url: str = '', mail_scope: str = MAIL_SCOPE):
        calendar_url = calendar_url or calendar_server_url(tokens.tenant)
        mail_url = mail_url or mail_server_url(tokens.tenant)
        for url in (workiq_url, calendar_url, mail_url):
            if not url.startswith('https://') or not url.split('/')[2].endswith('.svc.cloud.microsoft'):
                raise ValueError('Serveur MCP Microsoft 365 attendu (https://*.svc.cloud.microsoft).')
        # Pas d'appel au constructeur parent : il n'accepte que des points MCP de toolbox Foundry.
        self.endpoints, self.endpoint = (workiq_url,), workiq_url
        self.calendar_endpoints, self.calendar_endpoint = (calendar_url,), calendar_url
        self.mail_endpoints, self.mail_endpoint = (mail_url,), mail_url
        self.shared_calendars = self._shared(shared_calendars)
        self._token, self._headers, self._transport = None, None, transport
        self.tokens = tokens
        self._scopes = {workiq_url: workiq_scope, calendar_url: calendar_scope, mail_url: mail_scope}
        # Session MCP par serveur et par utilisateur (le jeton porte l'identité, la session ne se partage pas).
        self._sessions: dict[tuple[str, str], tuple[str, str]] = {}

    def _user(self) -> tuple[str, str]:
        user = current_user.get()
        if user is None:
            raise WorkIQUnavailable('no_user_context')
        return user

    @staticmethod
    def _headers_for(token: str, session: tuple[str, str] | None) -> dict[str, str]:
        headers = {'Authorization': f'Bearer {token}', 'Accept': 'application/json, text/event-stream',
                   'Content-Type': 'application/json'}
        if session:
            if session[0]:
                headers['Mcp-Session-Id'] = session[0]
            headers['MCP-Protocol-Version'] = session[1]
        return headers

    async def _initialize(self, client: httpx.AsyncClient, endpoint: str, token: str) -> tuple[str, str]:
        response = await client.post(endpoint, headers=self._headers_for(token, None), json={
            'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {
                'protocolVersion': PROTOCOL_VERSION, 'capabilities': {},
                'clientInfo': {'name': 'onboarding-assistant', 'version': '1.0'}}})
        self._check(response)
        reply = _reply(response, 1)
        if reply.get('error'):
            raise WorkIQUnavailable('mcp_initialize_failed')
        version = str((reply.get('result') or {}).get('protocolVersion') or PROTOCOL_VERSION)
        session = (response.headers.get('mcp-session-id', ''), version)
        await client.post(endpoint, headers=self._headers_for(token, session),
                          json={'jsonrpc': '2.0', 'method': 'notifications/initialized'})
        return session

    @staticmethod
    def _check(response: httpx.Response) -> None:
        if response.status_code in (401, 403):
            raise PermissionError(response.status_code)
        response.raise_for_status()

    async def _post(self, endpoint: str, tool: str, arguments: dict[str, Any],
                    call_headers: dict[str, str] | None = None) -> dict[str, Any]:
        oid, tid = self._user()
        scope = self._scopes.get(endpoint)
        if scope is None:
            raise WorkIQUnavailable('unknown_endpoint')
        token = await self.tokens.access_token(oid, tid, scope)
        name = tool.split('___', 1)[-1]
        key = (endpoint, oid)
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=60, follow_redirects=False) as client:
                for attempt in (0, 1):
                    session = self._sessions.get(key)
                    if session is None:
                        session = await self._initialize(client, endpoint, token)
                        if len(self._sessions) >= MAX_SESSIONS:
                            self._sessions.clear()
                        self._sessions[key] = session
                    response = await client.post(endpoint, headers=self._headers_for(token, session), json={
                        'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                        'params': {'name': name, 'arguments': arguments}})
                    # Session expirée côté serveur : l'appel n'a pas été traité, une nouvelle session est ouverte.
                    if response.status_code == 404 and session[0] and attempt == 0:
                        self._sessions.pop(key, None)
                        continue
                    self._check(response)
                    return _reply(response, 2)
        except PermissionError as exc:
            # Jeton refusé (révoqué, expiré) : le prochain appel repasse par le refresh token.
            self.tokens.invalidate(oid, scope)
            self._sessions.pop(key, None)
            logger.warning('workiq_direct_unauthorized: %s', exc)
            raise WorkIQUnavailable('unauthorized') from None
        raise WorkIQUnavailable('mcp_session_lost')


def direct_scheduler(tokens: DelegatedTokens, env: dict[str, str], shared: tuple[str, ...] = ()) -> DirectWorkIQ:
    return DirectWorkIQ(tokens, workiq_url=(env.get('WORKIQ_SERVER_URL') or WORKIQ_SERVER_URL).strip(),
                        calendar_url=(env.get('WORKIQ_CALENDAR_SERVER_URL') or '').strip(), shared_calendars=shared,
                        workiq_scope=(env.get('WORKIQ_SCOPE') or WORKIQ_SCOPE).strip(),
                        calendar_scope=(env.get('WORKIQ_CALENDAR_SCOPE') or CALENDAR_SCOPE).strip(),
                        mail_url=(env.get('WORKIQ_MAIL_SERVER_URL') or '').strip(),
                        mail_scope=(env.get('WORKIQ_MAIL_SCOPE') or MAIL_SCOPE).strip())
