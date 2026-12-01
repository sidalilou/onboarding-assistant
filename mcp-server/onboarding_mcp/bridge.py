"""Client du pont vers l'agent hébergé (invocation `copilot_bridge`) : identité managée + signature HMAC.

L'OID transmis vient uniquement du jeton Entra délégué validé par le serveur MCP, jamais d'un paramètre d'outil.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from mcp.server.fastmcp.exceptions import ToolError

log = logging.getLogger(__name__)
TokenProvider = Callable[[], Awaitable[str]]


def sign(key: bytes, oid: str, op: str, args: dict[str, Any], ts: int) -> str:
    """Doit rester identique à `agent.copilot_bridge.sign` (vérifié par les tests)."""
    payload = json.dumps({'oid': oid, 'op': op, 'args': args, 'ts': ts}, sort_keys=True, separators=(',', ':'),
                         ensure_ascii=False).encode()
    return hmac.new(key, payload, hashlib.sha256).hexdigest()


class AgentBridge:
    def __init__(self, url: str, key: bytes, token: TokenProvider, *,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        if not url.startswith('https://') and transport is None:
            raise ValueError('URL d’invocation HTTPS attendue.')
        self.url, self.key, self._token, self._transport = url, key, token, transport

    async def call(self, oid: str, op: str, args: dict[str, Any]) -> dict[str, Any]:
        ts = int(time.time())
        body = {'task': 'copilot_bridge', 'oid': oid, 'op': op, 'args': args, 'ts': ts,
                'sig': sign(self.key, oid, op, args, ts)}
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=90) as client:
                response = await client.post(self.url, json=body,
                                             headers={'Authorization': f'Bearer {await self._token()}'})
        except httpx.HTTPError as exc:
            log.warning('bridge_unreachable: %s', type(exc).__name__)
            raise ToolError('Le pilote ne répond pas pour le moment. Réessayez dans un instant.') from exc
        try:
            data = response.json()
        except ValueError:
            data = {}
        if response.status_code >= 400 or not isinstance(data, dict) or 'result' not in data:
            log.warning('bridge_error: %s %s', response.status_code, (data or {}).get('error'))
            raise ToolError((data or {}).get('message') or 'Le pilote ne répond pas pour le moment.')
        return data['result']


def managed_identity_token(scope: str = 'https://ai.azure.com/.default') -> TokenProvider:
    from azure.identity import DefaultAzureCredential

    credential = DefaultAzureCredential()

    async def token() -> str:
        return (await asyncio.to_thread(credential.get_token, scope)).token

    return token
