"""Secrets de configuration : variable d'environnement, sinon Key Vault avec l'identité de l'agent.

`<NOM>` garde la priorité (démo, exécution locale). En mode entreprise, `<NOM>_SECRET_URI` désigne le
secret Key Vault (sortie Bicep, sans valeur) : la valeur est lue au démarrage avec l'identité de l'agent,
qui ne dispose du rôle « Key Vault Secrets User » que sur ce secret.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

KEY_VAULT_SCOPE = "https://vault.azure.net/.default"
KEY_VAULT_API_VERSION = "7.5"
# Le jeton d'accès n'est présenté qu'à un coffre Azure (clouds publics et souverains).
_VAULT_SUFFIXES = (".vault.azure.net", ".vault.azure.cn", ".vault.usgovcloudapi.net")


class SecretError(RuntimeError):
    """Secret introuvable ou URI refusée (message sans valeur sensible)."""


def _default_token() -> str:
    from azure.identity import DefaultAzureCredential

    return DefaultAzureCredential().get_token(KEY_VAULT_SCOPE).token


def _check_uri(uri: str) -> str:
    parts = urlsplit(uri)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host.endswith(_VAULT_SUFFIXES) or not parts.path.startswith("/secrets/"):
        raise SecretError("URI de secret Key Vault invalide")
    return f"https://{host}{parts.path.rstrip('/')}"


def resolve_secret(
    name: str,
    env: Mapping[str, str] | None = None,
    *,
    token_provider: Callable[[], str] | None = None,
    transport: Any = None,
    timeout: float = 10.0,
) -> str:
    """Valeur de `name`, ou du secret désigné par `name`_SECRET_URI ; chaîne vide si aucun des deux."""
    env = os.environ if env is None else env
    value = (env.get(name) or "").strip()
    if value:
        return value
    uri = (env.get(f"{name}_SECRET_URI") or "").strip()
    if not uri:
        return ""
    url = _check_uri(uri)
    import httpx

    token = (token_provider or _default_token)()
    with httpx.Client(timeout=timeout, transport=transport, follow_redirects=False) as client:
        response = client.get(url, params={"api-version": KEY_VAULT_API_VERSION},
                              headers={"Authorization": f"Bearer {token}"})
    if response.status_code != 200:
        raise SecretError(f"Lecture du secret {name} refusée (HTTP {response.status_code})")
    secret = str(response.json().get("value") or "").strip()
    if not secret:
        raise SecretError(f"Secret {name} vide")
    return secret
