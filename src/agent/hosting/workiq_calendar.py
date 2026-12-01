"""Adaptateur facultatif Work IQ. Le pilote manuel ne le construit pas."""

from __future__ import annotations

import json
import re
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

from ..calendar_flow import SUBJECT, CalendarUnavailableBeforeWrite
from ..identity import UserIdentity


@asynccontextmanager
async def foundry_session(endpoint: str):
    """Endpoint de version fourni par l'administrateur ; jamais par une carte ou le modèle."""
    from azure.ai.agentserver.core import get_request_context
    from azure.identity.aio import ManagedIdentityCredential
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    ctx = get_request_context()
    if not ctx.call_id or not ctx.user_id or not re.fullmatch(
        r"https://[a-z0-9-]+\.services\.ai\.azure\.com/api/projects/[\w-]+/toolboxes/[\w-]+/versions/[\w.-]+/mcp\?api-version=v1", endpoint
    ):
        raise CalendarUnavailableBeforeWrite()
    async with ManagedIdentityCredential() as credential:
        token = await credential.get_token("https://ai.azure.com/.default")
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token.token}", **ctx.platform_headers()},
                                 follow_redirects=False, timeout=15) as client:
        async with streamable_http_client(endpoint, http_client=client) as (rx, tx, _):
            async with ClientSession(rx, tx) as session:
                await session.initialize()
                yield session


def _content(result: Any) -> dict:
    return {} if result.isError or not isinstance(result.structuredContent, dict) else result.structuredContent


def workiq_writer(identity: UserIdentity, open_session):
    """Appeler seulement après confirmation et réservation atomique de la tentative.

    Le serveur MCP de la toolbox porte le label fixe workiq. Le profil /me doit
    correspondre à l'activité Teams, dans une connexion OAuth mono-tenant déléguée.
    """
    async def write(*, start: str, end: str, transaction_id: str) -> str:
        sent = False
        try:
            def graph_time(value: str):
                dt = datetime.fromisoformat(value)
                if dt.utcoffset() is None:
                    raise ValueError("date sans fuseau")
                return {"dateTime": dt.astimezone(timezone.utc).replace(tzinfo=None).isoformat(), "timeZone": "UTC"}

            body = {"subject": SUBJECT, "start": graph_time(start), "end": graph_time(end),
                    "attendees": [], "showAs": "busy", "transactionId": transaction_id}
            async with open_session() as session:
                # Toolbox dédiée : fetch autorisé sans approbation supplémentaire. La carte confirme create_entity.
                tools = {t.name: t for t in (await session.list_tools()).tools}
                read = tools["workiq___fetch"]
                approval = (read.meta or {}).get("tool_configuration", {}).get("require_approval")
                if approval != "never" or "workiq___create_entity" not in tools:
                    raise CalendarUnavailableBeforeWrite()
                profile = _content(await session.call_tool(read.name, {"entityUrls": ["/me?$select=id"]})).get("results")
                if not isinstance(profile, list) or len(profile) != 1 or profile[0].get("statusCode") != 200 or (
                    profile[0].get("data", {}).get("id", "").lower() != identity.object_id
                ):
                    raise CalendarUnavailableBeforeWrite()
                sent = True  # Dès ici, une réponse manquante est ambiguë : ni rejeu ni brouillon de secours.
                result = _content(await session.call_tool("workiq___create_entity", {
                    "parentUrl": "/me/events", "jsonBody": json.dumps(body, ensure_ascii=False)}))
                event_id = result.get("data", {}).get("id")
                if result.get("statusCode") != 201 or not isinstance(event_id, str) or not event_id.strip():
                    raise ValueError()
                return event_id
        except Exception:
            if not sent:
                raise CalendarUnavailableBeforeWrite() from None
            raise RuntimeError("Résultat d’écriture non vérifié.") from None
    return write
