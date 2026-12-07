"""Portefeuille d'arrivées (lecture seule) : toutes les arrivées déclarées, sans dossier figé.

Lecture via le contrat du ticketing (transport MCP de la passerelle ITSM) avec l'identité du tour : vue publique pour
les RH (jamais de note interne), vue support pour le technicien.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

import httpx

from ..timeline import DUE_DAYS, LABELS, OWNERS, PARIS, days_left, handover, milestones, risks
from .catalog import account_from_comments, credentials_sent, fold, profile_for, stock_check

TECHNICAL = ('hardware', 'software', 'pc_handover', 'charter')
MAX_CASES = 25
# Dossier figé du premier jalon (parcours historique à boutons) : hors portefeuille agentique.
LEGACY_FIXTURES = frozenset({'POC-10'})


class NotFound(LookupError):
    pass


class Ambiguous(LookupError):
    def __init__(self, candidates: list[str]):
        super().__init__('ambiguous')
        self.candidates = candidates


@dataclass
class Portfolio:
    http: httpx.AsyncClient
    support: bool

    def _params(self) -> dict[str, str] | None:
        return {'support': 'true'} if self.support else None

    async def rows(self) -> list[dict[str, Any]]:
        rows = (await self.http.get('/api/tickets', params=self._params())).raise_for_status().json()
        arrivals = [r for r in rows if r.get('kind') == 'onboarding' and r.get('status') not in ('resolved', 'closed')
                    and r.get('reference') not in LEGACY_FIXTURES]
        arrivals.sort(key=lambda r: r.get('arrivalDate') or '9999')
        return arrivals[:MAX_CASES]

    async def detail(self, ticket_id: str) -> dict[str, Any]:
        response = await self.http.get(f'/api/tickets/{ticket_id}', params=self._params())
        if response.status_code == 404:
            raise NotFound(ticket_id)
        detail = response.raise_for_status().json()
        if detail['ticket'].get('kind') != 'onboarding':
            raise NotFound(ticket_id)
        return detail

    async def details(self) -> list[dict[str, Any]]:
        rows = await self.rows()
        found = await asyncio.gather(*(self.detail(r['id']) for r in rows), return_exceptions=True)
        return [d for d in found if isinstance(d, dict)]

    async def resolve(self, query: str) -> dict[str, Any]:
        """Personne ou référence (« Jordan », « Jordan Martin », « POC-12 ») → dossier d'arrivée unique."""
        wanted = fold(' '.join(str(query or '').split()))
        if not wanted:
            raise NotFound('')
        rows = await self.rows()
        exact = [r for r in rows if fold(r.get('reference', '')) == wanted or fold(name_of(r)) == wanted]
        partial = [r for r in rows if all(word in fold(name_of(r)) for word in wanted.split())]
        found = exact or partial
        if not found:
            raise NotFound(query)
        if len(found) > 1:
            raise Ambiguous([f"{name_of(r)} ({r['reference']})" for r in found])
        return await self.detail(found[0]['id'])


def name_of(row: dict[str, Any]) -> str:
    onboarding = row.get('onboarding') if isinstance(row.get('onboarding'), dict) else {}
    name = onboarding.get('name') or row.get('title', '').removeprefix('Arrivée de ')
    return name.replace(' (pilote fictif)', '')


def today_paris() -> date:
    return datetime.now(PARIS).date()


def arrival_of(detail: dict[str, Any]) -> date | None:
    raw = (detail.get('onboarding') or {}).get('arrivalDate') or detail['ticket'].get('arrivalDate')
    try:
        return date.fromisoformat(str(raw)[:10]) if raw else None
    except ValueError:
        return None


def due_of(detail: dict[str, Any], key: str) -> date | None:
    arrival = arrival_of(detail)
    return arrival - timedelta(days=DUE_DAYS.get(key, 0)) if arrival else None


