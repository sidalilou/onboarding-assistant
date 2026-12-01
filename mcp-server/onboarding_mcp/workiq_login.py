"""Connexion Work IQ du mode direct : page de connexion et de retour (code d'autorisation + PKCE).

- `GET /workiq/login?state=...` : `state` signé par l'agent (OID, tenant, nonce, expiration 10 min) vérifié, puis
  redirection vers Entra avec un défi PKCE S256 dont le vérificateur est dérivé du `state` (aucun stockage) ;
- `GET /workiq/callback?code=...&state=...` : `state` revérifié, code échangé en client confidentiel, compte
  connecté comparé à l'OID et au tenant du `state`, refresh token chiffré (AES-GCM, OID en données associées) puis
  relayé à l'agent par l'invocation signée `copilot_bridge` (op `workiq_token`). Aucun jeton n'est affiché ni
  journalisé ; le nonce est consommé par l'agent (usage unique).

Les primitives doivent rester identiques à `agent.workiq_auth` (vérifié par les tests).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import logging
import re
import secrets
import time
from typing import Any
from urllib.parse import urlencode

import httpx
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

log = logging.getLogger(__name__)
LOGIN_HOST = 'https://login.microsoftonline.com'
WORKIQ_SCOPE = 'api://workiq.svc.cloud.microsoft/.default'
STATE_TTL = 600
MAX_STATE = 1024
UUID = re.compile('[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
NONCE = re.compile('[0-9a-f]{32}')
HEADERS = {'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer', 'X-Content-Type-Options': 'nosniff',
           'Content-Security-Policy': "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"}


class StateError(Exception):
    pass


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def derive_key(master: bytes, label: str) -> bytes:
    return hmac.new(master, f'workiq/{label}'.encode(), hashlib.sha256).digest()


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
    return _b64(hmac.new(derive_key(master, 'pkce'), state.encode(), hashlib.sha256).digest())


def pkce_challenge(verifier: str) -> str:
    return _b64(hashlib.sha256(verifier.encode()).digest())


def seal(master: bytes, plaintext: str, oid: str) -> str:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = secrets.token_bytes(12)
    data = AESGCM(derive_key(master, 'token')).encrypt(nonce, plaintext.encode(), oid.lower().encode())
    return 'v1.' + _b64(nonce + data)


def jwt_claims(token: str) -> dict[str, Any]:
    try:
        value = json.loads(_unb64(token.split('.')[1]))
    except (IndexError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def page(title: str, message: str, status: int = 200) -> HTMLResponse:
    body = (f'<!doctype html><html lang="fr"><head><meta charset="utf-8"><title>{html.escape(title)}</title>'
            '<meta name="viewport" content="width=device-width, initial-scale=1"></head>'
            '<body style="font-family:Segoe UI,Arial,sans-serif;max-width:36rem;margin:3rem auto;padding:0 1rem">'
            f'<h1 style="font-size:1.3rem">{html.escape(title)}</h1><p>{html.escape(message)}</p></body></html>')
    return HTMLResponse(body, status_code=status, headers=HEADERS)


def register_workiq_login(mcp: Any, *, bridge: Any, master: bytes, tenant_id: str, client_id: str,
                          client_secret: str, base_url: str, scope: str = WORKIQ_SCOPE,
                          transport: httpx.AsyncBaseTransport | None = None) -> None:
    redirect_uri = base_url.rstrip('/') + '/workiq/callback'
    tenant = tenant_id.lower()

    def checked(request: Request) -> tuple[str, dict[str, Any]]:
        state = request.query_params.get('state', '')
        data = read_state(master, state)
        if data['tid'] != tenant:
            raise StateError('state_tenant')
        return state, data

    @mcp.custom_route('/workiq/login', methods=['GET'])
    async def login(request: Request) -> Response:
        try:
            state, _ = checked(request)
        except StateError as exc:
            log.warning('workiq_login_refused: %s', exc)
            return page('Lien expiré', 'Ce lien de connexion est expiré ou invalide. Revenez dans Teams et '
                                       'relancez la demande pour obtenir un nouveau lien.', 400)
        url = f'{LOGIN_HOST}/{tenant}/oauth2/v2.0/authorize?' + urlencode({
            'client_id': client_id, 'response_type': 'code', 'redirect_uri': redirect_uri, 'response_mode': 'query',
            'scope': f'{scope} offline_access openid profile', 'state': state,
            'code_challenge': pkce_challenge(pkce_verifier(master, state)), 'code_challenge_method': 'S256'})
        return RedirectResponse(url, status_code=302, headers=HEADERS)

    @mcp.custom_route('/workiq/callback', methods=['GET'])
    async def callback(request: Request) -> Response:
        try:
            state, data = checked(request)
        except StateError as exc:
            log.warning('workiq_callback_refused: %s', exc)
            return page('Lien expiré', 'Ce lien de connexion est expiré ou invalide. Relancez la demande dans Teams.',
                        400)
        if request.query_params.get('error'):
            log.warning('workiq_callback_error: %s', request.query_params.get('error', '')[:80])
            return page('Connexion annulée', 'La connexion à Work IQ n’a pas abouti. Vous pouvez fermer cet onglet '
                                             'et réessayer depuis Teams.', 400)
        code = request.query_params.get('code', '')
        if not code or len(code) > 4096:
            return page('Connexion incomplète', 'Réponse de connexion invalide. Relancez la demande dans Teams.', 400)
        try:
            async with httpx.AsyncClient(transport=transport, timeout=20, follow_redirects=False) as client:
                response = await client.post(f'{LOGIN_HOST}/{tenant}/oauth2/v2.0/token', data={
                    'client_id': client_id, 'client_secret': client_secret, 'grant_type': 'authorization_code',
                    'code': code, 'redirect_uri': redirect_uri, 'code_verifier': pkce_verifier(master, state),
                    'scope': f'{scope} offline_access openid profile'})
            tokens = response.json() if response.status_code == 200 else {}
        except (httpx.HTTPError, ValueError) as exc:
            log.warning('workiq_code_exchange_failed: %s', type(exc).__name__)
            tokens = {}
        refresh = tokens.get('refresh_token') if isinstance(tokens, dict) else None
        if not isinstance(refresh, str) or not refresh:
            log.warning('workiq_code_exchange_refused')
            return page('Connexion impossible', 'Entra n’a pas délivré de jeton. Relancez la demande dans Teams.', 502)
        # Le compte connecté doit être celui du tour Teams qui a produit le lien (pas de jeton croisé).
        claims = jwt_claims(tokens.get('id_token') or '') or jwt_claims(tokens.get('access_token') or '')
        if str(claims.get('oid', '')).lower() != data['oid'] or str(claims.get('tid', '')).lower() != data['tid']:
            log.warning('workiq_callback_identity_mismatch')
            return page('Compte différent', 'Connectez-vous avec le même compte professionnel que dans Teams, puis '
                                            'relancez la demande.', 403)
        try:
            await bridge.call(data['oid'], 'workiq_token', {'nonce': data['n'], 'tid': data['tid'],
                                                           'sealed': seal(master, refresh, data['oid'])})
        except Exception as exc:  # noqa: BLE001 - message neutre, aucun détail technique affiché
            log.warning('workiq_token_relay_failed: %s', type(exc).__name__)
            return page('Connexion non enregistrée', 'Le lien a expiré ou a déjà servi. Relancez la demande dans '
                                                     'Teams pour obtenir un nouveau lien.', 409)
        return page('Work IQ est connecté', 'Vous pouvez fermer cet onglet, revenir dans Teams et cliquer '
                                            '« Réessayer ».')
