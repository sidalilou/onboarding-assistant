"""Frise d'avancement d'un dossier d'arrivée : échéances, retards et carte Teams (lecture seule)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from mock_api.pilot_case import TICKET_ID
from mock_api.store import TASK_TEMPLATE

from .arrival_parser import long_date

PARIS = ZoneInfo('Europe/Paris')
LABELS = dict(TASK_TEMPLATE)
# Échéance de chaque étape, en jours avant l'arrivée : le compte est créé environ une semaine avant.
DUE_DAYS = {'account': 7, 'hardware': 5, 'software': 3, 'charter': 1, 'pc_handover': 0}
# Marqueur des commentaires publics de retard ; le motif suit après « : ».
DELAY_MARK = '⚠️ Retard signalé'
FOLLOW_UP_MARK = '📣 Relance RH'
# Sans retard ni alerte, les dossiers sont surveillés à partir de cette distance de l'arrivée.
WATCH_DAYS = 14
DELAY_REASONS = (('stock', 'Matériel en rupture ou en livraison'), ('account', 'Compte en attente (annuaire)'),
                 ('licence', 'Licence ou logiciel en attente'), ('other', 'Autre'))


def who(detail: dict[str, Any]) -> tuple[str, str, str]:
    """Prénom ou nom affiché, référence et date d'arrivée longue d'un dossier d'arrivée."""
    ticket, onboarding = detail['ticket'], detail.get('onboarding') or {}
    name = 'Camille' if ticket['id'] == TICKET_ID else (
        onboarding.get('name') or ticket['title'].removeprefix('Arrivée de '))
    return name, ticket['reference'], long_date(onboarding.get('arrivalDate') or ticket.get('arrivalDate'))


@dataclass(frozen=True)
class Milestone:
    key: str
    label: str
    state: str  # done | late | signalled | current | todo
    when: str
    note: str = ''


def _day(value: str | None) -> date | None:
    if not value:
        return None
    try:
        if len(value) == 10:
            return date.fromisoformat(value)
        return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(PARIS).date()
    except ValueError:
        return None


def short(day: date | None) -> str:
    return f'{day:%d/%m}' if day else '—'


def delay_signals(detail: dict[str, Any]) -> dict[str, str]:
    """Dernier retard signalé par le support pour chaque étape encore ouverte (libellé → motif)."""
    open_labels = {LABELS.get(t['key'], t.get('label')) for t in detail.get('tasks') or [] if t['status'] != 'done'}
    signals: dict[str, str] = {}
    for comment in detail.get('comments') or []:
        body = comment.get('body') or ''
        if comment.get('visibility') != 'public' or not body.startswith(DELAY_MARK):
            continue
        head, _, reason = body.partition(' : ')
        label = head.removeprefix(DELAY_MARK).strip(' ·')
        if label in open_labels:
            signals[label] = reason.strip()
    return signals


def milestones(detail: dict[str, Any], today: date) -> list[Milestone]:
    ticket, onboarding = detail['ticket'], detail.get('onboarding') or {}
    arrival = _day(onboarding.get('arrivalDate') or ticket.get('arrivalDate'))
    signals = delay_signals(detail)
    rows = [Milestone('declared', 'Déclaration RH', 'done', short(_day(ticket.get('createdAt'))))]
    current = None
    for task in sorted(detail.get('tasks') or [], key=lambda t: t.get('position') or 0):
        key, label = task['key'], LABELS.get(task['key'], task.get('label', ''))
        if task['status'] == 'done':
            rows.append(Milestone(key, label, 'done', short(_day(task.get('completedAt')))))
            continue
        due = arrival - timedelta(days=DUE_DAYS.get(key, 0)) if arrival else None
        note = ''
        if key == 'pc_handover' and onboarding.get('handoverStartAt'):
            start = datetime.fromisoformat(onboarding['handoverStartAt'].replace('Z', '+00:00')).astimezone(PARIS)
            note = f'créneau proposé le {start:%d/%m à %H:%M}'
        if label in signals:
            state, note = 'signalled', signals[label] or 'retard signalé par le support'
        elif due and today > due:
            state = 'late'
        elif current is None:
            state = 'current'
        else:
            state = 'todo'
        current = current or key
        rows.append(Milestone(key, label, state, f'avant le {short(due)}' if due else 'à planifier', note))
    if arrival:
        rows.append(Milestone('arrival', 'Arrivée', 'done' if today >= arrival else 'todo', short(arrival)))
    return rows


def risks(rows: list[Milestone]) -> list[Milestone]:
    return [r for r in rows if r.state in ('late', 'signalled')]


def days_left(detail: dict[str, Any], today: date) -> int | None:
    onboarding = detail.get('onboarding') or {}
    arrival = _day(onboarding.get('arrivalDate') or detail['ticket'].get('arrivalDate'))
    return (arrival - today).days if arrival else None


def countdown(left: int | None) -> str:
    if left is None:
        return 'date d’arrivée à confirmer'
    if left > 1:
        return f'J-{left}'
    return {1: 'demain', 0: 'aujourd’hui'}.get(left, 'arrivée passée')


ICONS = {'done': '✅', 'late': '⚠️', 'signalled': '⚠️', 'current': '▶️', 'todo': '⏳'}
COLORS = {'late': 'Attention', 'signalled': 'Attention', 'current': 'Accent'}


def summary(rows: list[Milestone]) -> str:
    late = risks(rows)
    if late:
        return '⚠️ En retard : ' + ' ; '.join(
            f'{r.label} — {r.note}' if r.state == 'signalled' else f'{r.label} (attendue {r.when})' for r in late)
    if all(r.state == 'done' for r in rows if r.key in DUE_DAYS):
        return '✅ Toutes les étapes sont terminées.'
    return '🟢 Dans les temps.'


def card_body(detail: dict[str, Any], today: date, name: str) -> list[dict[str, Any]]:
    """Frise verticale (Adaptive Card 1.4) : une ligne par jalon, du dépôt RH à l'arrivée."""
    ticket = detail['ticket']
    rows = milestones(detail, today)
    arrival = (detail.get('onboarding') or {}).get('arrivalDate') or ticket.get('arrivalDate')
    text = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
    late = risks(rows)
    body = [text(f"Frise d’arrivée · {name} · {ticket['reference']}", weight='Bolder', size='Medium'),
            text(f"Arrivée le {long_date(arrival)} ({countdown(days_left(detail, today))}) · "
                 f"{ticket.get('done', 0)}/{ticket.get('total', 0)} étapes", isSubtle=True, spacing='None'),
            text(summary(rows), color='Attention' if late else 'Good', weight='Bolder')]
    for row in rows:
        label = text(f'**{row.label}**' if row.state in COLORS else row.label, color=COLORS.get(row.state, 'Default'))
        items = [label] + ([text(row.note, size='Small', isSubtle=True, spacing='None')] if row.note else [])
        body.append({'type': 'ColumnSet', 'spacing': 'Small', 'columns': [
            {'type': 'Column', 'width': 'auto', 'items': [text(ICONS[row.state])]},
            {'type': 'Column', 'width': 'stretch', 'items': items},
            {'type': 'Column', 'width': 'auto', 'items': [text(row.when, isSubtle=True, size='Small')]}]})
    body.append(text('Lecture du ticketing fictif (vue publique, sans notes internes). Échéances indicatives : '
                     'compte J-7, matériel J-5, logiciels J-3, charte J-1, remise le jour J.',
                     isSubtle=True, size='Small'))
    return body
