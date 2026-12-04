"""Opérations de l'agent déclaratif Copilot (tableau, relance RH, retard support, demande) sur l'API de ticketing.

Module léger (httpx et modules de présentation seulement) partagé par :
- le serveur MCP passerelle ITSM, qui l'exécute sur son adaptateur ITSM et prévient l'agent pour Teams ;
- l'agent hébergé (chemin embarqué de repli), qui l'exécute derrière l'invocation `copilot_bridge`.

L'OID vient toujours d'une identité vérifiée par l'appelant (jeton délégué ou pont signé), jamais d'un
paramètre d'outil. Les droits du profil (RH, support, collaborateur) sont ceux de l'API de ticketing.
"""
from __future__ import annotations

import logging
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta
from typing import Any

import httpx
from mock_api.store import OTHER_COLLABORATOR_ID

from .arrival_parser import long_date
from .labels import datetime_label, ticket_status_label
from .timeline import (DELAY_MARK, DELAY_REASONS, DUE_DAYS, FOLLOW_UP_MARK, LABELS, PARIS, countdown, days_left, handover_note,
                       milestones, risks, summary, who)

logger = logging.getLogger(__name__)
OPS = ('dashboard', 'create_request', 'follow', 'delay')
UUID = re.compile('[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
KEY = re.compile(r'[A-Za-z0-9._:-]{8,100}')
PROFILES = {'support': 'Espace technicien', 'hr': 'Espace RH', 'collaborator': 'Mon arrivée'}
NOTIFY_KINDS = ('follow', 'delay', 'request')
# Notification Teams : événement → bool (True si poussé). L'écriture est faite avant ; la notification est best effort.
Notifier = Callable[[str, dict[str, Any]], Awaitable[bool]]


class OpsError(Exception):
    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


class CopilotOps:
    """`once` : stockage avec `set_if_absent(key, value) -> bool` (une action confirmée n'est faite qu'une fois)."""

    def __init__(self, base_url: str, transport: httpx.AsyncBaseTransport | None, once: Any,
                 notify: Notifier | None = None) -> None:
        self.base_url, self.transport, self.once, self.notify = base_url, transport, once, notify

    async def run(self, oid: str, op: str, args: dict[str, Any]) -> dict[str, Any]:
        if op not in OPS:
            raise OpsError('invalid_request', 'Opération inconnue.')
        async with httpx.AsyncClient(base_url=self.base_url, transport=self.transport, trust_env=False,
                                     headers={'X-User-Object-Id': oid}, timeout=30) as http:
            response = await http.get('/api/me')
            if response.status_code in (401, 403):
                raise OpsError('not_in_pilot', 'Votre compte ne fait pas partie du pilote.', 403)
            me = response.raise_for_status().json()
            profile = 'support' if me.get('canSupport') else 'hr' if me.get('canFollowArrivals') else 'collaborator'
            if op == 'dashboard':
                return await self._dashboard(http, me, profile)
            http.headers['X-CSRF-TOKEN'] = me['csrfToken']
            if op == 'create_request':
                return await self._create_request(http, oid, me, args)
            if op == 'follow':
                if profile != 'hr':
                    raise OpsError('forbidden', 'La relance du support est réservée aux RH.', 403)
                return await self._follow(http, oid, args)
            if profile != 'support':
                raise OpsError('forbidden', 'Le signalement d’un retard est réservé au support.', 403)
            return await self._delay(http, oid, args)

    # ------------------------------------------------------------- lectures
    @staticmethod
    def arrival(detail: dict[str, Any], today) -> dict[str, Any]:
        name, reference, _ = who(detail)
        rows = milestones(detail, today)
        ticket = detail['ticket']
        arrival = (detail.get('onboarding') or {}).get('arrivalDate') or ticket.get('arrivalDate')
        current = next((t for t in sorted(detail.get('tasks') or [], key=lambda t: t.get('position') or 0)
                        if t['status'] != 'done'), None)
        due = {}
        if arrival:
            day = date.fromisoformat(str(arrival)[:10])
            due = {key: (day - timedelta(days=days)).isoformat() for key, days in DUE_DAYS.items()}
        open_due = sorted((due[r.key], r.label) for r in rows if r.key in due and r.state != 'done')
        return {
            'id': ticket['id'], 'reference': reference, 'name': name, 'arrivalDate': arrival,
            'arrivalLabel': long_date(arrival), 'countdown': countdown(days_left(detail, today)),
            'done': ticket.get('done', 0), 'total': ticket.get('total', 0), 'summary': summary(rows),
            'late': bool(risks(rows)), 'currentStep': LABELS.get(current['key']) if current else None,
            'location': (detail.get('onboarding') or {}).get('location'),
            'milestones': [{'key': r.key, 'label': r.label, 'state': r.state, 'when': r.when, 'note': r.note,
                            'owner': r.owner, 'due': due.get(r.key)} for r in rows],
            # Échéance ouverte la plus proche (portefeuille et file technicien triée par échéance).
            'nextDue': {'date': open_due[0][0], 'label': open_due[0][1]} if open_due else None,
            'department': (detail.get('onboarding') or {}).get('department'),
            # Réunion de remise : proposée par les RH, confirmée seulement par l'accord du nouvel arrivant.
            'handover': handover_note(detail),
            'handedOver': any(t['key'] == 'pc_handover' and t['status'] == 'done' for t in detail.get('tasks') or []),
            'updates': [{'body': c['body'], 'at': datetime_label(c.get('createdAt'), 'Europe/Paris')}
                        for c in (detail.get('comments') or [])[-4:] if c.get('visibility') == 'public'],
        }

    async def _dashboard(self, http: httpx.AsyncClient, me: dict[str, Any], profile: str) -> dict[str, Any]:
        today = datetime.now(PARIS).date()
        support = {'support': 'true'} if profile == 'support' else {}
        rows = (await http.get('/api/tickets', params=support)).raise_for_status().json()
        open_rows = [r for r in rows if r.get('status') not in ('resolved', 'closed')]
        onboarding = [r for r in open_rows if r.get('kind') == 'onboarding']
        if profile == 'collaborator':
            onboarding = [r for r in onboarding if r.get('beneficiaryId') == me['id']][:1]
        onboarding.sort(key=lambda r: r.get('arrivalDate') or '9999')
        arrivals = []
        for row in onboarding[:6]:
            response = await http.get(f"/api/tickets/{row['id']}", params=support)
            if response.status_code == 200:
                arrivals.append(self.arrival(response.json(), today))
        requests = [] if profile == 'hr' else [
            {'id': r['id'], 'reference': r['reference'], 'title': r['title'], 'category': r.get('category'),
             'requester': r.get('requester'), 'status': ticket_status_label(r.get('status')),
             'updated': datetime_label(r.get('updatedAt'), 'Europe/Paris')}
            for r in open_rows if r.get('kind') != 'onboarding'][:8]
        data: dict[str, Any] = {
            'profile': profile, 'space': PROFILES[profile], 'user': me.get('name'), 'today': today.isoformat(),
            'arrivals': arrivals, 'requests': requests,
            # Nouvel arrivant : les demandes au support sont mises en avant après la remise du PC (pas de poste avant).
            'can': {'follow': profile == 'hr', 'delay': profile == 'support',
                    'request': profile == 'collaborator' and all(a['handedOver'] for a in arrivals)},
        }
        if profile == 'support':
            data['delayReasons'] = [{'code': c, 'label': label} for c, label in DELAY_REASONS]
        if profile == 'collaborator':
            categories = (await http.get('/api/categories')).raise_for_status().json()
            data['categories'] = [{'code': c['code'], 'label': c['label']} for c in categories
                                  if c.get('kind') == 'request']
        return data

    # ------------------------------------------------------------- écritures
    async def _once(self, oid: str, op: str, key: Any) -> bool:
        """Une même action confirmée (même clé) n'est exécutée qu'une fois, même rejouée par Copilot."""
        if not isinstance(key, str) or not KEY.fullmatch(key):
            raise OpsError('invalid_key', 'Clé d’idempotence invalide.')
        return await self.once.set_if_absent(f'bridge-once:{oid}:{op}:{key}', {'at': time.time()})

    async def _detail(self, http: httpx.AsyncClient, ticket_id: Any, support: bool = False) -> dict[str, Any]:
        if not isinstance(ticket_id, str) or not UUID.fullmatch(ticket_id):
            raise OpsError('invalid_ticket', 'Dossier invalide.')
        response = await http.get(f'/api/tickets/{ticket_id}', params={'support': 'true'} if support else {})
        if response.status_code == 404:
            raise OpsError('not_found', 'Dossier introuvable ou non visible pour vous.', 404)
        detail = response.raise_for_status().json()
        if detail['ticket']['kind'] != 'onboarding':
            raise OpsError('not_onboarding', 'Ce n’est pas un dossier d’arrivée.')
        return detail

    async def _notify(self, oid: str, event: dict[str, Any]) -> bool:
        if self.notify is None:
            return False
        try:
            return bool(await self.notify(oid, event))
        except Exception as exc:  # noqa: BLE001 — l'écriture est faite ; la notification est best effort
            logger.warning('copilot_notification_failed: %s', type(exc).__name__)
            return False

    async def _follow(self, http: httpx.AsyncClient, oid: str, args: dict[str, Any]) -> dict[str, Any]:
        detail = await self._detail(http, args.get('ticketId'))
        note = ' '.join(str(args.get('message') or '').split())[:300]
        if len(note) < 3:
            raise OpsError('invalid_message', 'Message de relance trop court.')
        if all(t['status'] == 'done' for t in detail.get('tasks') or []):
            raise OpsError('complete', 'Toutes les étapes sont terminées : pas de relance nécessaire.')
        name, reference, _ = who(detail)
        if not await self._once(oid, 'follow', args.get('key')):
            return {'status': 'deja_envoyee', 'reference': reference}
        (await http.post(f"/api/tickets/{detail['ticket']['id']}/comments",
                         json={'body': f'{FOLLOW_UP_MARK} : {note}', 'internal': False})).raise_for_status()
        notified = await self._notify(oid, {'kind': 'follow', 'ticket': detail['ticket']['id'],
                                            'reference': reference, 'name': name, 'note': note})
        return {'status': 'envoyee', 'reference': reference, 'technicianNotified': notified}

    async def _delay(self, http: httpx.AsyncClient, oid: str, args: dict[str, Any]) -> dict[str, Any]:
        detail = await self._detail(http, args.get('ticketId'), support=True)
        task = next((t for t in sorted(detail.get('tasks') or [], key=lambda t: t.get('position') or 0)
                     if t['status'] == 'todo'), None)
        if task is None:
            raise OpsError('complete', 'Aucune étape ouverte sur ce dossier.')
        reasons = dict(DELAY_REASONS)
        if args.get('reason') not in reasons:
            raise OpsError('invalid_reason', 'Motif inconnu : ' + ', '.join(reasons) + '.')
        label, reason = LABELS[task['key']], reasons[args['reason']]
        note = ' '.join(str(args.get('note') or '').split())[:300]
        _, reference, _ = who(detail)
        if not await self._once(oid, 'delay', args.get('key')):
            return {'status': 'deja_signale', 'reference': reference, 'step': label}
        body = f'{DELAY_MARK} · {label} : {reason}' + (f' ({note})' if note else '')
        (await http.post(f"/api/tickets/{detail['ticket']['id']}/comments", params={'support': 'true'},
                         json={'body': body, 'internal': False})).raise_for_status()
        notified = await self._notify(oid, {'kind': 'delay', 'ticket': detail['ticket']['id'], 'label': label,
                                            'reason': reason + (f' ({note})' if note else '')})
        return {'status': 'signale', 'reference': reference, 'step': label, 'hrNotified': notified}

    async def _create_request(self, http: httpx.AsyncClient, oid: str, me: dict[str, Any],
                              args: dict[str, Any]) -> dict[str, Any]:
        categories = (await http.get('/api/categories')).raise_for_status().json()
        category = next((c for c in categories if c['code'] == str(args.get('category') or '').upper()
                         and c.get('kind') == 'request'), None)
        if category is None:
            raise OpsError('invalid_category', 'Catégorie inconnue.')
        title = ' '.join(str(args.get('title') or '').split())
        description = str(args.get('description') or '').strip()
        if not 3 <= len(title) <= 200 or not 1 <= len(description) <= 8000:
            raise OpsError('invalid_input', 'Titre (3 à 200 caractères) et description (1 à 8000) requis.')
        key = args.get('key')
        if not isinstance(key, str) or not KEY.fullmatch(key):
            raise OpsError('invalid_key', 'Clé d’idempotence invalide.')
        idem = str(uuid.uuid5(uuid.NAMESPACE_URL, f'copilot-request:{oid}:{key}'))
        response = await http.post('/api/tickets', headers={'Idempotency-Key': idem}, json={
            'categoryId': category['id'], 'title': title, 'description': description})
        if response.status_code == 409:
            raise OpsError('conflict', 'Cette confirmation a déjà servi pour une autre demande.', 409)
        created = response.raise_for_status().json()
        if not created.get('replayed'):
            await self._notify(oid, {
                'kind': 'request', 'ticket': created['id'], 'reference': created['reference'], 'title': title,
                'who': 'Camille' if me.get('id') == OTHER_COLLABORATOR_ID else (me.get('name') or '').split(' ')[0]})
        return {'status': 'deja_creee' if created.get('replayed') else 'creee', 'reference': created['reference'],
                'title': title, 'category': category['label']}


def notify_event(args: dict[str, Any]) -> dict[str, Any]:
    """Valide l'événement de notification reçu par le pont (aucun texte libre au-delà de 300 caractères)."""
    event = args.get('event')
    if not isinstance(event, dict) or event.get('kind') not in NOTIFY_KINDS:
        raise OpsError('invalid_event', 'Événement de notification invalide.')
    if not isinstance(event.get('ticket'), str) or not UUID.fullmatch(event['ticket']):
        raise OpsError('invalid_event', 'Dossier invalide.')
    allowed = {'follow': ('reference', 'name', 'note'), 'delay': ('label', 'reason'),
               'request': ('reference', 'title', 'who')}[event['kind']]
    clean: dict[str, Any] = {'kind': event['kind'], 'ticket': event['ticket']}
    for field in allowed:
        value = event.get(field)
        if not isinstance(value, str):
            raise OpsError('invalid_event', f'Champ {field} manquant.')
        clean[field] = ' '.join(value.split())[:300]
    return clean
