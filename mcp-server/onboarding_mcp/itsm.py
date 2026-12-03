"""Adaptateurs ITSM du microservice MCP : le microservice est le seul détenteur de l'accès au ticketing.

- `MockItsmAdapter` : bouchon fictif (contrat anonymisé `mock_api`) exécuté en mémoire du processus, état persisté
  par `case_store` (Blob Storage via identité managée). Aucun port réseau n'accepte `X-User-Object-Id`.
- `TargetItsmAdapter` : emplacement de l'adaptateur cible de l'outil ITSM cible (HTTPS via le hub vers le site).
  Son authentification n'est pas encore connue : jeton Bearer d'un compte de service (secret Key Vault) ou OAuth Entra
  (jeton applicatif de l'identité managée). La correspondance des opérations reste à écrire.

Toutes les opérations reçoivent l'OID déjà vérifié par le serveur MCP ; aucune ne l'accepte d'un modèle.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import quote

import httpx
from mock_api.app import create_app
from mock_api.pilot_case import PilotCase
from mock_api.store import ApiError, Store, User, parse_user_aliases

log = logging.getLogger(__name__)
LOCAL = 'http://itsm.internal'

# opération → (méthode, gabarit de chemin, écriture avec jeton anti-falsification)
OPERATIONS: dict[str, tuple[str, str, bool]] = {
    'session': ('GET', '/api/me', False),
    'categories': ('GET', '/api/categories', False),
    'people': ('GET', '/api/people', False),
    'list_tickets': ('GET', '/api/tickets', False),
    'ticket': ('GET', '/api/tickets/{ticket_id}', False),
    'create_request': ('POST', '/api/tickets', True),
    'comment': ('POST', '/api/tickets/{ticket_id}/comments', True),
    'update_ticket': ('PATCH', '/api/tickets/{ticket_id}', True),
    'update_task': ('PATCH', '/api/tickets/{ticket_id}/tasks/{task_id}', True),
    'create_onboarding': ('POST', '/api/onboarding', True),
    'propose_handover': ('POST', '/api/tickets/{ticket_id}/handover', True),
    'respond_handover': ('POST', '/api/tickets/{ticket_id}/handover/response', True),
    'ready': ('GET', '/api/health/ready', False),
}


@dataclass(frozen=True)
class ItsmResult:
    status: int
    body: Any


class ItsmAdapter(Protocol):
    def role(self, oid: str) -> str | None: ...
    async def call(self, oid: str, op: str, *, path: dict[str, str] | None = None, query: dict[str, Any] | None = None,
                   body: dict[str, Any] | None = None, idempotency_key: str | None = None) -> ItsmResult: ...
    async def reset(self) -> bool: ...


def role_of(user: User) -> str:
    return 'support' if user.can_support else 'hr' if user.is_hr else 'collaborator'


class MockItsmAdapter:
    """Bouchon de ticketing (données fictives) ; `MCP_USER_ALIASES` associe les OID des testeurs aux profils."""

    def __init__(self, backend: Any, aliases: str | None, *, seed: Store | None = None) -> None:
        self.seed = seed or Store.seeded()
        self.seed.user_aliases = parse_user_aliases(aliases)
        self.backend = backend
        self.pilot = PilotCase(backend)
        self.app = create_app(self.seed, pilot=self.pilot)
        self.transport = httpx.ASGITransport(app=self.app)
        self.base_url = LOCAL

    def role(self, oid: str) -> str | None:
        key = (oid or '').strip().lower()
        if key not in self.seed.user_aliases:
            return None
        try:
            return role_of(self.seed.resolve_user(key, None))
        except ApiError:
            return None

    async def call(self, oid: str, op: str, *, path: dict[str, str] | None = None, query: dict[str, Any] | None = None,
                   body: dict[str, Any] | None = None, idempotency_key: str | None = None) -> ItsmResult:
        method, template, write = OPERATIONS[op]
        url = template.format(**{k: quote(str(v), safe='') for k, v in (path or {}).items()})
        headers = {'X-User-Object-Id': oid}
        params = {k: ('true' if v is True else 'false' if v is False else v)
                  for k, v in (query or {}).items() if v not in (None, '')}
        async with httpx.AsyncClient(base_url=self.base_url, transport=self.transport, trust_env=False,
                                     timeout=30) as http:
            if write:
                session = await http.get('/api/me', headers=headers)
                if session.status_code != 200:
                    return _result(session)
                token = session.json()['csrfToken']
                headers.update({'X-CSRF-TOKEN': token, 'Cookie': f'poc-csrf={token}'})
            if idempotency_key:
                headers['Idempotency-Key'] = idempotency_key
            response = await http.request(method, url, params=params or None, headers=headers,
                                          json=body if write else None)
        return _result(response)

    async def reset(self) -> bool:
        return await self.pilot.reset()


def _result(response: httpx.Response) -> ItsmResult:
    if response.status_code == 204 or not response.content:
        return ItsmResult(response.status_code, None)
    try:
        return ItsmResult(response.status_code, response.json())
    except ValueError:
        return ItsmResult(response.status_code, {'error': 'invalid_response'})


class TargetItsmAdapter:
    """Adaptateur cible (non implémenté) : même interface, appels HTTPS vers l'outil ITSM cible via le hub.

    `auth` : `service_account` (Bearer d'un compte de service lu dans Key Vault) ou `entra` (jeton applicatif de
    l'identité managée pour `scope`). Le rôle de l'utilisateur viendra de l'ITSM (ou d'un groupe Entra).
    """

    def __init__(self, base_url: str, auth: str, *, scope: str | None = None, secret_uri: str | None = None) -> None:
        if not base_url.startswith('https://') or auth not in ('service_account', 'entra'):
            raise ValueError('ITSM cible : URL HTTPS et mode d’authentification (service_account | entra) requis.')
        self.base_url, self.auth, self.scope, self.secret_uri = base_url, auth, scope, secret_uri

    def role(self, oid: str) -> str | None:
        raise NotImplementedError('Correspondance des rôles ITSM à définir.')

    async def call(self, oid: str, op: str, **_: Any) -> ItsmResult:
        raise NotImplementedError(f'Opération ITSM cible « {op} » à implémenter.')

    async def reset(self) -> bool:
        return False