def summary(detail: dict[str, Any], today: date | None = None, *, internal: bool = False) -> dict[str, Any]:
    """Vue compacte d'un dossier pour le modèle (jamais de secret : le TAP n'est jamais stocké)."""
    today = today or today_paris()
    ticket, onboarding = detail['ticket'], detail.get('onboarding') or {}
    rows = milestones(detail, today)
    late = risks(rows)
    slot = handover(detail)
    account = account_from_comments(detail.get('comments') or [])
    out: dict[str, Any] = {
        'reference': ticket['reference'], 'personne': name_of({**ticket, 'onboarding': onboarding}),
        'arrivee': (arrival_of(detail) or '').__str__(), 'j_moins': days_left(detail, today),
        'service': onboarding.get('department') or None, 'site': onboarding.get('location') or None,
        'avancement': f"{ticket.get('done', 0)}/{ticket.get('total', 0)}",
        'frise': [{'etape': r.label, 'etat': r.state, 'echeance': r.when, 'responsable': r.owner,
                   **({'note': r.note} if r.note else {})} for r in rows],
        'en_retard': [r.label for r in late],
        'compte': account or ('créé (identifiant non tracé dans le dossier)' if any(
            t['key'] == 'account' and t['status'] == 'done' for t in detail.get('tasks') or [])
            else 'non créé (automatisation à J-7, ou simulation sur demande)'),
        'identifiants_transmis': bool(credentials_sent(detail.get('comments') or [])),
        'reunion_remise': {'etat': slot['status'],
                           **({'debut': slot['start'].isoformat(), 'fin': slot['end'].isoformat()}
                              if slot['start'] else {})},
        'profil_poste': profile_for(onboarding.get('department')).label,
    }
    comments = [c for c in detail.get('comments') or [] if internal or c.get('visibility') == 'public']
    out['derniers_echanges'] = [{'auteur': c.get('author'), 'date': c.get('createdAt'), 'visibilite': c.get('visibility'),
                                 'texte': (c.get('body') or '')[:300]} for c in comments[-4:]]
    return out


def audit(detail: dict[str, Any], *, internal: bool = False) -> list[dict[str, Any]]:
    """Journal d'audit : qui a fait quoi et quand (événements et échanges visibles du profil)."""
    labels = {'created': 'dossier déclaré', 'task_completed': 'étape validée', 'task_reopened': 'étape rouverte',
              'comment_added': 'commentaire', 'handover_proposed': 'créneau de remise proposé',
              'handover_accepted': 'créneau de remise accepté', 'handover_declined': 'autre créneau demandé',
              'updated': 'dossier mis à jour'}
    entries = [{'date': e.get('at'), 'qui': e.get('actor'), 'quoi': labels.get(e.get('type'), e.get('type'))}
               for e in detail.get('events') or [] if internal or e.get('visibility') == 'public']
    for task in detail.get('tasks') or []:
        if task.get('completedAt'):
            entries.append({'date': task['completedAt'], 'qui': OWNERS.get(task['key'], ''),
                            'quoi': f"« {LABELS.get(task['key'], task.get('label'))} » terminée"})
    for c in detail.get('comments') or []:
        if internal or c.get('visibility') == 'public':
            entries.append({'date': c.get('createdAt'), 'qui': c.get('author'),
                            'quoi': (c.get('body') or '')[:200]})
    entries = [e for e in entries if e['quoi'] != 'commentaire']
    return sorted(entries, key=lambda e: e.get('date') or '')[-30:]


def preparation(detail: dict[str, Any], today: date | None = None) -> dict[str, Any]:
    today = today or today_paris()
    onboarding = detail.get('onboarding') or {}
    profile = profile_for(onboarding.get('department'))
    stock = stock_check(profile, arrival_of(detail), today)
    return {'reference': detail['ticket']['reference'], 'personne': name_of({**detail['ticket'], 'onboarding': onboarding}),
            'profil': profile.label, 'logiciels': list(profile.software), 'groupes': list(profile.groups),
            'licences': list(profile.licences), 'materiel': stock,
            'alertes_stock': [f"{r['materiel']} : rupture, commander avant le {r['commander_avant']}"
                              + (' (déjà en retard)' if r.get('en_retard') else '')
                              for r in stock if not r['disponible'] and r.get('commander_avant')]}


def technician_queue(details: list[dict[str, Any]], today: date | None = None) -> list[dict[str, Any]]:
    """File des préparations : toutes les étapes techniques ouvertes, triées par échéance (retards en tête)."""
    today = today or today_paris()
    items = []
    for detail in details:
        name = name_of({**detail['ticket'], 'onboarding': detail.get('onboarding') or {}})
        for task in detail.get('tasks') or []:
            if task['status'] == 'done' or task['key'] not in ('account', *TECHNICAL):
                continue
            due = due_of(detail, task['key'])
            items.append({'reference': detail['ticket']['reference'], 'personne': name,
                          'etape': LABELS.get(task['key'], task.get('label')),
                          'echeance': due.isoformat() if due else None,
                          'en_retard': bool(due and due < today),
                          'cette_semaine': bool(due and today <= due <= today + timedelta(days=7)),
                          'responsable': OWNERS.get(task['key'], '')})
    return sorted(items, key=lambda i: (not i['en_retard'], i['echeance'] or '9999'))
