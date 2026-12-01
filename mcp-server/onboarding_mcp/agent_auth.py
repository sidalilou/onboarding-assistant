"""Agent hébergé → MCP : identité de l'utilisateur dans un en-tête signé, posé par le code de l'agent.

Le jeton Entra prouve que l'appelant est l'agent (appid/oid de son identité, vérifiés par `EntraTokenVerifier`).
L'en-tête `X-Onboarding-User` dit pour quel utilisateur Teams il agit :

    v1;oid=<uuid>;ts=<epoch>;nonce=<hex>;sig=<hmac-sha256 hex>

La signature couvre l'OID, l'horodatage, le nonce, la méthode, le chemin et l'empreinte du corps JSON-RPC :
elle ne peut servir ni pour un autre appel d'outil, ni deux fois (nonce mémorisé pendant la fenêtre de validité),
ni au-delà de 2 minutes. La clé est dérivée de la clé du pont Copilot (séparation de domaine, aucun nouveau secret).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import threading
import time
from typing import Any

log = logging.getLogger(__name__)
HEADER = 'x-onboarding-user'
MAX_SKEW = 120
MAX_BODY = 262144
SCOPE_KEY = 'onboarding_user'
FIELD = re.compile(r'^v1;oid=([0-9a-f-]{36});ts=(\d{1,12});nonce=([0-9a-f]{16,64});sig=([0-9a-f]{64})$')
UUID = re.compile('^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')


def derive_key(master: bytes) -> bytes:
    """Doit rester identique à `agent.itsm_mcp.derive_key` (vérifié par les tests)."""
    return hmac.new(master, b'onboarding-mcp-user-header-v1', hashlib.sha256).digest()


def canonical(oid: str, ts: int, nonce: str, method: str, path: str, body: bytes) -> bytes:
    return '\n'.join(('v1', oid, str(ts), nonce, method.upper(), path, hashlib.sha256(body).hexdigest())).encode()


def signature(key: bytes, oid: str, ts: int, nonce: str, method: str, path: str, body: bytes) -> str:
    return hmac.new(key, canonical(oid, ts, nonce, method, path, body), hashlib.sha256).hexdigest()


class UserHeaderError(Exception):
    pass


class UserHeaderVerifier:
    def __init__(self, key: bytes, *, max_skew: int = MAX_SKEW) -> None:
        if len(key) < 32:
            raise ValueError('Clé de signature trop courte.')
        self.key, self.max_skew = key, max_skew
        self._seen: dict[str, float] = {}
        self._lock = threading.Lock()

    def verify(self, value: str, method: str, path: str, body: bytes, now: float | None = None) -> str:
        match = FIELD.match(value or '')
        if not match:
            raise UserHeaderError('malformed')
        oid, ts, nonce, sig = match.group(1), int(match.group(2)), match.group(3), match.group(4)
        if not UUID.match(oid):
            raise UserHeaderError('malformed')
        now = time.time() if now is None else now
        if abs(now - ts) > self.max_skew:
            raise UserHeaderError('expired')
        if not hmac.compare_digest(signature(self.key, oid, ts, nonce, method, path, body), sig):
            raise UserHeaderError('bad_signature')
        with self._lock:
            # Mémoire du réplica (une seule réplique sur ACA) ; purge des nonces hors fenêtre.
            for seen, expiry in list(self._seen.items()):
                if expiry < now:
                    del self._seen[seen]
            if nonce in self._seen:
                raise UserHeaderError('replayed')
            self._seen[nonce] = now + 2 * self.max_skew
        return oid


class SignedUserMiddleware:
    """ASGI : vérifie l'en-tête signé s'il est présent (sinon rien) et expose l'OID dans `scope['state']`.

    Un en-tête présent mais invalide est refusé immédiatement (401), avant toute exécution d'outil.
    """

    def __init__(self, app: Any, verifier: UserHeaderVerifier) -> None:
        self.app, self.verifier = app, verifier

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        headers = dict(scope.get('headers') or [])
        raw = headers.get(HEADER.encode())
        state = scope.setdefault('state', {})
        state.pop(SCOPE_KEY, None)
        if raw is None:
            return await self.app(scope, receive, send)
        chunks, size, more = [], 0, True
        while more:
            message = await receive()
            if message['type'] == 'http.disconnect':
                return
            chunk = message.get('body', b'')
            size += len(chunk)
            if size > MAX_BODY:
                return await _reject(send, 413, 'too_large')
            chunks.append(chunk)
            more = message.get('more_body', False)
        body = b''.join(chunks)
        try:
            oid = self.verifier.verify(raw.decode('latin-1'), scope['method'], scope['path'], body)
        except UserHeaderError as exc:
            log.warning('agent_user_header_rejected: %s', exc)
            return await _reject(send, 401, 'invalid_user_header')
        state[SCOPE_KEY] = oid
        sent = False

        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {'type': 'http.request', 'body': body, 'more_body': False}
            return await receive()

        return await self.app(scope, replay, send)


async def _reject(send, status: int, code: str) -> None:
    payload = json.dumps({'error': code}).encode()
    await send({'type': 'http.response.start', 'status': status,
                'headers': [(b'content-type', b'application/json'), (b'content-length', str(len(payload)).encode())]})
    await send({'type': 'http.response.body', 'body': payload})
