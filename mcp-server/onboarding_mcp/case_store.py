"""Persistance du bouchon ITSM dans le microservice MCP : Azure Blob Storage (identité managée) ou mémoire (tests).

Interface identique à `mock_api.pilot_case.FoundryCaseBackend` (`transaction`, `reset`) : la concurrence est
gérée par ETag (If-Match / If-None-Match), sans clé de compte. En mode entreprise, le compte de stockage est
joint par endpoint privé ; le nom DNS ne change pas.
"""
from __future__ import annotations

import asyncio
import copy
import json
import re
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
from mock_api.pilot_case import REQUESTS_KEY, TICKET_ID, CaseConflict

STORAGE_SCOPE = 'https://storage.azure.com/.default'
API_VERSION = '2023-11-03'
CONTAINER = re.compile(r'^[a-z0-9](?:[a-z0-9-]{1,61}[a-z0-9])$')
TokenProvider = Callable[[], Awaitable[str]]


class MemoryCaseBackend:
    """Tests et développement local : même sémantique ETag, aucune persistance au redémarrage."""

    persistent = False

    def __init__(self) -> None:
        self.items: dict[str, tuple[int, Any]] = {}
        self._seq = 0
        self._lock = asyncio.Lock()

    def _put(self, key: str, data: Any, etag: int | None) -> None:
        current = self.items.get(key)
        if (etag is None and current is not None) or (etag is not None and (current is None or current[0] != etag)):
            raise CaseConflict
        self._seq += 1
        self.items[key] = (self._seq, json.loads(json.dumps(data, default=str)))

    @asynccontextmanager
    async def transaction(self, key: str = TICKET_ID):
        item = self.items.get(key)
        etag = item[0] if item else None

        async def save(data: dict) -> None:
            async with self._lock:
                self._put(key, data, etag)

        yield (copy.deepcopy(item[1]) if item else None), save

    async def set_if_absent(self, key: str, value: dict[str, Any]) -> bool:
        async with self._lock:
            if key in self.items:
                return False
            self._put(key, value, None)
            return True

    async def reset(self) -> bool:
        removed = TICKET_ID in self.items
        for key in (TICKET_ID, REQUESTS_KEY):
            self.items.pop(key, None)
        return removed


def managed_identity_token(scope: str = STORAGE_SCOPE) -> TokenProvider:
    from azure.identity import DefaultAzureCredential

    credential = DefaultAzureCredential()
    cache: dict[str, Any] = {}

    async def token() -> str:
        if cache.get('expires', 0) - 300 < time.time():
            access = await asyncio.to_thread(credential.get_token, scope)
            cache.update(token=access.token, expires=access.expires_on)
        return cache['token']

    return token


