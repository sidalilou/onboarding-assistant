"""Composition de l'assistant (injection de dépendances)."""

from __future__ import annotations

from typing import Any

import httpx

from .assistant import OnboardingAssistant
from .cards import CardRenderer
from .config import Settings
from .drafts import DraftStore
from .identity import IdentityPropagator
from .knowledge import KnowledgeSource, build_knowledge
from .orchestrator import Orchestrator, ScriptedOrchestrator
from .storage import ConversationStore
from .telemetry import configure_telemetry
from .ticketing_client import TicketingClient


def build_orchestrator(settings: Settings, credential: Any | None = None) -> Orchestrator:
    if settings.model_mode == "foundry":
        if not settings.foundry_project_endpoint or not settings.model_deployment_name:
            raise ValueError("AGENT_MODEL_MODE=foundry requiert FOUNDRY_PROJECT_ENDPOINT et MODEL_DEPLOYMENT_NAME.")
        from .af_orchestrator import AgentFrameworkOrchestrator

        return AgentFrameworkOrchestrator(settings.foundry_project_endpoint, settings.model_deployment_name, credential)
    return ScriptedOrchestrator()


def build_assistant(
    settings: Settings | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    orchestrator: Orchestrator | None = None,
    knowledge: KnowledgeSource | None = None,
    propagator: IdentityPropagator | None = None,
    conversations: ConversationStore | None = None,
    drafts: DraftStore | None = None,
) -> OnboardingAssistant:
    settings = settings or Settings.from_env()
    configure_telemetry(settings.applicationinsights_connection_string)
    client = TicketingClient(settings.ticketing_api_base_url, propagator=propagator, transport=transport)
    return OnboardingAssistant(
        client=client,
        orchestrator=orchestrator or build_orchestrator(settings),
        knowledge=knowledge
        or build_knowledge(settings.knowledge_dir, settings.search_endpoint, settings.search_index),
        cards=CardRenderer.from_settings(settings),
        drafts=drafts,
        conversations=conversations,
        timezone_name=settings.display_timezone,
    )
