"""Espace RH : déclarer une arrivée, suivre sa frise, relancer le support, planifier l'accueil (Work IQ).

Profil sans droit technicien : vue publique du ticketing (aucune note interne), aucune validation d'étape.
Comme l'espace technicien, ce parcours est déterministe et n'est jamais exposé au modèle ; seules les questions
libres peuvent passer par le modèle avec les fonctions Work IQ (lecture, proposition confirmée sur carte).
"""
from __future__ import annotations

import logging
import re
import time
import uuid
from datetime import date, datetime, timedelta
from typing import Any

import httpx

from mock_api.pilot_case import REFERENCE, TICKET_ID
from mock_api.store import HR_ID, OTHER_COLLABORATOR_ID, TASK_TEMPLATE

from .arrival_parser import ARRIVAL_INTENT, long_date
from .assistant import Reply
from .identity import UserIdentity
from .technician import PLAN_WORDS, RESET_WORDS, TechnicianDesk
from .workiq_search import is_question, is_search
from .timeline import (FOLLOW_UP_MARK, LABELS, PARIS, WATCH_DAYS, card_body, countdown, days_left, milestones,
                       risks, short, summary)

logger = logging.getLogger(__name__)
HR_ACTION, HR_HOME, HR_TIMELINE = 'pilot_hr_confirm', 'pilot_hr_home', 'pilot_hr_timeline'
HR_FOLLOW, HR_DEMO = 'pilot_hr_follow', 'pilot_hr_declare_demo'
HR_PLAN, HR_PLAN_PICK, HR_PLAN_SEND = 'pilot_hr_plan', 'pilot_hr_plan_pick', 'pilot_hr_plan_send'
HR_LOCATION = 'Accueil RH · salle d’accueil (site fictif)'
TIMELINE_WORDS = re.compile(r'frise|avancement|suivi|dossier|o[uù] en est|retard|camille', re.I)
UUID = '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
KEY_BY_LABEL = {label: key for key, label in TASK_TEMPLATE}
DEMO_PERSON = {'name': 'Camille (pilote fictif)', 'department': 'Exploitation (fictif)',
               'location': 'Site fictif - bâtiment A'}


def demo_arrival_date(today: date) -> date:
    """Arrivée de démonstration dans deux semaines (jour ouvré) : aucune échéance n'est encore dépassée."""
    day = today + timedelta(days=WATCH_DAYS)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


