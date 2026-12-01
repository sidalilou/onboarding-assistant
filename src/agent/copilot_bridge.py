"""Pont signé MCP → agent hébergé (invocation `copilot_bridge`).

Cible (passerelle ITSM) : le serveur MCP détient le ticketing ; le pont ne sert plus qu'à pousser dans Teams les
notifications des actions faites depuis Copilot (op `notify`) et, en mode Work IQ direct, à relayer le jeton
délégué (op `workiq_token`). Repli (chemin embarqué, `EMBEDDED_MOCK_API=1`) : les opérations Copilot
(`dashboard`, `follow`, `delay`, `create_request`) restent servies ici par `CopilotOps`.

L'invocation exige à la fois le rôle Foundry de l'identité managée du serveur MCP et une signature HMAC (clé
partagée, horodatage de 5 minutes) : un testeur qui peut invoquer l'agent ne peut pas agir au nom d'un autre.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import time
from typing import Any

from mock_api.pilot_case import TICKET_ID

from .copilot_ops import OPS as DATA_OPS, CopilotOps, OpsError, notify_event

logger = logging.getLogger(__name__)
OPS = (*DATA_OPS, 'notify', 'workiq_token')
MAX_SKEW = 300
UUID = re.compile('[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')


class BridgeError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def canonical(oid: str, op: str, args: dict[str, Any], ts: int) -> bytes:
    return json.dumps({'oid': oid, 'op': op, 'args': args, 'ts': ts}, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=False).encode()


def sign(key: bytes, oid: str, op: str, args: dict[str, Any], ts: int) -> str:
    return hmac.new(key, canonical(oid, op, args, ts), hashlib.sha256).hexdigest()


class CopilotBridge:
    def __init__(self, profiles, base_url: str, transport, store, key: bytes, *, technician=None, hr=None,
                 send=None) -> None:
        if len(key) < 32:
            raise ValueError('Clé du pont Copilot trop courte (32 octets minimum).')
        self.profiles, self.key = profiles, key
        self.technician, self.hr, self.send = technician, hr, send
        self.ops = CopilotOps(base_url, transport, store, self.push)
        # Mode Work IQ direct : jetons délégués relayés par la page de connexion du serveur MCP.
        self.workiq_tokens = None

    # ------------------------------------------------------------- sécurité
    def verify(self, body: dict[str, Any], now: float | None = None) -> tuple[str, str, dict[str, Any]]:
        oid, op, args, ts, sig = (body.get(k) for k in ('oid', 'op', 'args', 'ts', 'sig'))
        if (not isinstance(oid, str) or not UUID.fullmatch(oid) or op not in OPS or not isinstance(args, dict)
                or not isinstance(ts, int) or not isinstance(sig, str)):
            raise BridgeError('invalid_request', 'Requête du pont invalide.', 400)
        if abs((now or time.time()) - ts) > MAX_SKEW:
            raise BridgeError('expired', 'Requête du pont expirée.', 401)
        if not hmac.compare_digest(sign(self.key, oid, op, args, ts), sig):
            raise BridgeError('bad_signature', 'Signature du pont invalide.', 401)
        allowed = self.profiles.employees | {self.profiles.technician} | ({self.profiles.hr} if self.profiles.hr else set())
        if oid not in allowed:
            raise BridgeError('not_in_pilot', 'Votre compte ne fait pas partie du pilote.', 403)
        return oid, op, args

    async def handle(self, body: dict[str, Any]) -> dict[str, Any]:
        oid, op, args = self.verify(body)
        if op == 'workiq_token':
            if self.workiq_tokens is None:
                raise BridgeError('workiq_direct_disabled', 'Le mode Work IQ direct n’est pas activé.', 400)
            try:
                return await self.workiq_tokens.save(oid, args)
            except (PermissionError, ValueError):
                raise BridgeError('workiq_state_rejected', 'Lien de connexion expiré ou déjà utilisé.', 403) from None
        try:
            if op == 'notify':
                return {'notified': await self.push(oid, notify_event(args))}
            return await self.ops.run(oid, op, args)
        except OpsError as exc:
            raise BridgeError(exc.code, exc.message, exc.status) from None

    async def push(self, oid: str, event: dict[str, Any]) -> bool:  # noqa: ARG002 - l'auteur est déjà vérifié
        """Notification Teams d'une action Copilot : RH → technicien (relance, demande), support → RH (retard)."""
        if self.send is None:
            return False
        desk = self.hr if event['kind'] == 'delay' else self.technician
        if desk is None:
            return False
        try:
            if event['kind'] == 'delay':
                await desk.notify_event(event, self.send)
            else:
                await desk.alert(event, self.send)
            return True
        except Exception as exc:  # noqa: BLE001 — l'écriture est faite ; la notification est best effort
            logger.warning('bridge_notification_failed: %s', type(exc).__name__)
            return False


__all__ = ['BridgeError', 'CopilotBridge', 'OPS', 'TICKET_ID', 'sign']
