"""Télémétrie : Application Insights si configuré, sinon journalisation locale.

Aucun contenu de message, commentaire ou identifiant personnel n'est journalisé :
seulement des noms d'événements et des codes.
"""

from __future__ import annotations

import logging
import os

logger = logging.getLogger("agent")
_configured = False
_SAFE = (bool, str, bytes, int, float, type(None))
_STANDARD = set(vars(logging.LogRecord("", 0, "", 0, "", (), None))) | {"message", "asctime"}


class SafeAttributes(logging.Filter):
    """Les attributs non standard d'un enregistrement deviennent des attributs OpenTelemetry : une classe passée en
    `extra` (par une bibliothèque) déclenchait « Invalid type <class 'type'> ». On la remplace par son nom."""

    def filter(self, record: logging.LogRecord) -> bool:
        for key, value in list(vars(record).items()):
            if key not in _STANDARD and not isinstance(value, _SAFE) and not isinstance(value, (list, tuple, dict)):
                setattr(record, key, getattr(value, "__qualname__", None) or str(value))
        return True


def install_safe_attributes() -> None:
    """À appeler une fois les gestionnaires de l'hôte installés (OpenTelemetry compris)."""
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, SafeAttributes) for f in handler.filters):
            handler.addFilter(SafeAttributes())


def configure_telemetry(connection_string: str | None) -> bool:
    """Active Azure Monitor OpenTelemetry si la chaîne est fournie et le paquet installé."""
    global _configured
    if _configured or not connection_string:
        return False
    if os.environ.get("FOUNDRY_HOSTING_ENVIRONMENT"):
        # L'hôte Foundry configure déjà Azure Monitor (distribution microsoft-opentelemetry) : une seconde
        # configuration ré-instrumente tout (« already instrumented », fournisseurs écrasés) et ralentit le démarrage.
        _configured = True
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
