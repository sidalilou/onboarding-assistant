"""Configuration par variables d'environnement (aucun secret : identité managée en Azure)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parents[1]


@dataclass(frozen=True)
class Settings:
    ticketing_api_base_url: str = "http://127.0.0.1:8080"
    foundry_project_endpoint: str | None = None
    model_deployment_name: str | None = None
    applicationinsights_connection_string: str | None = None
    # "scripted" : modèle factice déterministe (local / tests) ; "foundry" : Agent Framework + Foundry.
    model_mode: str = "scripted"
    knowledge_dir: Path = REPO_ROOT / "knowledge"
    # Foundry IQ / Azure AI Search : facultatif, repli sur knowledge_dir si absent ou indisponible.
    search_endpoint: str | None = None
    search_index: str | None = None
    cards_dir: Path | None = None
    display_timezone: str = "Europe/Paris"
    # ADR-002 : tenant attendu ; vide en local (pas de contrôle), obligatoire en production.
    expected_tenant_id: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        endpoint = env.get("FOUNDRY_PROJECT_ENDPOINT") or None
        mode = (env.get("AGENT_MODEL_MODE") or ("foundry" if endpoint else "scripted")).strip().lower()
        if mode not in ("scripted", "foundry"):
            raise ValueError("AGENT_MODEL_MODE doit valoir 'scripted' ou 'foundry'.")
        cards_dir = env.get("CARDS_DIR")
        return cls(
            ticketing_api_base_url=env.get("TICKETING_API_BASE_URL") or cls.ticketing_api_base_url,
            foundry_project_endpoint=endpoint,
            model_deployment_name=env.get("MODEL_DEPLOYMENT_NAME") or None,
            applicationinsights_connection_string=env.get("APPLICATIONINSIGHTS_CONNECTION_STRING") or None,
            model_mode=mode,
            knowledge_dir=Path(env["KNOWLEDGE_DIR"]) if env.get("KNOWLEDGE_DIR") else REPO_ROOT / "knowledge",
            search_endpoint=env.get("AZURE_SEARCH_ENDPOINT") or None,
            search_index=env.get("AZURE_SEARCH_INDEX") or None,
            cards_dir=Path(cards_dir) if cards_dir else None,
            display_timezone=env.get("DISPLAY_TIMEZONE") or cls.display_timezone,
            expected_tenant_id=env.get("EXPECTED_TENANT_ID") or None,
        )