class HRDesk(TechnicianDesk):
    ACTION, HOME, QUEUE, DOSSIER = HR_ACTION, HR_HOME, HR_HOME, HR_TIMELINE
    PLAN, PLAN_PICK, PLAN_SEND = HR_PLAN, HR_PLAN_PICK, HR_PLAN_SEND
    PLAN_TITLE, PLAN_WHAT, PLAN_KEY = '📅 Planifier l’accueil RH', 'le rendez-vous d’accueil RH', 'hr-welcome'
    LOCATION = HR_LOCATION
    PLAN_NOTE = ('L’envoi crée l’événement dans votre agenda via Work IQ ; Outlook envoie l’invitation à Camille. '
                 'Le rendez-vous est aussi tracé dans le dossier d’arrivée.')
    RECORDED = 'Rendez-vous tracé dans le dossier d’arrivée.'
    SEARCH, SPACE = 'pilot_hr_search', 'Espace RH'
    EVENT_SEND = 'pilot_hr_workiq_event'

    @property
    def owner(self) -> str:
        return self.profiles.hr or ''

    def _nav(self) -> list[dict[str, Any]]:
        return [{'type': 'Action.Submit', 'title': 'Tableau de bord RH', 'data': {'action': HR_HOME}}]

    def plan_button(self) -> dict[str, Any]:
        return {'type': 'Action.Submit', 'title': '📅 Planifier l’accueil RH (Work IQ)', 'data': {'action': HR_PLAN}}

    def _arrival_payload(self, fields: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        # Camille est la seule arrivante du pilote avec un compte Teams : son dossier lui est rattaché.
        if re.search(r'\bcamille\b', fields['name'], re.I):
            return {**payload, 'arrivingUserId': OTHER_COLLABORATOR_ID}
        return payload

    async def _detail(self, http: httpx.AsyncClient, ticket_id: str = TICKET_ID):
        # Vue publique uniquement : les RH ne voient ni notes internes ni résumé support.
        response = await http.get(f'/api/tickets/{ticket_id}')
        if response.status_code == 404:
            return None
        detail = response.raise_for_status().json()
        ticket = detail['ticket']
        if ticket['id'] != ticket_id or ticket['kind'] != 'onboarding' or (
                ticket_id == TICKET_ID and (ticket['reference'], ticket['beneficiaryId']) != (
                    REFERENCE, OTHER_COLLABORATOR_ID)):
            raise ValueError('Dossier inattendu.')
        return detail

    async def _screen(self, detail, missing: list[str] | None = None) -> Reply:  # noqa: ARG002
        if detail is None:
            return Reply('Dossier introuvable.')
        return self._timeline_reply(detail)

    async def _created(self, detail, created: dict[str, Any]) -> Reply:
        return self._timeline_reply(detail, f"Arrivée déclarée : {created['reference']}. Le support est prévenu "
                                            'dans Teams et la frise se mettra à jour à chaque étape.')

    # ------------------------------------------------------------------ vues
    def _timeline_reply(self, detail, lead: str = '') -> Reply:
        today = datetime.now(PARIS).date()
        name, reference, _ = self._who(detail)
        rows = milestones(detail, today)
        body = card_body(detail, today, name)
        if lead:
            body.insert(0, {'type': 'TextBlock', 'text': lead, 'wrap': True, 'weight': 'Bolder'})
        ticket_id = detail['ticket']['id']
        actions = []
        if any(t['status'] != 'done' for t in detail.get('tasks') or []):
            actions.append({'type': 'Action.Submit', 'title': '📣 Relancer le support',
                            'data': {'action': HR_FOLLOW, 'ticketId': ticket_id}})
        if ticket_id == TICKET_ID:
            actions.append(self.plan_button())
        actions += [{'type': 'Action.Submit', 'title': 'Actualiser', 'data': {'action': HR_TIMELINE,
                                                                            'ticketId': ticket_id}},
                    *self._nav()]
        text = f'{lead} ' if lead else ''
        ticket = detail['ticket']
        return Reply(f"{text}Frise {reference} ({name}, {ticket.get('done', 0)}/{ticket.get('total', 0)} étapes) : "
                     f'{summary(rows)}'.strip(),
                     [{'type': 'AdaptiveCard', 'version': '1.4', 'body': body, 'actions': actions}])

    async def _timeline(self, http: httpx.AsyncClient, ticket_id: str, lead: str = '') -> Reply:
        detail = await self._detail(http, ticket_id)
        if detail is None:
            return await self._dashboard(http, 'Ce dossier n’existe pas ou plus.')
        await self.cards.set(self._card_key('active'), {'ticketId': ticket_id,
                                                        'reference': detail['ticket']['reference']})
        return self._timeline_reply(detail, lead)

    async def _arrivals(self, http: httpx.AsyncClient) -> list[dict[str, Any]]:
        rows = (await http.get('/api/tickets')).raise_for_status().json()
        return [r for r in rows if r.get('kind') == 'onboarding' and r.get('status') not in ('resolved', 'closed')]

    async def _dashboard(self, http: httpx.AsyncClient, lead: str = '') -> Reply:
        today = datetime.now(PARIS).date()
        arrivals = await self._arrivals(http)
        arrivals.sort(key=lambda r: r.get('arrivalDate') or '9999')
        text = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
        body = [text('Espace RH · Arrivées', weight='Bolder', size='Medium')]
        if lead:
            body.append(text(lead, color='Good'))
        late, listed = 0, []
        for row in arrivals[:6]:
            detail = await self._detail(http, row['id'])
            if detail is None:
                continue
            steps = milestones(detail, today)
            late += bool(risks(steps))
            listed.append((row, detail, steps))
        body.append({'type': 'FactSet', 'facts': [
            {'title': 'Arrivées suivies', 'value': str(len(arrivals))},
            {'title': 'Avec un retard', 'value': str(late)},
            {'title': 'Prochaine arrivée', 'value': short(date.fromisoformat(arrivals[0]['arrivalDate']))
             if arrivals and arrivals[0].get('arrivalDate') else '—'}]})
        body.append(text('Arrivées · cliquez pour voir la frise', weight='Bolder', separator=True))
        for row, detail, steps in listed:
            name, reference, _ = self._who(detail)
            body.append({'type': 'Container', 'separator': True,
                         'selectAction': {'type': 'Action.Submit',
                                          'data': {'action': HR_TIMELINE, 'ticketId': row['id']}},
                         'items': [text(f"**{reference}** · {name} · arrivée le "
                                        f"{short(date.fromisoformat(row['arrivalDate'])) if row.get('arrivalDate') else '—'}"
                                        f" ({countdown(days_left(detail, today))})"),
                                   text(f"{row.get('done', 0)}/{row.get('total', 0)} étapes · {summary(steps)}",
                                        isSubtle=True, size='Small', spacing='None',
                                        color='Attention' if risks(steps) else 'Default')]})
        camille = any(r['id'] == TICKET_ID for r in arrivals)
        if not arrivals:
            body.append(text('Aucune arrivée en cours.'))
        body.append(text('Pour déclarer une arrivée, écrivez par exemple : « Déclare l’arrivée de Jordan Martin le '
                         '5 janvier, service Comptabilité, site Saint-Denis ». Un aperçu est toujours affiché avant '
                         'création.', isSubtle=True, size='Small', separator=True))
        body.append(text('🔎 Posez une question (procédure RH, modèle de document, site SharePoint…) : Work IQ '
                         'cherche dans Microsoft 365 avec vos droits.', isSubtle=True, size='Small', spacing='None'))
        actions = []
        if not camille:
            actions.append({'type': 'Action.Submit', 'title': '➕ Déclarer l’arrivée de Camille (démo)',
                            'data': {'action': HR_DEMO}})
        else:
            actions.append(self.plan_button())
        actions.append({'type': 'Action.Submit', 'title': 'Actualiser', 'data': {'action': HR_HOME}})
        summary_text = (f'{len(arrivals)} arrivée(s) suivie(s), dont {late} avec un retard.'
                        + ('' if camille else ' L’arrivée de Camille n’est pas encore déclarée.'))
        return Reply(f'{lead} {summary_text}'.strip(), [{'type': 'AdaptiveCard', 'version': '1.4', 'body': body,
                                                         'actions': actions}])

    async def _demo_offer(self, http: httpx.AsyncClient) -> Reply:
        arrival = demo_arrival_date(datetime.now(PARIS).date())
        return await self._arrival_preview(http, {**DEMO_PERSON, 'arrivalDate': arrival.isoformat()}, [])

    async def _follow_offer(self, http: httpx.AsyncClient, ticket_id: str) -> Reply:
        detail = await self._detail(http, ticket_id)
        if detail is None or all(t['status'] == 'done' for t in detail.get('tasks') or []):
            return Reply('Aucune étape ouverte sur ce dossier : pas de relance nécessaire.')
        today = datetime.now(PARIS).date()
        name, reference, arrival = self._who(detail)
        late = risks(milestones(detail, today))
        focus = late[0].label if late else next(LABELS[t['key']] for t in detail['tasks'] if t['status'] != 'done')
        text = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
        body = [text(f'📣 Relancer le support · {name} · {reference}', weight='Bolder', size='Medium'),
                text(f'Étape à débloquer : **{focus}** · arrivée le {arrival} '
                     f'({countdown(days_left(detail, today))}).'),
                {'type': 'Input.Text', 'id': 'note', 'maxLength': 300, 'isMultiline': True,
                 'value': f'Pouvez-vous faire le point sur « {focus} » ? L’arrivée approche.'},
                text('La relance est tracée dans le dossier (commentaire public) et le technicien est prévenu dans '
                     'Teams. Elle ne modifie aucune étape.', isSubtle=True, size='Small')]
        return await self._offer(f'Relance du support sur {reference} : vérifiez le message puis envoyez.',
                                 'Envoyer la relance', {'op': 'follow', 'ticket': ticket_id, 'focus': focus}, body)

    # --------------------------------------------------- Work IQ : accueil RH
    def _invitation(self, detail, organizer: str) -> dict[str, Any]:
        ticket = detail['ticket']
        prepare = ['Pièce d’identité et RIB (dossier administratif).',
                   'Questions éventuelles sur le contrat, la mutuelle ou les horaires.']
        steps = ['Accueil et présentation du service.', 'Parcours d’intégration des premières semaines.',
                 'Point administratif (badge, restauration, transports).',
                 'Contacts utiles : manager, support informatique, RH.']
        subject = f'Accueil RH · Camille · {REFERENCE}'
        items = lambda rows: ''.join(f'<li>{r}</li>' for r in rows)
        html = (f'<p>Bonjour Camille,</p><p>Bienvenue ! Ce rendez-vous de 30 minutes lance votre intégration '
                f'(dossier <b>{REFERENCE}</b>, {ticket["done"]}/{ticket["total"]} étapes de préparation réalisées).</p>'
                f'<p><b>À apporter</b></p><ul>{items(prepare)}</ul><p><b>Programme</b></p><ul>{items(steps)}</ul>'
                f'<p>Lieu : {HR_LOCATION}.<br/>Organisatrice : {organizer or "ressources humaines"}.</p>'
                '<p><i>Invitation préparée par l’assistant Teams d’onboarding (POC, données fictives).</i></p>')
        plain = f'Dossier {REFERENCE}. À apporter : ' + ' '.join(prepare) + ' Programme : ' + ' '.join(steps)
        return {'subject': subject, 'html': html, 'plain': plain, 'prepare': prepare, 'steps': steps, 'remaining': []}

    async def _record_slot(self, http: httpx.AsyncClient, me: dict[str, Any], detail, start: datetime,
                           end: datetime) -> None:
        http.headers['X-CSRF-TOKEN'] = me['csrfToken']
        label = self._slot_label(start, end)
        (await http.post(f'/api/tickets/{TICKET_ID}/comments', json={
            'body': f'📅 Rendez-vous d’accueil RH proposé : {label} ({HR_LOCATION}).',
            'internal': False})).raise_for_status()

    # ------------------------------------------------------- notifications
    async def notify_event(self, event: dict[str, Any], send) -> None:
        """Événement côté support (étape, retard, remise, déclaration) : la frise à jour part aux RH."""
        if not self.owner or event.get('kind') not in ('step', 'delay', 'handover', 'arrival'):
            return
        async with self._client() as http:
            detail = await self._detail(http, event['ticket'])
        if detail is None:
            return
        name, reference, _ = self._who(detail)
        ticket = detail['ticket']
        lead = {
            'step': f"✅ Étape « {event.get('label', '')} » validée par le support ({reference}, "
                    f"{ticket['done']}/{ticket['total']}).",
            'delay': f"⚠️ Retard signalé par le support sur {reference} ({name}) : « {event.get('label', '')} » — "
                     f"{event.get('reason', '')}. Vous pouvez relancer le support ou prévenir le manager.",
            'handover': f"📅 Remise du PC proposée à {name} : {event.get('label', '')} ({reference}).",
            'arrival': f'📥 Le support a déclaré l’arrivée {reference} ({name}).',
        }[event['kind']]
        if event['kind'] == 'delay' and event.get('label') in KEY_BY_LABEL:
            # Le balayage ne renverra pas la même alerte.
            await self.cards.set_if_absent(self._alert_key(ticket['id'], KEY_BY_LABEL[event['label']]), {'at': time.time()})
        await send(self.owner, self._timeline_reply(detail, lead))

    def _alert_key(self, ticket_id: str, key: str) -> str:
        return f'hr-alert:{self.profiles.tenant}:{ticket_id}:{key}'

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base_url, transport=self.transport, trust_env=False,
                                 headers={'X-User-Object-Id': self.owner}, timeout=8)

    async def sweep(self, send) -> dict[str, int]:
        """Routine : échéance dépassée sur une arrivée déclarée par les RH → une alerte par étape."""
        stats = {'checked': 0, 'alerted': 0}
        if not self.owner:
            return stats
        today = datetime.now(PARIS).date()
        async with self._client() as http:
            for row in await self._arrivals(http):
                left = days_left({'ticket': row, 'onboarding': None}, today)
                if row.get('requesterId') != HR_ID or left is None or not 0 <= left <= WATCH_DAYS:
                    continue
                detail = await self._detail(http, row['id'])
                if detail is None:
                    continue
                stats['checked'] += 1
                for late in risks(milestones(detail, today)):
                    if not await self.cards.set_if_absent(self._alert_key(row['id'], late.key), {'at': time.time()}):
                        continue
                    name, reference, _ = self._who(detail)
                    lead = (f'⚠️ Échéance dépassée sur {reference} ({name}) : « {late.label} » était attendue '
                            f'{late.when}, arrivée {countdown(left)}. Relancez le support si besoin.')
                    await send(self.owner, self._timeline_reply(detail, lead))
                    stats['alerted'] += 1
        return stats

    async def forget_alerts(self) -> None:
        for key, _ in TASK_TEMPLATE:
            await self.cards.delete(self._alert_key(TICKET_ID, key))

    # ------------------------------------------------------------------ tour
    async def _turn(self, identity: UserIdentity, data=None, text: str | None = None) -> Reply:
        try:
            async with httpx.AsyncClient(base_url=self.base_url, transport=self.transport, trust_env=False,
                                         headers={'X-User-Object-Id': identity.object_id}, timeout=8) as http:
                me = (await http.get('/api/me')).raise_for_status().json()
                if me['id'] != HR_ID or me.get('canFollowArrivals') is not True or me.get('canSupport'):
                    return Reply('Compte ticketing RH non autorisé.')
                if not (isinstance(data, dict) and data.get('action')):
                    data = None
                if data is None:
                    text = text or ''
                    if RESET_WORDS.search(text):
                        return Reply('La réinitialisation de la démo est réservée au technicien.')
                    if ARRIVAL_INTENT.search(text):
                        return await self._arrival_offer(http, text)
                    if is_search(text) or (is_question(text) and not (
                            PLAN_WORDS.search(text) or TIMELINE_WORDS.search(text))):
                        return await self._search(text)
                    if PLAN_WORDS.search(text):
                        return await self._plan(http, identity)
                    if TIMELINE_WORDS.search(text):
                        active = TICKET_ID if re.search('camille', text, re.I) else (await self._active()).get('ticketId')
                        return await self._timeline(http, active or TICKET_ID)
                    return await self._dashboard(http)
                action = data.get('action')
                chosen = data.get('ticketId') if isinstance(data.get('ticketId'), str) and re.fullmatch(
                    UUID, data['ticketId']) else None
                if action == HR_HOME:
                    return await self._dashboard(http)
                if action == HR_DEMO:
                    return await self._demo_offer(http)
                if action == self.SEARCH and isinstance(data.get('q'), str) and data['q'].strip():
                    return await self._search(data['q'][:300])
                if action == self.EVENT_SEND:
                    return await self._event_send(data.get('token'))
                if action == HR_TIMELINE and chosen:
                    return await self._timeline(http, chosen)
                if action == HR_FOLLOW and chosen:
                    return await self._follow_offer(http, chosen)
                if action == HR_PLAN:
                    return await self._plan(http, identity)
                if action == HR_PLAN_PICK:
                    return await self._plan_pick(http, data.get('token'), data.get('slot'))
                if action == HR_PLAN_SEND:
                    return await self._plan_send(http, me, identity, data.get('token'), data.get('slot'))
                parsed = self._parse(data)
                if parsed is None:
                    return Reply('Action non reconnue. Écrivez « bonjour » pour revenir au tableau de bord RH.')
                handle, checks, simulate = parsed
                record = await self.cards.get(self._card_key(handle[0])) or {}
                if checks or simulate or record.get('handle') != handle or record.get('expires', 0) <= time.time():
                    return Reply('Carte remplacée, expirée ou invalide. Revenez au tableau de bord RH.')
                card = record['command']
                http.headers['X-CSRF-TOKEN'] = me['csrfToken']
                if card.get('op') == 'arrival':
                    key = str(uuid.uuid5(uuid.NAMESPACE_URL, f'onboarding:{identity.tenant_id}:{handle}'))
                    response = await http.post('/api/onboarding', json=card['payload'], headers={'Idempotency-Key': key})
                    if response.status_code == 409 and card['payload'].get('arrivingUserId'):
                        return await self._timeline(http, TICKET_ID, 'L’arrivée de Camille est déjà déclarée : '
                                                                     'voici son dossier.')
                    created = response.raise_for_status().json()
                    detail = await self._detail(http, created['id'])
                    if detail is None:
                        raise ValueError('Dossier introuvable après création.')
                    await self.cards.set(self._card_key('active'), {'ticketId': created['id'],
                                                                    'reference': created['reference']})
                    if not created.get('replayed'):
                        self._events.append({'kind': 'arrival', 'ticket': created['id'], 'by': 'hr',
                                             'reference': created['reference'], 'name': card['payload']['name'],
                                             'date': long_date(card['payload']['arrivalDate'])})
                    return await self._created(detail, created)
                if card.get('op') == 'follow' and re.fullmatch(UUID, str(card.get('ticket'))):
                    await self.cards.delete(self._card_key(handle[0]))
                    note = ' '.join(str(data.get('note') or '').split())[:300] or \
                        f"Pouvez-vous faire le point sur « {card.get('focus', '')} » ?"
                    (await http.post(f"/api/tickets/{card['ticket']}/comments",
                                     json={'body': f'{FOLLOW_UP_MARK} : {note}', 'internal': False})).raise_for_status()
                    detail = await self._detail(http, card['ticket'])
                    name, reference, _ = self._who(detail)
                    self._events.append({'kind': 'follow', 'ticket': card['ticket'], 'reference': reference,
                                         'name': name, 'note': note})
                    return self._timeline_reply(detail, '📣 Relance envoyée : le technicien est prévenu dans Teams '
                                                        'et la relance est tracée dans le dossier.')
                return Reply('Action non reconnue. Revenez au tableau de bord RH.')
        except httpx.HTTPStatusError as exc:
            logger.warning('hr_turn_http_%s', exc.response.status_code)
        except Exception as exc:
            logger.warning('hr_turn_unavailable: %s: %s', type(exc).__name__, str(exc)[:200])
        return Reply('Impossible de lire le ticketing pour le moment. Réessayez dans un instant ; rien n’a été modifié.')
