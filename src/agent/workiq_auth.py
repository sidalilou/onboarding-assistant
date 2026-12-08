"""Jeton délégué Work IQ sans toolbox Foundry : code d'autorisation + PKCE, refresh token chiffré.

Parcours (mode `WORKIQ_MODE=direct`) :
1. l'agent n'a pas de jeton pour l'utilisateur du tour : il mémorise un nonce et affiche un lien « Se connecter »
   vers `<WORKIQ_AUTH_BASE_URL>/workiq/login?state=...` ; le `state` est signé (HMAC), lié à l'OID et au tenant
   du tour, et expire après 10 minutes ;
2. le serveur MCP (ACA) vérifie le `state`, redirige vers Entra (code + PKCE S256, vérificateur dérivé du `state`),
   échange le code en client confidentiel, contrôle que le compte connecté est bien celui du `state`, chiffre le
   refresh token (AES-GCM, OID en données associées) et le relaie par l'invocation signée `copilot_bridge` ;
3. l'agent consomme le nonce (usage unique) et stocke le jeton chiffré dans le stockage Foundry de l'agent ;
4. à chaque appel Work IQ, l'agent échange ce refresh token contre un jeton d'accès de l'utilisateur
   (droits délégués), mis en cache en mémoire jusqu'à son expiration.

Les clés (signature du `state`, PKCE, chiffrement) sont dérivées de la clé du pont Copilot, déjà partagée entre
l'agent et le serveur MCP (Key Vault en mode entreprise). Le secret client n'est jamais journalisé.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from contextvars import ContextVar
from typing import Any, Callable
from urllib.parse import urlencode

import httpx

logger = logging.getLogger(__name__)

LOGIN_HOST = 'https://login.microsoftonline.com'
WORKIQ_SERVER_URL = 'https://workiq.svc.cloud.microsoft/mcp'
# Work IQ (application Microsoft) et Agent Tools (serveurs MCP Microsoft 365).
WORKIQ_SCOPE = 'api://workiq.svc.cloud.microsoft/.default'
CALENDAR_SCOPE = 'api://ea9ffc3e-8a23-4a7d-836d-234d7c7565c1/McpServers.Calendar.All'
MAIL_SCOPE = 'api://ea9ffc3e-8a23-4a7d-836d-234d7c7565c1/McpServers.Mail.All'
STATE_TTL = 600
REFRESH_MARGIN = 120
UUID = re.compile('[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
NONCE = re.compile('[0-9a-f]{32}')
MAX_STATE = 1024

# Utilisateur du tour Teams en cours (OID, tenant), posé après vérification de l'identité de l'activité.
current_user: ContextVar[tuple[str, str] | None] = ContextVar('workiq_user', default=None)


def bind_user(object_id: str, tenant_id: str) -> None:
    current_user.set((object_id.lower(), tenant_id.lower()))


class StateError(Exception):
    """`state` absent, altéré, expiré ou mal formé : le lien de connexion est refusé."""


def calendar_server_url(tenant_id: str) -> str:
    return f'https://agent365.svc.cloud.microsoft/agents/tenants/{tenant_id}/servers/mcp_CalendarTools'


def mail_server_url(tenant_id: str) -> str:
    return f'https://agent365.svc.cloud.microsoft/agents/tenants/{tenant_id}/servers/mcp_MailTools'


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def derive_key(master: bytes, label: str) -> bytes:
    """Sous-clé dédiée à un usage : une fuite de l'une ne compromet ni les autres ni la signature du pont."""
    return hmac.new(master, f'workiq/{label}'.encode(), hashlib.sha256).digest()


def make_state(master: bytes, oid: str, tid: str, nonce: str, *, now: float | None = None,
               ttl: int = STATE_TTL) -> str:
    body = _b64(json.dumps({'v': 1, 'oid': oid.lower(), 'tid': tid.lower(), 'n': nonce,
                            'exp': int(now or time.time()) + ttl}, sort_keys=True, separators=(',', ':')).encode())
    return f'{body}.{_b64(hmac.new(derive_key(master, "state"), body.encode(), hashlib.sha256).digest())}'


