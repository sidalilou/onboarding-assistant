"""Télémétrie : Application Insights si configuré, sinon journalisation locale.

Aucun contenu de message, commentaire ou identifiant personnel n'est journalisé :
seulement des noms d'événements et des codes.
"""

from __future__ import annotations

import logging

logger = logging.getLogger("agent")
_configured = False


def configure_telemetry(connection_string: str | None) -> bool:
    """Active Azure Monitor OpenTelemetry si la chaîne est fournie et le paquet installé."""
    global _configured
    if _configured or not connection_string:
        return False
    try:
        from azure.monitor.opentelemetry import configure_azure_monitor
    except ImportError:
        logger.warning("azure-monitor-opentelemetry absent : télémétrie locale uniquement.")
        return False
    configure_azure_monitor(connection_string=connection_string)
    _configured = True
    return True


def event(name: str, **fields: object) -> None:
    safe = {k: v for k, v in fields.items() if k in {"code", "status", "action", "kind", "replayed", "operation"}}
    logger.info("%s %s", name, safe)
