"""Lecture des secrets : variable d'environnement prioritaire, sinon Key Vault avec l'identité de l'agent."""

from __future__ import annotations

import httpx
import pytest

from agent.secret_store import SecretError, resolve_secret

URI = "https://kv-exemple.vault.azure.net/secrets/copilot-bridge-key"


def vault(status: int = 200, value: str = "ab" * 32, seen: list[httpx.Request] | None = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, json={"value": value} if status == 200 else {"error": {}})

    return httpx.MockTransport(handler)


def test_environment_value_wins_without_vault_call():
    seen: list[httpx.Request] = []
    env = {"COPILOT_BRIDGE_KEY": " cafe ", "COPILOT_BRIDGE_KEY_SECRET_URI": URI}
    assert resolve_secret("COPILOT_BRIDGE_KEY", env, token_provider=lambda: "t", transport=vault(seen=seen)) == "cafe"
    assert seen == []


def test_nothing_configured_returns_empty():
    assert resolve_secret("COPILOT_BRIDGE_KEY", {}) == ""


def test_vault_secret_read_with_bearer_token():
    seen: list[httpx.Request] = []
    env = {"COPILOT_BRIDGE_KEY_SECRET_URI": URI + "/"}
    value = resolve_secret("COPILOT_BRIDGE_KEY", env, token_provider=lambda: "jeton", transport=vault(seen=seen))
    assert value == "ab" * 32
    assert seen[0].url.host == "kv-exemple.vault.azure.net"
    assert seen[0].url.path == "/secrets/copilot-bridge-key"
    assert seen[0].url.params["api-version"] == "7.5"
    assert seen[0].headers["Authorization"] == "Bearer jeton"


@pytest.mark.parametrize("uri", [
    "http://kv-exemple.vault.azure.net/secrets/x",
    "https://exemple.invalid/secrets/x",
    "https://kv-exemple.vault.azure.net.exemple.invalid/secrets/x",
    "https://kv-exemple.vault.azure.net/keys/x",
])
def test_token_never_sent_outside_key_vault(uri):
    def no_token() -> str:
        raise AssertionError("jeton demandé pour une URI refusée")

    with pytest.raises(SecretError):
        resolve_secret("COPILOT_BRIDGE_KEY", {"COPILOT_BRIDGE_KEY_SECRET_URI": uri}, token_provider=no_token)


@pytest.mark.parametrize(("status", "value"), [(403, ""), (200, "  ")])
def test_denied_or_empty_secret_raises(status, value):
    with pytest.raises(SecretError):
        resolve_secret("COPILOT_BRIDGE_KEY", {"COPILOT_BRIDGE_KEY_SECRET_URI": URI},
                       token_provider=lambda: "t", transport=vault(status, value))
