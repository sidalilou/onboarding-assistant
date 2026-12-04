"""Agent hébergé → microservice MCP (passerelle ITSM) : le ticketing ne vit plus dans l'agent.

`McpItsmTransport` est un transport httpx : le code existant (espaces technicien et RH, outils du collaborateur,
pont Copilot de repli) continue d'appeler les routes `/api/...` du contrat, et chaque route est traduite en appel
d'un outil MCP `itsm_*` nommé (jamais une route générique). Chaque appel porte :

- le jeton Entra de l'identité de l'agent pour l'API du serveur MCP (`ITSM_MCP_SCOPE`) ;
- l'en-tête `X-Onboarding-User` signé (HMAC horodaté, nonce, empreinte du corps), posé par ce code à partir de
  l'en-tête `X-User-Object-Id` que les espaces tirent de l'activité Teams : jamais par le modèle.

Client JSON-RPC minimal (requête `tools/call` sur le transport streamable HTTP sans état) : l'outil MCP de
Microsoft Agent Framework (`MCPStreamableHTTPTool`) exposerait les outils `itsm_*` bruts au modèle et ne signe pas
chaque corps de requête ; il exige en outre `mcp>=2.2`, incompatible avec le SDK du serveur MCP (ADR-007). Le
modèle n'appelle que les outils par rôle de `agent.agentic.tools`, qui passent par ce transport. Reprise bornée :
lectures jusqu'à 3 essais (erreur réseau, 502/503/504), écritures seulement si la requête n'a pas pu partir.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import itertools
import json
import logging
import os
import re
import secrets
import time
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger(__name__)
HEADER = 'X-Onboarding-User'
UUID = re.compile('^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
TokenProvider = Callable[[], Awaitable[str]]
ID = r'([0-9a-fA-F-]{36})'
# (méthode, route du contrat) → outil MCP ; les arguments sont construits par `_arguments`.
ROUTES: tuple[tuple[str, re.Pattern[str], str], ...] = tuple(
    (method, re.compile(f'^{pattern}$'), tool) for method, pattern, tool in (
        ('GET', '/api/me', 'itsm_session'),
        ('GET', '/api/categories', 'itsm_categories'),
        ('GET', '/api/people', 'itsm_people'),
        ('GET', '/api/tickets', 'itsm_list_tickets'),
        ('POST', '/api/tickets', 'itsm_create_request'),
        ('GET', f'/api/tickets/{ID}', 'itsm_ticket'),
        ('PATCH', f'/api/tickets/{ID}', 'itsm_update_ticket'),
        ('POST', f'/api/tickets/{ID}/comments', 'itsm_comment'),
        ('PATCH', f'/api/tickets/{ID}/tasks/{ID}', 'itsm_update_task'),
        ('POST', f'/api/tickets/{ID}/handover', 'itsm_propose_handover'),
        ('POST', f'/api/tickets/{ID}/handover/response', 'itsm_respond_handover'),
        ('POST', '/api/onboarding', 'itsm_create_onboarding'),
        ('GET', '/api/health/ready', 'itsm_ready'),
    ))


READ_TOOLS = frozenset({'itsm_session', 'itsm_categories', 'itsm_people', 'itsm_list_tickets', 'itsm_ticket',
                        'itsm_ready'})
RETRIES = 3
BACKOFF = (0.4, 1.2)
CONNECT_TIMEOUT = 5.0


def derive_key(master: bytes) -> bytes:
    """Doit rester identique à `onboarding_mcp.agent_auth.derive_key` (vérifié par les tests)."""
    return hmac.new(master, b'onboarding-mcp-user-header-v1', hashlib.sha256).digest()


def user_header(key: bytes, oid: str, method: str, path: str, body: bytes, *, ts: int | None = None,
                nonce: str | None = None) -> str:
    ts = int(time.time()) if ts is None else ts
    nonce = nonce or secrets.token_hex(16)
    canonical = '\n'.join(('v1', oid, str(ts), nonce, method.upper(), path, hashlib.sha256(body).hexdigest()))
    sig = hmac.new(key, canonical.encode(), hashlib.sha256).hexdigest()
    return f'v1;oid={oid};ts={ts};nonce={nonce};sig={sig}'


class ItsmUnavailable(Exception):
    """Serveur MCP injoignable, jeton refusé ou réponse illisible."""


class ItsmDenied(Exception):
    """Refus métier du serveur MCP (profil non autorisé, compte hors pilote...)."""


class McpItsmClient:
    def __init__(self, url: str, master_key: bytes, token: TokenProvider, *,
                 transport: httpx.AsyncBaseTransport | None = None, timeout: float = 30) -> None:
        if not url.startswith('https://') and transport is None:
            raise ValueError('URL MCP HTTPS attendue.')
        if len(master_key) < 32:
            raise ValueError('Clé de signature trop courte.')
        self.url, self.path = url, urlsplit(url).path or '/'
        self.key, self._token, self._transport, self.timeout = derive_key(master_key), token, transport, timeout
        self._ids = itertools.count(1)
        self._shared: httpx.AsyncClient | None = None
        self._loop: Any = None

    def _client(self) -> tuple[httpx.AsyncClient, bool]:
        """Client HTTP réutilisé (connexions TLS gardées ouvertes) ; un client par appel si un transport est injecté."""
        timeout = httpx.Timeout(self.timeout, connect=CONNECT_TIMEOUT)
        if self._transport is not None:
            return httpx.AsyncClient(transport=self._transport, timeout=timeout, trust_env=False,
                                     follow_redirects=False), True
        loop = asyncio.get_running_loop()
        if self._shared is None or self._shared.is_closed or self._loop is not loop:
            self._shared = httpx.AsyncClient(timeout=timeout, trust_env=False, follow_redirects=False,
                                             limits=httpx.Limits(max_keepalive_connections=8, keepalive_expiry=60))
            self._loop = loop
        return self._shared, False

    async def _post(self, oid: str, tool: str, arguments: dict[str, Any]) -> httpx.Response:
        """POST JSON-RPC avec reprise bornée : lectures sur erreur réseau ou 5xx, écritures seulement si la requête
        n'a pas pu partir (connexion impossible). Chaque essai porte un en-tête signé neuf (nonce unique)."""
        read = tool in READ_TOOLS
        for attempt in range(1, RETRIES + 1):
            body = json.dumps({'jsonrpc': '2.0', 'id': next(self._ids), 'method': 'tools/call',
                               'params': {'name': tool, 'arguments': arguments}}, separators=(',', ':')).encode()
            headers = {'Authorization': f'Bearer {await self._token()}', 'Content-Type': 'application/json',
                       'Accept': 'application/json, text/event-stream',
                       HEADER: user_header(self.key, oid, 'POST', self.path, body)}
            http, owned = self._client()
            try:
                response = await http.post(self.url, content=body, headers=headers)
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
                error: Exception = exc
            except httpx.HTTPError as exc:
                if not read or attempt == RETRIES:
                    logger.warning('itsm_mcp_unreachable tool=%s attempt=%d: %s', tool, attempt, type(exc).__name__)
                    raise ItsmUnavailable(type(exc).__name__) from exc
                error = exc
            else:
                if response.status_code in (502, 503, 504) and read and attempt < RETRIES:
                    error = ItsmUnavailable(f'http_{response.status_code}')
                else:
                    return response
            finally:
                if owned:
                    await http.aclose()
            if attempt == RETRIES:
                logger.warning('itsm_mcp_unreachable tool=%s attempt=%d: %s', tool, attempt, type(error).__name__)
                raise ItsmUnavailable(type(error).__name__) from error
            logger.info('itsm_mcp_retry tool=%s attempt=%d: %s', tool, attempt, type(error).__name__)
            await asyncio.sleep(BACKOFF[attempt - 1])
        raise ItsmUnavailable('unreachable')

    async def call(self, oid: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if not UUID.match(oid or ''):
            raise ItsmDenied('Identité utilisateur invalide.')
        response = await self._post(oid, tool, arguments)
        if response.status_code != 200:
            logger.warning('itsm_mcp_http_error tool=%s status=%s', tool, response.status_code)
            raise ItsmUnavailable(f'http_{response.status_code}')
        payload = _jsonrpc(response)
        if 'error' in payload:
            logger.warning('itsm_mcp_rpc_error tool=%s: %s', tool, str(payload['error'])[:200])
            raise ItsmUnavailable('rpc_error')
        result = payload.get('result') or {}
        text = ' '.join(c.get('text', '') for c in result.get('content') or [] if c.get('type') == 'text')
        if result.get('isError'):
            raise ItsmDenied(re.sub(r'^Error executing tool \w+: ', '', text) or 'Refusé par la passerelle ITSM.')
        data = result.get('structuredContent')
        if data is None:
            try:
                data = json.loads(text)
            except ValueError:
                raise ItsmUnavailable('invalid_result') from None
        if isinstance(data, dict) and set(data) == {'result'}:
            data = data['result']
        if not isinstance(data, dict) or 'status' not in data:
            raise ItsmUnavailable('invalid_result')
        return data


def _jsonrpc(response: httpx.Response) -> dict[str, Any]:
    if response.headers.get('content-type', '').startswith('text/event-stream'):
        for line in response.text.splitlines():
            if line.startswith('data:'):
                return json.loads(line[5:].strip())
        raise ItsmUnavailable('empty_stream')
    try:
        return response.json()
    except ValueError:
        raise ItsmUnavailable('invalid_json') from None


def _flag(value: str | None) -> bool:
    return (value or '').lower() in ('true', '1')


def _arguments(tool: str, ids: tuple[str, ...], request: httpx.Request) -> dict[str, Any]:
    query = request.url.params
    body: dict[str, Any] = json.loads(request.content) if request.content else {}
    if not isinstance(body, dict):
        raise ValueError('Objet JSON attendu.')
    support = _flag(query.get('support'))
    if tool == 'itsm_list_tickets':
        return {'search': query.get('search') or '', 'support': support}
    if tool == 'itsm_ticket':
        return {'ticket_id': ids[0], 'support': support}
    if tool == 'itsm_create_request':
        return {'category_id': body.get('categoryId'), 'title': body.get('title'),
                'description': body.get('description'), 'idempotency_key': request.headers.get('Idempotency-Key')}
    if tool == 'itsm_comment':
        return {'ticket_id': ids[0], 'body': body.get('body'), 'internal': bool(body.get('internal', False)),
                'support': support}
    if tool == 'itsm_update_ticket':
        return {'ticket_id': ids[0], 'expected_version': body.get('expectedVersion'), 'status': body.get('status'),
                'priority': body.get('priority'), 'take_ownership': bool(body.get('takeOwnership', False))}
    if tool == 'itsm_update_task':
        return {'ticket_id': ids[0], 'task_id': ids[1], 'expected_version': body.get('expectedVersion'),
                'done': body.get('done')}
    if tool == 'itsm_propose_handover':
        return {'ticket_id': ids[0], 'expected_version': body.get('expectedVersion'),
                'start_at': body.get('startAt'), 'end_at': body.get('endAt')}
    if tool == 'itsm_respond_handover':
        return {'ticket_id': ids[0], 'expected_version': body.get('expectedVersion'), 'accept': body.get('accept'),
                'note': body.get('note'), 'on_behalf': bool(body.get('onBehalf', False))}
    if tool == 'itsm_create_onboarding':
        return {'arrival': body, 'idempotency_key': request.headers.get('Idempotency-Key')}
    return {}


def _error(status: int, code: str, message: str) -> httpx.Response:
    return httpx.Response(status, json={'error': code, 'message': message})


class McpItsmTransport(httpx.AsyncBaseTransport):
    """Transport httpx : routes du contrat → outils `itsm_*` du serveur MCP, au nom de `X-User-Object-Id`."""

    def __init__(self, client: McpItsmClient) -> None:
        self.client = client

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        await request.aread()
        oid = (request.headers.get('X-User-Object-Id') or '').strip().lower()
        if not UUID.match(oid):
            return _error(401, 'unauthenticated', 'Identité absente.')
        for method, pattern, tool in ROUTES:
            match = pattern.match(request.url.path)
            if match and method == request.method:
                break
        else:
            return _error(404, 'not_found', 'Route hors contrat.')
        try:
            arguments = _arguments(tool, tuple(g.lower() for g in match.groups()), request)
        except ValueError:
            return _error(400, 'invalid_json', 'JSON invalide.')
        try:
            data = await self.client.call(oid, tool, arguments)
        except ItsmDenied as exc:
            return _error(403, 'forbidden', str(exc))
        except ItsmUnavailable:
            return _error(503, 'itsm_unavailable', 'Le ticketing ne répond pas pour le moment.')
        status, body = int(data['status']), data.get('body')
        if body is None:
            return httpx.Response(status)
        return httpx.Response(status, json=body)


class McpPilot:
    """`pilot.reset()` de la démo : outil `itsm_demo_reset`, au nom du technicien du pilote."""

    def __init__(self, client: McpItsmClient, technician_oid: str) -> None:
        self.client, self.technician = client, technician_oid

    async def reset(self) -> bool:
        data = await self.client.call(self.technician, 'itsm_demo_reset', {})
        return bool((data.get('body') or {}).get('removed'))


def agent_token(scope: str) -> TokenProvider:
    """Jeton de l'identité de l'agent (Foundry) pour l'API du serveur MCP ; renouvelé 5 minutes avant expiration."""
    from azure.identity import DefaultAzureCredential

    credential = DefaultAzureCredential()
    cache: dict[str, Any] = {}

    async def token() -> str:
        if cache.get('expires', 0) - 300 < time.time():
            access = await asyncio.to_thread(credential.get_token, scope)
            cache.update(token=access.token, expires=access.expires_on)
        return cache['token']

    return token


def itsm_mode() -> str:
    """`ITSM_MODE` : `mcp` (passerelle ITSM) ou `embedded` (repli : bouchon dans l'agent, `EMBEDDED_MOCK_API=1`)."""
    mode = (os.getenv('ITSM_MODE') or '').strip().lower()
    if not mode:
        return 'mcp' if os.getenv('ITSM_MCP_URL', '').strip() else 'embedded'
    if mode not in ('mcp', 'embedded'):
        raise ValueError('ITSM_MODE attendu : mcp ou embedded.')
    return mode


def client_from_env(master_key: bytes) -> McpItsmClient:
    url = os.environ['ITSM_MCP_URL'].strip()
    scope = (os.getenv('ITSM_MCP_SCOPE') or '').strip()
    if not scope:
        raise ValueError('ITSM_MCP_SCOPE requis (api://<appId de l’API MCP>/.default).')
    return McpItsmClient(url, master_key, agent_token(scope))
