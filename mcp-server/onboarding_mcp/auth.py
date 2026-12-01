"""Validation des jetons Entra ID : délégués (Copilot) et applicatifs de l'agent hébergé (passerelle ITSM)."""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from typing import Any
from uuid import UUID

import anyio
import jwt
from mcp.server.auth.provider import AccessToken

SCOPE = "Tickets.Self"
AGENT = "agent"
log = logging.getLogger(__name__)


def _uuids(values: Iterable[str] | None) -> frozenset[str]:
    return frozenset(str(UUID(v.strip())) for v in values or () if v and v.strip())


class EntraTokenVerifier:
    """Accepte deux formes de jeton v2 émis par le tenant attendu pour cette API (`api://<appId>`) :

    - délégué avec le scope `Tickets.Self` : l'utilisateur est l'OID du jeton (agent déclaratif Copilot) ;
    - applicatif (sans `scp`) de l'identité de l'agent hébergé : `azp`/`appid` dans `agent_app_ids` et, si
      configuré, `oid` dans `agent_object_ids`. Ce jeton n'identifie aucun utilisateur : l'utilisateur vient de
      l'en-tête signé (`agent_auth`), et seuls les outils `itsm_*` l'acceptent.

    Tout autre jeton applicatif est refusé.
    """

    def __init__(self, tenant_id: str, app_id: str, key_resolver: Callable[[str], Any] | None = None, *,
                 agent_app_ids: Iterable[str] | None = None, agent_object_ids: Iterable[str] | None = None) -> None:
        self.tenant_id = str(UUID(tenant_id))
        self.app_id = str(UUID(app_id))
        self.issuer = f"https://login.microsoftonline.com/{self.tenant_id}/v2.0"
        self.audiences = [self.app_id, f"api://{self.app_id}"]
        self.scope_uri = f"api://{self.app_id}/{SCOPE}"
        self.agent_app_ids = _uuids(agent_app_ids)
        self.agent_object_ids = _uuids(agent_object_ids)
        if key_resolver is None:
            client = jwt.PyJWKClient(
                f"https://login.microsoftonline.com/{self.tenant_id}/discovery/v2.0/keys", cache_keys=True, lifespan=3600
            )
            key_resolver = lambda token: client.get_signing_key_from_jwt(token).key  # noqa: E731
        self._key_resolver = key_resolver

    def _decode(self, token: str) -> dict[str, Any]:
        key = self._key_resolver(token)
        return jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            audience=self.audiences,
            issuer=self.issuer,
            options={"require": ["exp", "iat", "aud", "iss", "tid", "oid"]},
            leeway=60,
        )

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            claims = await anyio.to_thread.run_sync(self._decode, token)
        except Exception as exc:  # signature, audience, émetteur, expiration ou JWKS indisponible
            log.info("Jeton refusé : %s", type(exc).__name__)
            return None
        if claims.get("tid") != self.tenant_id:
            log.info("Jeton refusé : tenant inattendu")
            return None
        if "scp" not in claims:
            return self._agent(token, claims)
        scopes = str(claims.get("scp", "")).split()
        if SCOPE not in scopes:
            log.info("Jeton refusé : scope inattendu")
            return None
        return AccessToken(
            token=token,
            client_id=str(claims.get("azp") or claims.get("appid") or ""),
            scopes=[self.scope_uri if s == SCOPE else s for s in scopes],
            expires_at=int(claims["exp"]),
            subject=str(claims["oid"]),
            claims={"oid": claims["oid"], "tid": claims["tid"]},
        )

    def _agent(self, token: str, claims: dict[str, Any]) -> AccessToken | None:
        app = str(claims.get("azp") or claims.get("appid") or "").lower()
        oid = str(claims.get("oid") or "").lower()
        if not self.agent_app_ids or app not in self.agent_app_ids:
            # L'appid n'est pas une donnée personnelle : il aide à diagnostiquer l'identité d'agent attendue.
            log.warning("Jeton applicatif refusé : appid %s non autorisé", app or "absent")
            return None
        if self.agent_object_ids and oid not in self.agent_object_ids:
            log.warning("Jeton applicatif refusé : oid de l'agent non autorisé")
            return None
        return AccessToken(
            token=token,
            client_id=app,
            # Le scope requis par le SDK MCP ; l'accès réel aux outils est décidé par `kind`.
            scopes=[self.scope_uri],
            expires_at=int(claims["exp"]),
            subject=None,
            claims={"kind": AGENT, "appid": app, "oid": oid, "tid": claims["tid"]},
        )
