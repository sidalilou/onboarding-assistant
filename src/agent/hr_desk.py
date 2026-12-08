"""Espace RH : déclarer une arrivée (ticket dans l'ITSM), suivre sa frise, relancer le support, proposer la réunion
de remise du PC (Work IQ) et la confirmer pour le nouvel arrivant en cas d'accord obtenu par téléphone.

Profil sans droit technicien : vue publique du ticketing (aucune note interne), aucune validation d'étape.
Comme l'espace technicien, ce parcours est déterministe et n'est jamais exposé au modèle ; seules les questions
libres peuvent passer par le modèle avec les fonctions Work IQ (lecture, proposition confirmée sur carte).
"""
from __future__ import annotations

import logging
import re
import time
import uuid
from datetime import date, datetime
from typing import Any

import httpx

from mock_api.pilot_case import REFERENCE, TICKET_ID
from mock_api.store import HR_ID, OTHER_COLLABORATOR_ID, TASK_TEMPLATE

from .arrival_parser import ARRIVAL_INTENT, long_date
from .assistant import Reply
from .identity import UserIdentity
from .technician import PLAN_WORDS, RESET_WORDS, TechnicianDesk, demo_arrival_date
from .workiq_search import is_question, is_search
from .timeline import (ACCOUNT_DAYS, FOLLOW_UP_MARK, LABELS, PARIS, PC_READY, WATCH_DAYS, card_body, countdown,
                       days_left, delay_signals, handover, milestones, pc_ready, risks, short, summary)

__all__ = ['HRDesk', 'demo_arrival_date']

logger = logging.getLogger(__name__)
HR_ACTION, HR_HOME, HR_TIMELINE = 'pilot_hr_confirm', 'pilot_hr_home', 'pilot_hr_timeline'
HR_FOLLOW, HR_DEMO = 'pilot_hr_follow', 'pilot_hr_declare_demo'
HR_PLAN, HR_PLAN_PICK, HR_PLAN_SEND = 'pilot_hr_plan', 'pilot_hr_plan_pick', 'pilot_hr_plan_send'
# Réunion de remise : invitation Outlook après l'accord ; repli « accord obtenu par téléphone ».
HR_INVITE, HR_CONFIRM = 'pilot_hr_invite', 'pilot_hr_confirm_for_newcomer'
HR_LOCATION = 'Accueil RH · salle d’accueil (site fictif)'
TIMELINE_WORDS = re.compile(r'frise|avancement|suivi|dossier|o[uù] en est|retard|camille', re.I)
UUID = '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
KEY_BY_LABEL = {label: key for key, label in TASK_TEMPLATE}
DEMO_PERSON = {'name': 'Camille (pilote fictif)', 'department': 'Exploitation (fictif)',
               'location': 'Site fictif - bâtiment A'}
PHONE_NOTE = 'accord obtenu par téléphone'