def read_state(master: bytes, state: str, *, now: float | None = None) -> dict[str, Any]:
    if not isinstance(state, str) or len(state) > MAX_STATE or state.count('.') != 1:
        raise StateError('state_format')
    body, sig = state.split('.')
    expected = _b64(hmac.new(derive_key(master, 'state'), body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(expected, sig):
        raise StateError('state_signature')
    try:
        data = json.loads(_unb64(body))
    except ValueError as exc:
        raise StateError('state_format') from exc
    clock = now or time.time()
    if (not isinstance(data, dict) or data.get('v') != 1 or not isinstance(data.get('exp'), int)
            or not UUID.fullmatch(str(data.get('oid'))) or not UUID.fullmatch(str(data.get('tid')))
            or not NONCE.fullmatch(str(data.get('n')))):
        raise StateError('state_format')
    if data['exp'] <= clock or data['exp'] > clock + STATE_TTL + 60:
        raise StateError('state_expired')
    return data


def pkce_verifier(master: bytes, state: str) -> str:
    """Vérificateur PKCE recalculable par le seul détenteur de la clé : aucun stockage entre login et callback."""
    return _b64(hmac.new(derive_key(master, 'pkce'), state.encode(), hashlib.sha256).digest())


def pkce_challenge(verifier: str) -> str:
    return _b64(hashlib.sha256(verifier.encode()).digest())


def seal(master: bytes, plaintext: str, oid: str) -> str:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = secrets.token_bytes(12)
    data = AESGCM(derive_key(master, 'token')).encrypt(nonce, plaintext.encode(), oid.lower().encode())
    return 'v1.' + _b64(nonce + data)


def unseal(master: bytes, sealed: str, oid: str) -> str:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if not isinstance(sealed, str) or not sealed.startswith('v1.') or len(sealed) > 16384:
        raise ValueError('sealed_format')
    raw = _unb64(sealed[3:])
    try:
        return AESGCM(derive_key(master, 'token')).decrypt(raw[:12], raw[12:], oid.lower().encode()).decode()
    except InvalidTag as exc:
        raise ValueError('sealed_invalid') from exc


def jwt_claims(token: str) -> dict[str, Any]:
    """Revendications d'un jeton reçu directement d'Entra en TLS (contrôle de cohérence, pas une validation)."""
    try:
        value = json.loads(_unb64(token.split('.')[1]))
    except (IndexError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def authorize_url(tenant: str, client_id: str, redirect_uri: str, state: str, challenge: str,
                  scope: str = WORKIQ_SCOPE) -> str:
    return f'{LOGIN_HOST}/{tenant}/oauth2/v2.0/authorize?' + urlencode({
        'client_id': client_id, 'response_type': 'code', 'redirect_uri': redirect_uri, 'response_mode': 'query',
        'scope': f'{scope} offline_access openid profile', 'state': state, 'code_challenge': challenge,
        'code_challenge_method': 'S256'})


class DelegatedTokens:
    """Jetons délégués Work IQ par utilisateur : refresh token chiffré en stockage, jetons d'accès en mémoire."""

    def __init__(self, store: Any, master: bytes, *, tenant: str, client_id: str,
                 client_secret: Callable[[], str], auth_base_url: str,
                 transport: httpx.AsyncBaseTransport | None = None, clock: Callable[[], float] = time.time):
        if len(master) < 32:
            raise ValueError('Clé du pont trop courte (32 octets minimum).')
        if not UUID.fullmatch(tenant.lower()) or not client_id or not auth_base_url.startswith('https://'):
            raise ValueError('Mode Work IQ direct : tenant, WORKIQ_CLIENT_ID et WORKIQ_AUTH_BASE_URL (https) requis.')
        self.store, self.master, self.tenant, self.client_id = store, master, tenant.lower(), client_id
        self._secret, self.auth_base_url = client_secret, auth_base_url.rstrip('/')
        self._transport, self._clock = transport, clock
        self._cache: dict[tuple[str, str], tuple[str, float]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    @staticmethod
    def _key(oid: str) -> str:
        return f'workiq-token:{oid}'

    @staticmethod
    def _pending_key(oid: str) -> str:
        return f'workiq-pending:{oid}'

    async def login_url(self, oid: str, tid: str) -> str:
        """Lien « Se connecter » : nonce à usage unique mémorisé, `state` signé de 10 minutes."""
        now = self._clock()
        pending = await self.store.get(self._pending_key(oid)) or {}
        # Plusieurs refus dans le même tour (agenda puis recherche) : le lien déjà affiché reste valable.
        if NONCE.fullmatch(str(pending.get('nonce'))) and float(pending.get('exp', 0)) - now > STATE_TTL / 2:
            nonce, issued = pending['nonce'], float(pending['exp']) - STATE_TTL
        else:
            nonce, issued = secrets.token_hex(16), now
            await self.store.set(self._pending_key(oid), {'nonce': nonce, 'exp': now + STATE_TTL})
        state = make_state(self.master, oid, tid, nonce, now=issued)
        return f'{self.auth_base_url}/workiq/login?' + urlencode({'state': state})

    async def _consent(self, oid: str, tid: str):
        from .workiq_scheduling import WorkIQConsentRequired

        return WorkIQConsentRequired(await self.login_url(oid, tid))

    async def save(self, oid: str, args: dict[str, Any]) -> dict[str, Any]:
        """Relais du serveur MCP (invocation signée) : consomme le nonce, garde le jeton chiffré tel quel."""
        nonce, sealed, tid = args.get('nonce'), args.get('sealed'), args.get('tid')
        pending = await self.store.get(self._pending_key(oid)) or {}
        if (not isinstance(nonce, str) or not NONCE.fullmatch(nonce) or tid != self.tenant
                or not isinstance(pending.get('nonce'), str) or not hmac.compare_digest(pending['nonce'], nonce)
                or float(pending.get('exp', 0)) <= self._clock()):
            raise PermissionError('workiq_state_rejected')
        await self.store.delete(self._pending_key(oid))
        unseal(self.master, sealed, oid)
        await self.store.set(self._key(oid), {'sealed': sealed, 'at': self._clock()})
        for key in [k for k in self._cache if k[0] == oid]:
            self._cache.pop(key, None)
        return {'stored': True}

    async def forget(self, oid: str) -> None:
        await self.store.delete(self._key(oid))
        for key in [k for k in self._cache if k[0] == oid]:
            self._cache.pop(key, None)

    def invalidate(self, oid: str, scope: str) -> None:
        self._cache.pop((oid, scope), None)

    async def access_token(self, oid: str, tid: str, scope: str) -> str:
        cached = self._cache.get((oid, scope))
        if cached and cached[1] - REFRESH_MARGIN > self._clock():
            return cached[0]
        lock = self._locks.setdefault(oid, asyncio.Lock())
        async with lock:
            cached = self._cache.get((oid, scope))
            if cached and cached[1] - REFRESH_MARGIN > self._clock():
                return cached[0]
            return await self._refresh(oid, tid, scope)

    async def _refresh(self, oid: str, tid: str, scope: str) -> str:
        from .workiq_scheduling import WorkIQUnavailable

        if tid != self.tenant:
            raise WorkIQUnavailable('tenant_mismatch')
        record = await self.store.get(self._key(oid)) or {}
        try:
            refresh = unseal(self.master, record['sealed'], oid) if record.get('sealed') else ''
        except ValueError:
            refresh = ''
        if not refresh:
            raise await self._consent(oid, tid)
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=20, follow_redirects=False) as client:
                response = await client.post(f'{LOGIN_HOST}/{self.tenant}/oauth2/v2.0/token', data={
                    'client_id': self.client_id, 'client_secret': self._secret(), 'grant_type': 'refresh_token',
                    'refresh_token': refresh, 'scope': f'{scope} offline_access'})
        except httpx.HTTPError as exc:
            raise WorkIQUnavailable('token_endpoint_unreachable') from exc
        try:
            body = response.json()
        except ValueError:
            body = {}
        if response.status_code != 200 or not isinstance(body, dict) or not body.get('access_token'):
            error = str((body or {}).get('error') or response.status_code)
            logger.warning('workiq_refresh_failed: %s', error)
            if error in ('invalid_grant', 'interaction_required', 'consent_required', 'login_required'):
                await self.store.delete(self._key(oid))
                raise await self._consent(oid, tid)
            raise WorkIQUnavailable('token_refresh_failed')
        token = body['access_token']
        claims = jwt_claims(token)
        if str(claims.get('oid', oid)).lower() != oid or str(claims.get('tid', tid)).lower() != tid:
            await self.store.delete(self._key(oid))
            raise WorkIQUnavailable('identity_mismatch')
        if body.get('refresh_token'):
            await self.store.set(self._key(oid), {'sealed': seal(self.master, body['refresh_token'], oid),
                                                  'at': self._clock()})
        self._cache[(oid, scope)] = (token, self._clock() + int(body.get('expires_in') or 300))
        return token


def direct_tokens_from_env(store: Any, master: bytes, env: dict[str, str] | None = None) -> DelegatedTokens:
    """Configuration du mode direct : secret client en variable (démo) ou dans Key Vault (mode entreprise)."""
    from .secret_store import resolve_secret

    env = os.environ if env is None else env
    secret = resolve_secret('WORKIQ_CLIENT_SECRET', env)
    if not secret:
        raise ValueError('WORKIQ_CLIENT_SECRET ou WORKIQ_CLIENT_SECRET_SECRET_URI requis en mode direct.')
    return DelegatedTokens(store, master, tenant=(env.get('EXPECTED_TENANT_ID') or '').strip(),
                           client_id=(env.get('WORKIQ_CLIENT_ID') or '').strip(), client_secret=lambda: secret,
                           auth_base_url=(env.get('WORKIQ_AUTH_BASE_URL') or '').strip())
