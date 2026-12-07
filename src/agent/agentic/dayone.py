"""Jour J : rattachement du compte Teams de test « arrivant » à une arrivée de la démo, et sa vue collaborateur.

Aucun nom n'est figé : le compte de test incarne la première arrivée dont le compte est créé (simulation ou
automatisation à J-7), ou celle choisie par le déclencheur de démo `day_one`. Le lien vit dans le stockage de l'hôte
et la remise à zéro de la démo l'efface. Plusieurs arrivées restent possibles : les autres n'ont simplement pas de
compte Teams de test.
"""
from __future__ import annotations

import logging
import time
from datetime import date
from typing import Any

from ..timeline import LABELS, handover
from .catalog import account_from_comments, credentials_sent

logger = logging.getLogger(__name__)
STATES = {'done': 'terminée', 'todo': 'à venir'}


def link_key(tenant: str) -> str:
    return f'newcomer-link:{tenant}'


async def current_link(cards: Any, tenant: str) -> dict[str, Any] | None:
    record = await cards.get(link_key(tenant))
    return record if isinstance(record, dict) and record.get('ticket') else None


async def link_newcomer(cards: Any, tenant: str, *, ticket: str, reference: str, name: str, arrival: str | None,
                        replace: bool = False) -> bool:
    """Rattache le compte de test au dossier (le premier rattachement gagne, sauf `replace`)."""
    record = {'ticket': ticket, 'reference': reference, 'name': name, 'arrival': (arrival or '')[:10],
              'day_one': False, 'questions': 0, 'tickets': 0, 'at': time.time()}
    if replace:
        await cards.set(link_key(tenant), record)
        return True
    return bool(await cards.set_if_absent(link_key(tenant), record))


async def link_on_account(desk: Any, detail: dict[str, Any]) -> None:
    """Compte créé (simulation ou automatisation) : premier dossier rattaché au compte de test arrivant."""
    from .portfolio import arrival_of, name_of

    try:
        onboarding = detail.get('onboarding') or {}
        arrival = arrival_of(detail)
        await link_newcomer(desk.cards, desk.profiles.tenant, ticket=detail['ticket']['id'],
                            reference=detail['ticket']['reference'],
                            name=name_of({**detail['ticket'], 'onboarding': onboarding}),
                            arrival=arrival.isoformat() if arrival else None)
    except Exception as exc:  # noqa: BLE001 — le rattachement de démo ne bloque jamais l'écriture métier
        logger.warning('newcomer_link_failed: %s', type(exc).__name__)


async def update_link(cards: Any, tenant: str, **changes: Any) -> dict[str, Any] | None:
    record = await current_link(cards, tenant)
    if record is None:
        return None
    for key, value in changes.items():
        record[key] = record.get(key, 0) + value if key in ('questions', 'tickets') else value
    await cards.set(link_key(tenant), record)
    return record


def is_day_one(link: dict[str, Any] | None, today: date) -> bool:
    """L'espace arrivant s'ouvre le jour J (poste remis), ou plus tôt par le déclencheur de démo."""
    if not link:
        return False
    if link.get('day_one'):
        return True
    try:
        return bool(link.get('arrival')) and date.fromisoformat(link['arrival']) <= today
    except ValueError:
        return False


def newcomer_view(detail: dict[str, Any]) -> dict[str, Any]:
    """Vue collaborateur de son propre dossier : étapes, identifiant, rendez-vous ; jamais d'échange RH ou support."""
    from .portfolio import arrival_of, name_of

    ticket, onboarding = detail['ticket'], detail.get('onboarding') or {}
    account = account_from_comments(detail.get('comments') or [])
    slot = handover(detail)
    steps = sorted(detail.get('tasks') or [], key=lambda t: t.get('position') or 0)
    return {
        'reference': ticket['reference'], 'personne': name_of({**ticket, 'onboarding': onboarding}),
        'arrivee': str(arrival_of(detail) or ''), 'service': onboarding.get('department') or None,
        'site': onboarding.get('location') or None,
        'identifiant': account['upn'] if account else None,
        'premiere_connexion': ('Temporary Access Pass remis par votre manager (usage unique, le jour J)'
                               if credentials_sent(detail.get('comments') or []) else 'remise au rendez-vous'),
        'etapes': [{'etape': LABELS.get(t['key'], t.get('label')), 'etat': STATES.get(t['status'], t['status'])}
                   for t in steps],
        'rendez_vous_remise': {'etat': slot['status'],
                               **({'debut': slot['start'].isoformat()} if slot['start'] else {})},
    }