class HRDesk(TechnicianDesk):
    ROLE = 'hr'
    # Démarreurs neutres : aucun nom imposé, l'agent demande ce qui lui manque.
    STARTERS = (('➕ Déclarer une arrivée', 'Je veux déclarer une nouvelle arrivée.'),
                ('📊 Mes arrivées', 'Où en sont mes arrivées ?'),
                ('🔐 Compte et identifiants', 'Je veux faire créer un compte et transmettre les identifiants.'),
                ('📅 Réunion de remise', 'Je veux organiser une réunion de remise du PC avec le technicien.'))
    WELCOME = ('Je vous accompagne sur toutes vos arrivées : déclaration (une ou plusieurs), suivi et retards, compte '
               'et identifiants, réunion de remise avec le technicien, pack d’accueil et questions RH.')
    ACTION, HOME, QUEUE, DOSSIER = HR_ACTION, HR_HOME, HR_HOME, HR_TIMELINE
    PLAN, PLAN_PICK, PLAN_SEND, INVITE = HR_PLAN, HR_PLAN_PICK, HR_PLAN_SEND, HR_INVITE
    PLAN_TITLE, PLAN_WHAT, PLAN_KEY = '📅 Proposer la réunion de remise du PC', 'la réunion de remise du PC', 'handover'
    LOCATION = HR_LOCATION
    PLAN_NOTE = ('L’envoi propose ce créneau à Camille dans sa conversation Teams (lisible sur mobile ou web : elle '
                 'n’a pas encore son poste) et prévient le technicien. Rien n’est réservé : l’invitation Outlook se '
                 'crée après l’accord de Camille. Sans réponse, vous pourrez confirmer pour elle après un appel.')
    SEARCH, SPACE = 'pilot_hr_search', 'Espace RH'
    EVENT_SEND = 'pilot_hr_workiq_event'

    @property
    def owner(self) -> str:
        return self.profiles.hr or ''

    @property
    def plans_handover(self) -> bool:
        return True

    def _nav(self) -> list[dict[str, Any]]:
        return [{'type': 'Action.Submit', 'title': 'Tableau de bord RH', 'data': {'action': HR_HOME}}]

    def plan_button(self, title: str = '📅 Proposer la réunion de remise (Work IQ)') -> dict[str, Any]:
        return {'type': 'Action.Submit', 'title': title, 'data': {'action': HR_PLAN}}

    def _plan_others(self) -> tuple[str, ...]:
        # Le technicien remet le PC : son agenda est consulté et il est invité (si Work IQ résout son adresse).
        return (self.profiles.technician,) if self.profiles.technician else ()

    async def _after_plan(self, http: httpx.AsyncClient, lead: str) -> Reply:
        if await self._detail(http, TICKET_ID) is None:
            return await self._dashboard(http, lead)
        return await self._timeline(http, TICKET_ID, lead)

    def handover_actions(self, detail) -> list[dict[str, Any]]:
        """Actions RH sur la réunion de remise, selon l'état du dossier de Camille (seule arrivante avec Teams)."""
        if detail['ticket']['id'] != TICKET_ID or any(
                t['key'] == 'pc_handover' and t['status'] == 'done' for t in detail.get('tasks') or []):
            return []
        slot = handover(detail)
        if slot['status'] == 'accepted':
            invite = self.invite_button(detail)
            return [invite] if invite else []
        if slot['status'] == 'proposed':
            return [{'type': 'Action.Submit', 'title': '📞 Confirmer pour Camille (accord par téléphone)',
                     'data': {'action': HR_CONFIRM, 'start': slot['start'].isoformat()}},
                    self.plan_button('📅 Proposer un autre créneau')]
        return [self.plan_button()] if pc_ready(detail) else []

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
        return self._timeline_reply(detail, f"Arrivée déclarée : {created['reference']} (ticket créé dans l’ITSM). "
                                            'Le technicien est prévenu dans Teams ; le compte sera créé par '
                                            f'l’automatisation à J-{ACCOUNT_DAYS}. La frise se met à jour à chaque '
                                            'étape.')

    # ------------------------------------------------------------------ vues
    def _timeline_reply(self, detail, lead: str = '') -> Reply:
        today = datetime.now(PARIS).date()
        name, reference, _ = self._who(detail)
        rows = milestones(detail, today)
        body = card_body(detail, today, name)
        if lead:
            body.insert(0, {'type': 'TextBlock', 'text': lead, 'wrap': True, 'weight': 'Bolder'})
        ticket_id = detail['ticket']['id']
        actions = self.handover_actions(detail)
        if any(t['status'] != 'done' and t['key'] in ('hardware', 'software', 'account')
               for t in detail.get('tasks') or []):
            actions.append({'type': 'Action.Submit', 'title': '📣 Relancer le support',
                            'data': {'action': HR_FOLLOW, 'ticketId': ticket_id}})
        actions += [{'type': 'Action.Submit', 'title': 'Actualiser', 'data': {'action': HR_TIMELINE,
                                                                            'ticketId': ticket_id}},
                    *self._nav()]
        # Adaptive Cards : au-delà de cinq actions, Teams en masque une partie.
        actions = actions[:5]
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
        body.append(text(f'Qui fait quoi : vous déclarez l’arrivée (ticket créé dans l’ITSM) et organisez la réunion '
                         f'de remise ; le compte est créé par l’automatisation à J-{ACCOUNT_DAYS} ; le technicien '
                         'prépare le matériel et les logiciels ; le nouvel arrivant accepte le créneau dans Teams.',
                         isSubtle=True, size='Small', separator=True))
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
            actions.append({'type': 'Action.Submit', 'title': 'Frise de Camille',
                            'data': {'action': HR_TIMELINE, 'ticketId': TICKET_ID}})
            actions += next((self.handover_actions(d) for r, d, _ in listed if r['id'] == TICKET_ID), [])[:2]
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
        # Relance sur une étape du support (compte, matériel, logiciels), jamais sur la réunion pilotée par les RH.
        technical = ('account', 'hardware', 'software')
        late = [r for r in risks(milestones(detail, today)) if r.key in technical]
        opened = [LABELS[t['key']] for t in sorted(detail['tasks'], key=lambda t: t.get('position') or 0)
                  if t['status'] != 'done' and t['key'] in technical]
        if not late and not opened:
            return Reply('Les étapes du support sont terminées : pas de relance nécessaire.')
        focus = late[0].label if late else opened[0]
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

    # ------------------------------------------- réunion de remise : repli « accord par téléphone »
    async def _confirm_offer(self, http: httpx.AsyncClient, start_iso) -> Reply:
        detail = await self._detail(http, TICKET_ID)
        slot = handover(detail) if detail else {'status': 'none'}
        if slot['status'] != 'proposed' or not isinstance(start_iso, str) or slot['start'].isoformat() != start_iso:
            return self._timeline_reply(detail, 'Aucun créneau en attente de la réponse de Camille : rien à '
                                                'confirmer.') if detail else Reply('Dossier introuvable.')
        label = self._slot_label(slot['start'], slot['end'])
        text = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
        body = [text('📞 Confirmer pour Camille', weight='Bolder', size='Medium'),
                text(f'Créneau proposé : **{label}** ({REFERENCE}).'),
                text('À utiliser seulement si Camille a donné son accord par téléphone (sans poste, elle peut ne '
                     'pas avoir vu le message). La confirmation est tracée dans le dossier « par les RH pour le '
                     f'nouvel arrivant ({PHONE_NOTE}) », Camille et le technicien sont prévenus dans Teams.'),
                text('Ensuite seulement, vous pourrez envoyer l’invitation Outlook.', isSubtle=True, size='Small')]
        return await self._offer(f'Confirmer le créneau du {label} pour Camille ? Vérifiez puis confirmez.',
                                 'Confirmer pour Camille', {'op': 'confirm_for', 'ticket': TICKET_ID,
                                                            'start': start_iso, 'version': slot['version']}, body)

    async def _confirm_for(self, http: httpx.AsyncClient, card: dict[str, Any]) -> Reply:
        detail = await self._detail(http, TICKET_ID)
        slot = handover(detail) if detail else {'status': 'none'}
        if slot['status'] != 'proposed' or slot['start'].isoformat() != card.get('start'):
            return Reply('Le créneau a changé ou a déjà reçu une réponse. Rien n’a été modifié.')
        (await http.post(f'/api/tickets/{TICKET_ID}/handover/response', json={
            'expectedVersion': card['version'], 'accept': True, 'onBehalf': True,
            'note': PHONE_NOTE})).raise_for_status()
        detail = await self._detail(http, TICKET_ID)
        if handover(detail)['status'] != 'accepted':
            raise ValueError('Confirmation non vérifiable.')
        label = self._slot_label(slot['start'], slot['end'])
        self._changed = True
        self._events.append({'kind': 'handover_answer', 'ticket': TICKET_ID, 'reference': REFERENCE,
                             'name': 'Camille', 'accepted': True, 'label': label, 'by': 'hr'})
        return self._timeline_reply(detail, f'Créneau du {label} confirmé pour Camille ({PHONE_NOTE}), tracé dans '
                                            'le dossier. Camille et le technicien sont prévenus ; envoyez maintenant '
                                            'l’invitation Outlook.')

    # ------------------------------------------------------- notifications
    async def notify_event(self, event: dict[str, Any], send) -> None:
        """Événement venu du support, de l'automatisation ou du nouvel arrivant : la frise à jour part aux RH."""
        kind = event.get('kind')
        if not self.owner or kind not in ('step', 'delay', 'handover', 'arrival', 'handover_answer'):
            return
        if kind in ('handover', 'handover_answer') and event.get('by') == 'hr':
            return  # Action faite depuis cet espace : déjà affichée.
        async with self._client() as http:
            detail = await self._detail(http, event['ticket'])
        if detail is None:
            return
        name, reference, _ = self._who(detail)
        ticket = detail['ticket']
        if kind == 'step' and event.get('by') == 'automation':
            lead = (f'🤖 Compte de {name} créé par l’automatisation de l’annuaire (J-{ACCOUNT_DAYS}, {reference}, '
                    f"{ticket['done']}/{ticket['total']}). {name} reçoit son message d’accueil dans Teams, lisible "
                    'sur mobile ou web.')
        elif kind == 'step':
            lead = (f"✅ Étape « {event.get('label', '')} » validée par le technicien ({reference}, "
                    f"{ticket['done']}/{ticket['total']}).")
            if event.get('key') in PC_READY and pc_ready(detail) and handover(detail)['status'] == 'none':
                lead += (' Le PC est prêt : proposez la réunion de remise à Camille.' if ticket['id'] == TICKET_ID
                         else ' Le PC est prêt : organisez la remise.')
        elif kind == 'handover_answer':
            lead = (f"✅ {name} a accepté le créneau de remise : {event.get('label', '')} ({reference}). Envoyez "
                    'l’invitation Outlook ; le technicien est prévenu.' if event.get('accepted') else
                    f"🔁 {name} demande un autre créneau de remise ({reference})"
                    + (f" : « {event['note']} »" if event.get('note') else '') + '. Proposez-en un nouveau.')
        else:
            lead = {
                'delay': f"⚠️ Retard signalé par le technicien sur {reference} ({name}) : « {event.get('label', '')} » "
                         f"— {event.get('reason', '')}. Vous pouvez relancer le support ou prévenir le manager.",
                'handover': f"📅 Remise du PC proposée à {name} par le technicien : {event.get('label', '')} "
                            f'({reference}).',
                'arrival': f'📥 Le support a déclaré l’arrivée {reference} ({name}).',
            }[kind]
        if kind == 'delay' and event.get('label') in KEY_BY_LABEL:
            # Le balayage ne renverra pas la même alerte.
            await self.cards.set_if_absent(self._alert_key(ticket['id'], KEY_BY_LABEL[event['label']]), {'at': time.time()})
        if self._plain():
            cards: list[dict[str, Any]] = []
            if kind == 'step' and event.get('by') == 'automation':
                lead = (f'🤖 Compte de {name} créé par l’automatisation de l’annuaire ({reference}, '
                        f"{ticket['done']}/{ticket['total']}). Prochaine étape : transmettre ses identifiants "
                        'à son manager.')
            elif kind == 'delay':
                # Le technicien a déjà signalé : la RH n'a rien à relancer, le manager est informé en un clic.
                from .agentic.approvals import IMPACTS, Approvals

                impact = IMPACTS.get(KEY_BY_LABEL.get(event.get('label', '')), 'préparation du poste incomplète')
                lead = (f"⚠️ Retard signalé par le technicien sur {reference} ({name}) : « {event.get('label', '')} » "
                        f"— {event.get('reason', '')}. Impact pour le jour J : {impact}. L’e-mail d’information au "
                        'manager est prêt ci-dessous.')
                cards = (await Approvals(self, 'hr').prepare_risk_mail(
                    detail, [f"{event.get('label', '')} : {event.get('reason', '')}"], [impact])).cards
            await send(self.owner, Reply(lead, cards))
            await self._note(lead)
            return
        await send(self.owner, self._timeline_reply(detail, lead))

    def _alert_key(self, ticket_id: str, key: str) -> str:
        return f'hr-alert:{self.profiles.tenant}:{ticket_id}:{key}'

    async def sweep(self, send) -> dict[str, int]:
        """Routine : échéance dépassée sur une arrivée déclarée par les RH → une alerte par étape."""
        stats = {'checked': 0, 'alerted': 0}
        if not self.owner:
            return stats
        if self._plain():
            return await self._risk_sweep(send, stats)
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
                    if self._plain():
                        # Escalade : la relance est prête à être rédigée et confirmée par les RH.
                        await send(self.owner, Reply(f'{lead}\n\nDites « relance le support pour {name} » : je '
                                                     'rédige la relance et vous la confirmez.'))
                    else:
                        await send(self.owner, self._timeline_reply(detail, lead))
                    stats['alerted'] += 1
        return stats

    @staticmethod
    def critical_risks(detail, today) -> list[tuple[str, str, str]]:
        """Risques sur le chemin critique : (clé, constat, impact pour le jour J). Étape compte, matériel ou
        logiciels en retard, ou rupture de stock dont la commande ne permet plus d'être prêt à J-5."""
        from .agentic.approvals import IMPACTS
        from .agentic.catalog import fold
        from .agentic.portfolio import preparation

        found = [(r.key, f'« {r.label} » attendue {r.when}, toujours ouverte', IMPACTS[r.key])
                 for r in risks(milestones(detail, today)) if r.key in IMPACTS]
        if any(t['key'] == 'hardware' and t['status'] != 'done' for t in detail.get('tasks') or []):
            for item in preparation(detail, today)['materiel']:
                if not item['disponible'] and item.get('en_retard'):
                    key = 'stock-' + re.sub(r'[^a-z0-9]+', '-', fold(str(item['materiel']))).strip('-')
                    found.append((key, f"{item['materiel']} en rupture : la commande devait partir avant le "
                                       f"{short(date.fromisoformat(item['commander_avant']))}, le matériel ne sera pas "
                                       'prêt à J-5', IMPACTS['hardware']))
        # Retard déjà signalé par le technicien sur cette étape : la RH en est informée, pas de seconde alerte.
        signaled = delay_signals(detail)
        return [r for r in found if LABELS['hardware' if r[0].startswith('stock-') else r[0]] not in signaled]

    async def _risk_sweep(self, send, stats: dict[str, int]) -> dict[str, int]:
        """Routine agentique : l'assistant détecte lui-même les risques et prévient la RH (impact sur le jour J, e-mail
        au manager prêt en un clic) et le technicien. Une alerte par risque, sans phrase à recopier."""
        from .agentic.approvals import Approvals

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
                fresh = [r for r in self.critical_risks(detail, today)
                         if await self.cards.set_if_absent(self._alert_key(row['id'], r[0]), {'at': time.time()})]
                if not fresh:
                    continue
                name, reference, arrival = self._who(detail)
                when = f'arrivée le {arrival}, {countdown(left)}'
                facts, impacts = [r[1] for r in fresh], [r[2] for r in fresh]
                lead = (f'⚠️ Risque détecté sur l’arrivée de **{name}** ({reference}, {when}) :\n'
                        + '\n'.join(f'- {f}' for f in facts)
                        + f"\n\nImpact pour le jour J : {', '.join(dict.fromkeys(impacts))}. Le technicien est "
                        'prévenu. L’e-mail d’information au manager est prêt ci-dessous.')
                try:
                    cards = (await Approvals(self, 'hr').prepare_risk_mail(detail, facts, impacts)).cards
                except Exception as exc:  # noqa: BLE001 — l'alerte part même sans carte
                    logger.warning('risk_card_failed: %s', type(exc).__name__)
                    cards = []
                await send(self.owner, Reply(lead, cards))
                await self._note(lead)
                if self.on_event is not None:
                    await self.on_event({'kind': 'risk', 'ticket': row['id'], 'reference': reference, 'name': name,
                                         'when': when, 'risks': facts})
                stats['alerted'] += len(fresh)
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
                if self.agent is not None:
                    reply = await self._agentic(http, me, identity, data, text)
                    if reply is not None:
                        return reply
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
                if action == HR_INVITE:
                    return await self._invite_send(http, identity, data.get('start'))
                if action == HR_CONFIRM:
                    return await self._confirm_offer(http, data.get('start'))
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
                if card.get('op') == 'confirm_for':
                    await self.cards.delete(self._card_key(handle[0]))
                    return await self._confirm_for(http, card)
                return Reply('Action non reconnue. Revenez au tableau de bord RH.')
        except httpx.HTTPStatusError as exc:
            logger.warning('hr_turn_http_%s', exc.response.status_code)
            if exc.response.status_code == 409:
                return Reply('Le dossier a changé entre-temps (réponse de Camille ou nouvelle proposition). Rouvrez '
                             'la frise ; rien n’a été modifié.')
        except Exception as exc:
            logger.warning('hr_turn_unavailable: %s: %s', type(exc).__name__, str(exc)[:200])
        return Reply('Impossible de lire le ticketing pour le moment. Réessayez dans un instant ; rien n’a été modifié.')