class BlobCaseBackend:
    """Un blob JSON par agrégat (dossier pilote, demandes partagées, marqueurs d'idempotence)."""

    persistent = True

    def __init__(self, endpoint: str, container: str, token: TokenProvider, *,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        if not endpoint.startswith('https://') and transport is None:
            raise ValueError('Point de terminaison Blob HTTPS attendu.')
        if not CONTAINER.match(container):
            raise ValueError('Nom de conteneur Blob invalide.')
        self.base = f"{endpoint.rstrip('/')}/{container}"
        self._token, self._transport = token, transport

    async def _request(self, method: str, name: str, *, headers: dict[str, str] | None = None,
                       content: bytes | None = None) -> httpx.Response:
        async with httpx.AsyncClient(transport=self._transport, timeout=15, trust_env=False) as http:
            return await http.request(method, f'{self.base}/{name}.json', content=content, headers={
                'Authorization': f'Bearer {await self._token()}', 'x-ms-version': API_VERSION, **(headers or {})})

    async def _get(self, name: str) -> tuple[Any, str | None]:
        response = await self._request('GET', name)
        if response.status_code == 404:
            return None, None
        response.raise_for_status()
        etag = response.headers.get('ETag')
        if not etag:
            raise RuntimeError('ETag de stockage absent.')
        return response.json(), etag

    async def _put(self, name: str, data: Any, etag: str | None) -> bool:
        condition = {'If-Match': etag} if etag else {'If-None-Match': '*'}
        response = await self._request('PUT', name, content=json.dumps(data, default=str).encode(), headers={
            'x-ms-blob-type': 'BlockBlob', 'Content-Type': 'application/json', **condition})
        if response.status_code in (409, 412):
            return False
        response.raise_for_status()
        return True

    @asynccontextmanager
    async def transaction(self, key: str = TICKET_ID):
        value, etag = await self._get(key)

        async def save(data: dict) -> None:
            if not await self._put(key, data, etag):
                raise CaseConflict

        yield value, save

    async def set_if_absent(self, key: str, value: dict[str, Any]) -> bool:
        return await self._put('once/' + key.replace(':', '_'), value, None)

    async def reset(self) -> bool:
        removed = False
        for key in (TICKET_ID, REQUESTS_KEY):
            response = await self._request('DELETE', key)
            if response.status_code not in (202, 404):
                response.raise_for_status()
            removed = removed or (key == TICKET_ID and response.status_code == 202)
        return removed

    async def ping(self) -> bool:
        """Sonde de disponibilité : lecture conditionnelle d'un blob (404 = accessible, rien de stocké)."""
        response = await self._request('HEAD', TICKET_ID)
        return response.status_code in (200, 404)


class CosmosCaseBackend:
    """Variante Azure Cosmos DB (API NoSQL, serverless) : un document par agrégat, ETag natif, Entra uniquement.

    REST direct (aucune dépendance) : en-tête `type=aad`, rôle de données « Cosmos DB Built-in Data Contributor ».
    Retenue quand une stratégie impose de couper l'accès public des comptes de stockage et que le serveur MCP n'est
    pas encore intégré à un VNet (environnement de démo public).
    """

    persistent = True

    def __init__(self, endpoint: str, database: str, container: str, token: TokenProvider, *,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        if not endpoint.startswith('https://') and transport is None:
            raise ValueError('Point de terminaison Cosmos DB HTTPS attendu.')
        self.base = f"{endpoint.rstrip('/')}/dbs/{database}/colls/{container}/docs"
        self._token, self._transport = token, transport

    async def _request(self, method: str, key: str | None, *, headers: dict[str, str] | None = None,
                       body: Any = None) -> httpx.Response:
        from email.utils import formatdate
        from urllib.parse import quote

        url = self.base if key is None else f'{self.base}/{quote(key, safe="")}'
        sig = quote(f'type=aad&ver=1.0&sig={await self._token()}', safe='')
        async with httpx.AsyncClient(transport=self._transport, timeout=15, trust_env=False) as http:
            return await http.request(method, url, json=body, headers={
                'Authorization': sig, 'x-ms-version': '2018-12-31', 'x-ms-date': formatdate(usegmt=True).lower(),
                'x-ms-documentdb-partitionkey': json.dumps([key or body['id']]), **(headers or {})})

    async def _get(self, key: str) -> tuple[Any, str | None]:
        response = await self._request('GET', key)
        if response.status_code == 404:
            return None, None
        response.raise_for_status()
        doc = response.json()
        if not doc.get('_etag'):
            raise RuntimeError('ETag de stockage absent.')
        return doc['data'], doc['_etag']

    async def _put(self, key: str, data: Any, etag: str | None) -> bool:
        doc = {'id': key, 'pk': key, 'data': json.loads(json.dumps(data, default=str))}
        if etag is None:
            response = await self._request('POST', None, body=doc)
        else:
            response = await self._request('PUT', key, body=doc, headers={'If-Match': etag})
        if response.status_code in (409, 412):
            return False
        response.raise_for_status()
        return True

    @asynccontextmanager
    async def transaction(self, key: str = TICKET_ID):
        value, etag = await self._get(key)

        async def save(data: dict) -> None:
            if not await self._put(key, data, etag):
                raise CaseConflict

        yield value, save

    async def set_if_absent(self, key: str, value: dict[str, Any]) -> bool:
        return await self._put(key, value, None)

    async def reset(self) -> bool:
        removed = False
        for key in (TICKET_ID, REQUESTS_KEY):
            response = await self._request('DELETE', key)
            if response.status_code not in (204, 404):
                response.raise_for_status()
            removed = removed or (key == TICKET_ID and response.status_code == 204)
        return removed

    async def ping(self) -> bool:
        response = await self._request('GET', TICKET_ID)
        return response.status_code in (200, 404)
