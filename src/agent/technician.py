"""Parcours déterministe du bouchon embarqué, jamais enregistré parmi les outils du modèle.

Seules les questions libres peuvent passer par le modèle (`workiq_agent`), avec les fonctions Work IQ en lecture
et une proposition d'événement que la personne confirme sur carte.
"""
from __future__ import annotations

import asyncio
import logging
from html import escape as html_escape
import re
import secrets
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from mock_api.pilot_case import REFERENCE, TICKET_ID
from mock_api.store import OTHER_COLLABORATOR_ID, SUPPORT_ID, TASK_TEMPLATE

from .assistant import Reply
from .demo import is_local_api
from .identity import UserIdentity
from .labels import datetime_label, ticket_status_label
from .pilot_profiles import PilotProfiles
from .storage import ConversationStore
from .technician_procedures import PROCEDURES, SOURCE
from .arrival_parser import ARRIVAL_INTENT, clean_arrival, long_date, match_person, parse_arrival
from .timeline import DELAY_MARK, DELAY_REASONS, who
from .workiq_search import answer_card, consent_card, is_question, is_search, to_card_markdown
from .workiq_scheduling import (PARIS, WorkIQConsentRequired, WorkIQPolicyDenied, WorkIQUncertain, WorkIQUnavailable,
                                find_slots, outlook_compose_link, spread)

logger = logging.getLogger(__name__)
ACTION = 'pilot_technician_confirm'
# Vues en lecture seule : aucune écriture, donc pas de poignée signée.
QUEUE, DOSSIER, OPEN = 'pilot_technician_queue', 'pilot_technician_dossier', 'pilot_technician_ticket'
HOME = 'pilot_technician_home'
# Réinitialisation de démo : jeton à usage unique, confirmé explicitement par le technicien.
RESET, RESET_CONFIRM = 'pilot_technician_reset', 'pilot_technician_reset_confirm'
RESET_TTL = 300
# Planification Work IQ de la remise du PC : créneaux, aperçu de l'invitation, envoi.
PLAN, PLAN_PICK, PLAN_SEND = 'pilot_technician_plan', 'pilot_technician_plan_pick', 'pilot_technician_plan_send'
PLAN_TTL = 900
PLAN_WORDS = re.compile(r'planifi|cr[ée]neau|rendez|\brdv\b|invitation|disponibilit|agenda|remise', re.I)
PLAN_BUTTON = {'type': 'Action.Submit', 'title': '📅 Planifier la remise du PC (Work IQ)', 'data': {'action': PLAN}}
DELAY = 'pilot_technician_delay'
HANDOVER_LOCATION = 'Support poste de travail · accueil (site fictif)'
DAYS = ('lun.', 'mar.', 'mer.', 'jeu.', 'ven.', 'sam.', 'dim.')
MONTHS = ('janv.', 'févr.', 'mars', 'avr.', 'mai', 'juin', 'juil.', 'août', 'sept.', 'oct.', 'nov.', 'déc.')
QUEUE_WORDS = re.compile(r'\b(tickets?|demandes?|file|queue|support|en cours|incidents?|liste)\b', re.I)
RESET_WORDS = re.compile(r'r[ée]initialis|\breset\b|repartir de z[ée]ro', re.I)
DOSSIER_WORDS = re.compile(r'dossier|camille', re.I)
QUEUE_MAX = 10
DASHBOARD_MAX = 5
LABELS = dict(TASK_TEMPLATE)
ARRIVAL = {'name': 'Camille (pilote fictif)', 'arrivalDate': '2026-12-01', 'arrivingUserId': OTHER_COLLABORATOR_ID}
CASE_PATH = '/api/tickets/' + TICKET_ID
SIMULATE = 'install'
FREE_INPUTS = ('delay_reason', 'note')
# Profil fictif : noms génériques, versions inventées. Rien n'est installé.
INSTALL_PLAN = (('Socle', 'Suite bureautique', '2410'), ('Socle', 'Navigateur d’entreprise', '131.0'),
                ('Socle', 'Teams', '24.11'), ('Socle', 'Client VPN', '5.3'),
                ('Métier', 'Supervision d’exploitation (client léger)', '5.2'),
                ('Métier', 'Gestion des signalements voyageurs', '3.1'),
                ('Métier', 'Cartographie réseau (lecture seule)', '11.4'))


def install_log(start: datetime | None = None) -> list[str]:
    clock = start or datetime.now(timezone.utc)
    stamp = lambda s: (clock + timedelta(seconds=s)).strftime('%H:%M:%S')
    lines = ['PS> Invoke-DeploiementPoste -Poste PC-FICTIF-0142 -Profil Exploitation -WhatIf',
             f'[{stamp(0)}] SIMULATION : aucune modification réelle du poste ni des licences',
             f'[{stamp(1)}] Catalogue autorisé ........ OK ({len(INSTALL_PLAN)} paquets, 0 hors catalogue)']
    for i, (kind, name, version) in enumerate(INSTALL_PLAN, 2):
        lines.append(f'[{stamp(i * 7)}] {kind:<6} | {name} {version} ... installé (exit 0)')
    end = len(INSTALL_PLAN) * 7 + 12
    lines += [f'[{stamp(end)}] Session de test : {len(INSTALL_PLAN)}/{len(INSTALL_PLAN)} applications lancées sans erreur',
              f'[{stamp(end + 2)}] Licences : 3 affectations fictives tracées',
              f'[{stamp(end + 3)}] Terminé, code retour 0. Attestez les contrôles avant de valider l’étape.']
    return lines


def install_card(lines: list[str]) -> dict[str, Any]:
    return {'type': 'AdaptiveCard', 'version': '1.4', 'body': [
        {'type': 'TextBlock', 'text': 'Journal d’installation (simulation)', 'weight': 'Bolder', 'wrap': True},
        {'type': 'Container', 'style': 'emphasis', 'items': [
            {'type': 'TextBlock', 'text': line, 'fontType': 'Monospace', 'size': 'Small', 'wrap': True,
             'spacing': 'None'} for line in lines]},
        {'type': 'TextBlock', 'text': 'Aucune écriture dans le ticketing : l’étape reste à valider avec ses contrôles.',
         'isSubtle': True, 'size': 'Small', 'wrap': True}]}


class TechnicianDesk:
    # Paramètres d'espace : le bureau RH en hérite avec ses propres actions et libellés.
    ACTION, HOME, QUEUE, DOSSIER = ACTION, HOME, QUEUE, DOSSIER
    PLAN, PLAN_PICK, PLAN_SEND = PLAN, PLAN_PICK, PLAN_SEND
    PLAN_TITLE, PLAN_WHAT, PLAN_KEY = '📅 Planifier la remise du PC', 'la remise du PC', 'handover'
    LOCATION = HANDOVER_LOCATION
    PLAN_NOTE = ('L’envoi crée l’événement dans votre agenda via Work IQ ; Outlook envoie l’invitation à Camille. '
                 'Le créneau est aussi proposé dans le dossier, et Camille est notifiée dans Teams.')
    RECORDED = 'Créneau proposé dans le dossier ; Camille est notifiée dans Teams.'
    SEARCH, SPACE = 'pilot_technician_search', 'Espace technicien'
    EVENT_SEND = 'pilot_technician_workiq_event'

    @property
    def owner(self) -> str:
        return self.profiles.technician

    def __init__(self, profiles: PilotProfiles, base_url: str, cards: ConversationStore, *, transport=None):
        if not is_local_api(base_url):
            raise ValueError('Le parcours pilote exige le bouchon embarqué sur loopback.')
        self.profiles, self.base_url, self.cards, self.transport = profiles, base_url, cards, transport
        # Teams envoie installationUpdate, membersAdded et le message presque en même temps :
        # on sérialise les tours pour que les emplacements de carte ne se concurrencent pas.
        self._lock = asyncio.Lock()
        # Appelé après chaque écriture vérifiée, hors verrou : notification proactive immédiate.
        self.on_change = None
        # Fourni par l'hôte : supprime le dossier pilote et réarme accueil, suivi et historique.
        self.on_reset = None
        # Fourni par l'hôte si une toolbox Work IQ est configurée (agenda délégué du technicien).
        self.scheduler = None
        # Fourni par l'hôte : extraction par le modèle des champs qu'aucune règle n'a reconnus.
        self.extractor = None
        # Fourni par l'hôte (WORKIQ_FUNCTIONS) : question libre → modèle avec les fonctions Work IQ (lecture et
        # proposition seulement ; toute écriture passe par une carte de confirmation).
        self.workiq_agent = None
        # Fourni par l'hôte : événement métier vérifié (étape, retard, arrivée...) pour prévenir les autres profils.
        self.on_event = None
        # Fourni par l'hôte pour le tour en cours : indicateur de saisie pendant une recherche Work IQ (~20 s).
        self.progress = None
        self._changed = False
        self._events: list[dict[str, Any]] = []
        self._pending: set[asyncio.Task] = set()

    async def remember(self, reference: dict[str, Any]) -> None:
        """Référence de la conversation personnelle, pour les notifications proactives vers cet espace."""
        key = f'desk-conversation:{self.owner}'
        stored = await self.cards.get(key) or {}
        if (stored.get('conversation') or {}).get('id') != (reference.get('conversation') or {}).get('id'):
            await self.cards.set(key, reference)

    def _nav(self) -> list[dict[str, Any]]:
        return [{'type': 'Action.Submit', 'title': 'Voir la file support', 'data': {'action': self.QUEUE}},
                {'type': 'Action.Submit', 'title': 'Accueil', 'data': {'action': self.HOME}}]

    def plan_button(self) -> dict[str, Any]:
        return {**PLAN_BUTTON, 'data': {'action': self.PLAN}}

    async def drain(self, timeout: float = 20) -> None:
        """Attend les notifications en cours avant la fin de la requête hébergée.

        Une tâche laissée en arrière-plan peut être suspendue avec le conteneur une fois la
        réponse rendue ; elle ne partirait alors qu'au balayage suivant de la routine.
        """
        pending = [t for t in self._pending if not t.done()]
        if pending:
            await asyncio.wait(pending, timeout=timeout)

    async def _fire(self, changed: bool, events: list[dict[str, Any]]) -> None:
        if changed and self.on_change is not None:
            try:
                await self.on_change()
            except Exception as exc:
                logger.warning('technician_on_change_failed: %s: %s', type(exc).__name__, str(exc)[:200])
        for item in events if self.on_event is not None else []:
            try:
                await self.on_event(item)
            except Exception as exc:
                logger.warning('desk_event_failed: %s: %s', type(exc).__name__, str(exc)[:200])

    async def _offer(self, title: str, caption: str, command: dict[str, Any], body: list[dict[str, Any]] | None = None,
                     simulate: bool = False, extra: list[dict[str, Any]] | None = None) -> Reply:
        # Emplacements bornés : FoundryStorage crée un store par clé SDK.
        slot = {'declare': '0', 'arrival': '2', 'delay': '3', 'follow': '3'}.get(command['op'], '1')
        key = self._card_key(slot)
        previous = await self.cards.get(key) or {}
        if previous.get('command') == command and previous.get('expires', 0) > time.time():
            handle = previous['handle']
        else:
            handle = slot + secrets.token_hex(20)
            try:
                await self.cards.set(key, {'handle': handle, 'command': command, 'expires': time.time() + 900})
            except Exception as exc:
                # Un autre tour a peut-être déjà écrit la même carte : on la réutilise.
                current = await self.cards.get(key) or {}
                if current.get('command') != command or current.get('expires', 0) <= time.time():
                    raise
                logger.info('technician_card_reused_after_%s', type(exc).__name__)
                handle = current['handle']
        actions = [{'type': 'Action.Submit', 'title': caption, 'data': {'action': self.ACTION, 'handle': handle}}]
        if simulate:
            actions.append({'type': 'Action.Submit', 'title': 'Lancer l’installation (simulation)',
                               'data': {'action': self.ACTION, 'handle': handle, 'simulate': SIMULATE}})
        actions += extra or []
        actions += self._nav()
        return Reply(title, [{'type': 'AdaptiveCard', 'version': '1.4',
                             'body': body or [{'type': 'TextBlock', 'text': title, 'wrap': True}],
                             'actions': actions}])

    @staticmethod
    def _who(detail) -> tuple[str, str, str]:
        """Prénom ou nom affiché, référence et date d'arrivée longue d'un dossier d'arrivée."""
        return who(detail)

    @classmethod
    def _procedure_body(cls, detail, task, missing: list[str]) -> list[dict[str, Any]]:
        ticket, procedure = detail['ticket'], PROCEDURES[task['key']]
        name, reference, arrival = cls._who(detail)
        state = {'done': '✅ Réalisée', 'todo': '⏳ À venir'}
        facts = [{'title': LABELS[t['key']],
                  'value': '▶ En cours' if t['id'] == task['id'] else state.get(t['status'], t['status'])}
                 for t in detail['tasks']]
        text = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
        body = [text(f'Espace technicien · {name} · {reference}', weight='Bolder', size='Medium'),
                text(f"{ticket['done']}/{ticket['total']} étapes réalisées · arrivée prévue le {arrival}",
                     isSubtle=True, spacing='None'),
                {'type': 'FactSet', 'facts': facts},
                text(f"Étape en cours : {LABELS[task['key']]}", weight='Bolder', separator=True),
                text(f'🎯 {procedure.objective}'),
                text('Procédure (à réaliser hors assistant)', weight='Bolder'),
                text('\n'.join(f'{i}. {step}' for i, step in enumerate(procedure.steps, 1)), spacing='None'),
                text('Contrôles avant validation', weight='Bolder')]
        if missing:
            body.append(text('Validation refusée, rien n’a été enregistré. Contrôles manquants : '
                             + ' ; '.join(procedure.label(c) for c in missing) + '.', color='Attention'))
        body += [{'type': 'Input.Toggle', 'id': check_id, 'title': label, 'value': 'false',
                  'valueOn': 'true', 'valueOff': 'false', 'wrap': True} for check_id, label in procedure.checks]
        body += [text(f'📎 Preuve attendue : {procedure.evidence}'),
                 text(f'⚠️ {procedure.caution}', color='Warning'),
                 text(f'Source : {SOURCE}. Attestation dans le ticketing fictif ; aucune action réelle sur les '
                      'comptes, droits, MFA, logiciels ou équipements.', isSubtle=True, size='Small')]
        return body

    def _card_key(self, slot: str) -> str:
        return f'pilot-card:{self.profiles.tenant}:{self.owner}:{TICKET_ID}:{slot}'

    async def _detail(self, http: httpx.AsyncClient, ticket_id: str = TICKET_ID):
        if ticket_id != TICKET_ID:
            # Autre dossier d'arrivée : vue support, doit rester un dossier d'arrivée.
            response = await http.get(f'/api/tickets/{ticket_id}', params={'support': 'true'})
            if response.status_code == 404:
                return None
            detail = response.raise_for_status().json()
            if detail['ticket']['id'] != ticket_id or detail['ticket']['kind'] != 'onboarding':
                raise ValueError('Dossier inattendu.')
            return detail
        # Vue support : le dossier peut avoir été déclaré par les RH (le technicien n'en est alors pas le demandeur).
        response = await http.get(CASE_PATH, params={'support': 'true'})
        if response.status_code == 404:
            return None
        detail = response.raise_for_status().json()
        ticket = detail['ticket']
        if (ticket['id'], ticket['reference'], ticket['beneficiaryId'], ticket['kind']) != (
                TICKET_ID, REFERENCE, OTHER_COLLABORATOR_ID, 'onboarding'):
            raise ValueError('Dossier inattendu.')
        return detail

    async def _screen(self, detail, missing: list[str] | None = None) -> Reply:
        if detail is None:
            return await self._offer('Espace technicien · Arrivée fictive de Camille le 1er décembre 2026. '
                                     'Aucun dossier déclaré.', 'Déclarer cette arrivée', {'op': 'declare'})
        ticket = detail['ticket']
        name, reference, _ = self._who(detail)
        title = f"Espace technicien · {name} · {reference} : {ticket['done']}/{ticket['total']} étapes réalisées."
        task = next((t for t in detail['tasks'] if t['status'] == 'todo'), None)
        if task is None:
            return Reply(title + ' Dossier complet. Écrivez « accueil » pour le tableau de bord ou « tickets » '
                                 'pour la file support.')
        label = LABELS[task['key']]
        command = {'op': 'complete', 'ticket': ticket['id'], 'task': task['id'], 'key': task['key'],
                   'version': task['version']}
        # La planification Work IQ invite Camille (compte Teams du pilote) : les arrivées fictives n'en ont pas.
        delay = {'type': 'Action.Submit', 'title': '⚠️ Signaler un retard',
                 'data': {'action': DELAY, 'ticketId': ticket['id']}}
        return await self._offer(title + f' Validez « {label} » après la procédure et ses contrôles.',
                                 f'Valider : {label}', command, self._procedure_body(detail, task, missing or []),
                                 simulate=task['key'] == 'software',
                                 extra=[delay] + ([self.plan_button()] if ticket['id'] == TICKET_ID else []))

    async def _search(self, question: str) -> Reply:
        """Question libre → Work IQ (SharePoint, fichiers, messages) avec les droits délégués de la personne."""
        question = ' '.join(question.split())[:300]
        home = {'type': 'Action.Submit', 'title': 'Accueil', 'data': {'action': self.HOME}}
        if self.scheduler is None:
            return Reply('La recherche Work IQ n’est pas configurée dans cet environnement.',
                         [{'type': 'AdaptiveCard', 'version': '1.4', 'body': [{'type': 'TextBlock', 'wrap': True,
                           'text': 'Recherche Work IQ indisponible (toolbox non configurée).'}], 'actions': [home]}])
        if self.progress is not None:
            try:
                await self.progress()
            except Exception:  # noqa: BLE001 — l'indicateur de saisie est facultatif
                pass
        if self.workiq_agent is not None:
            reply = await self._search_with_functions(question)
            if reply is not None:
                return reply
        try:
            answer = await self.scheduler.ask(question)
        except WorkIQConsentRequired as exc:
            return Reply('Autorisez une fois Work IQ pour chercher dans Microsoft 365 avec vos droits, puis '
                         'cliquez « Réessayer ».', [consent_card(exc.url, self.SEARCH, question, self.HOME)])
        except Exception as exc:
            logger.warning('workiq_search_unavailable: %s: %s', type(exc).__name__, str(exc)[:200])
            return Reply('Work IQ n’a pas pu répondre pour le moment. Réessayez dans un instant.', [{
                'type': 'AdaptiveCard', 'version': '1.4', 'body': [{'type': 'TextBlock', 'wrap': True,
                 'text': 'Work IQ n’a pas pu répondre pour le moment.'}], 'actions': [
                    {'type': 'Action.Submit', 'title': 'Réessayer', 'data': {'action': self.SEARCH, 'q': question}},
                    home]}])
        first = answer.split('\n', 1)[0]
        return Reply(f'Work IQ : {first[:300]}', [answer_card(question, answer, self.SPACE, [home])])

    async def _search_with_functions(self, question: str) -> Reply | None:
        """Le modèle choisit la fonction Work IQ ; None = modèle indisponible, la recherche directe prend le relais."""
        from .workiq_functions import WorkIQFunctions

        home = {'type': 'Action.Submit', 'title': 'Accueil', 'data': {'action': self.HOME}}
        functions = WorkIQFunctions(self.scheduler)
        try:
            answer = (await self.workiq_agent(question, functions, self.SPACE) or '').strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning('workiq_agent_failed: %s: %s', type(exc).__name__, str(exc)[:200])
            if functions.consent_url is None and functions.proposal is None:
                return None
            answer = ''
        if functions.consent_url:
            return Reply('Connectez une fois Work IQ à votre compte Microsoft 365, puis cliquez « Réessayer ».',
                         [consent_card(functions.consent_url, self.SEARCH, question, self.HOME)])
        if functions.proposal:
            return await self._event_offer(functions.proposal, answer)
        if not answer:
            return None
        first = answer.split('\n', 1)[0]
        return Reply(f'Work IQ : {first[:300]}', [answer_card(question, answer, self.SPACE, [home],
                                                              cited='\n'.join([answer, *functions.answers]))])

    async def _event_offer(self, proposal: dict[str, Any], answer: str) -> Reply:
        """Carte de confirmation : l'événement proposé par le modèle n'est créé que sur « Envoyer l'invitation »."""
        token = secrets.token_hex(16)
        await self.cards.set(self._card_key('event'), {'token': token, 'expires': time.time() + PLAN_TTL,
                                                       'proposal': proposal})
        start, end = (datetime.fromisoformat(proposal[k]) for k in ('start', 'end'))
        text = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
        facts = [{'title': 'Objet', 'value': proposal['subject']},
                 {'title': 'Créneau', 'value': self._slot_label(start, end)},
                 {'title': 'Participants', 'value': 'Vous (organisateur) · ' + ', '.join(proposal['attendees'])}]
        if proposal.get('location'):
            facts.append({'title': 'Lieu', 'value': proposal['location']})
        body = [text('Proposition d’événement (Work IQ)', weight='Bolder', size='Medium'),
                {'type': 'FactSet', 'facts': facts}]
        if answer:
            body.append(text(to_card_markdown(answer)[:1500], isSubtle=True))
        body.append(text('Rien n’est créé tant que vous ne cliquez pas « Envoyer l’invitation » : l’événement est '
                         'alors créé dans votre agenda avec vos droits, et Outlook envoie l’invitation.',
                         isSubtle=True, size='Small'))
        return Reply(f"Proposition : « {proposal['subject']} » le {self._slot_label(start, end)}. "
                     'Confirmez sur la carte pour envoyer l’invitation.',
                     [{'type': 'AdaptiveCard', 'version': '1.4', 'body': body, 'actions': [
                         {'type': 'Action.Submit', 'title': 'Envoyer l’invitation',
                          'data': {'action': self.EVENT_SEND, 'token': token}},
                         {'type': 'Action.Submit', 'title': 'Annuler', 'data': {'action': self.HOME}}]}])

    async def _event_send(self, token) -> Reply:
        record = await self.cards.get(self._card_key('event')) or {}
        if (not isinstance(token, str) or not re.fullmatch('[0-9a-f]{32}', token)
                or not secrets.compare_digest(record.get('token', ''), token) or record.get('expires', 0) <= time.time()):
            return Reply('Proposition expirée ou déjà utilisée. Rien n’a été envoyé.')
        # Usage unique : un double clic ne crée pas deux événements.
        await self.cards.delete(self._card_key('event'))
        proposal = record['proposal']
        start, end = (datetime.fromisoformat(proposal[k]) for k in ('start', 'end'))
        label = self._slot_label(start, end)
        home = {'type': 'Action.Submit', 'title': 'Accueil', 'data': {'action': self.HOME}}
        html = ''.join(f'<p>{html_escape(line)}</p>' for line in proposal.get('description', '').splitlines() if line)
        compose = outlook_compose_link(subject=proposal['subject'], body=proposal.get('description', ''), start=start,
                                       end=end, attendees=proposal['attendees'], location=proposal.get('location', ''))
        manual = lambda reason: Reply(f'{reason} Ouvrez l’invitation pré-remplie dans Outlook.', [{
            'type': 'AdaptiveCard', 'version': '1.4', 'body': [
                {'type': 'TextBlock', 'wrap': True, 'text': reason, 'color': 'Warning'}], 'actions': [
                {'type': 'Action.OpenUrl', 'title': 'Ouvrir l’invitation dans Outlook', 'url': compose}, home]}])
        if self.scheduler is None:
            return manual('Work IQ n’est pas configuré : rien n’a été créé.')
        try:
            event = await self.scheduler.create_event(subject=proposal['subject'], start=start, end=end,
                                                      attendees=proposal['attendees'], html=html,
                                                      location=proposal.get('location', ''))
        except WorkIQConsentRequired as exc:
            return Reply('Connectez une fois Work IQ à votre compte, puis relancez la demande. Rien n’a été créé.',
                         [consent_card(exc.url, self.SEARCH, proposal['subject'], self.HOME)])
        except WorkIQPolicyDenied:
            return manual('La politique Work IQ du tenant refuse la création d’événements : rien n’a été créé.')
        except WorkIQUncertain:
            return Reply(f'Résultat de l’envoi non vérifié pour le {label} : contrôlez votre agenda Outlook avant '
                         'toute nouvelle tentative.')
        except Exception as exc:
            logger.warning('workiq_event_unavailable: %s: %s', type(exc).__name__, str(exc)[:200])
            return manual('Work IQ n’a pas pu créer l’événement ; rien n’a été créé.')
        actions = [home]
        if isinstance(event.get('webLink'), str) and event['webLink'].startswith('https://'):
            actions.insert(0, {'type': 'Action.OpenUrl', 'title': 'Ouvrir dans Outlook', 'url': event['webLink']})
        return Reply(f"Invitation « {proposal['subject']} » envoyée pour le {label}.", [{
            'type': 'AdaptiveCard', 'version': '1.4', 'body': [
                {'type': 'TextBlock', 'wrap': True, 'text': '✅ Invitation envoyée', 'weight': 'Bolder',
                 'size': 'Medium', 'color': 'Good'},
                {'type': 'FactSet', 'facts': [{'title': 'Objet', 'value': proposal['subject']},
                                              {'title': 'Créneau', 'value': label}]},
                {'type': 'TextBlock', 'wrap': True, 'isSubtle': True, 'size': 'Small',
                 'text': 'Événement créé dans votre agenda par le serveur Agenda Work IQ, avec vos droits.'}],
            'actions': actions}])

    async def _created(self, detail, created: dict[str, Any]) -> Reply:
        reply = await self._screen(detail)
        reply.text = f"Arrivée déclarée : {created['reference']}. {reply.text}"
        return reply

    async def alert(self, event: dict[str, Any], send) -> None:
        """Notification proactive au technicien : arrivée déclarée ou relance par les RH, nouvelle demande."""
        kind, ticket_id = event.get('kind'), event.get('ticket')
        if kind not in ('arrival', 'follow', 'request') or not isinstance(ticket_id, str):
            return
        text = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
        if kind == 'request':
            lead = f"🆕 Nouvelle demande {event.get('reference', '')} de {event.get('who') or 'un collaborateur'} : " \
                   f"{event.get('title', '')}"
            open_action = {'type': 'Action.Submit', 'title': 'Voir la demande',
                           'data': {'action': OPEN, 'ticketId': ticket_id}}
        else:
            lead = (f"📥 Nouvelle arrivée déclarée par les RH : {event.get('name', '')}, le {event.get('date', '')} "
                    f"({event.get('reference', '')}). Les étapes vous attendent." if kind == 'arrival' else
                    f"📣 Relance RH sur {event.get('reference', '')} ({event.get('name', '')}) : "
                    f"{event.get('note') or 'merci de faire le point sur les étapes en retard.'}")
            open_action = {'type': 'Action.Submit', 'title': 'Ouvrir le dossier',
                           'data': {'action': DOSSIER, 'ticketId': ticket_id}}
        await send(self.owner, Reply(lead, [{'type': 'AdaptiveCard', 'version': '1.4', 'body': [
            text('Espace technicien · notification', weight='Bolder', size='Small', isSubtle=True), text(lead)],
            'actions': [open_action, {'type': 'Action.Submit', 'title': 'Tableau de bord',
                                      'data': {'action': HOME}}]}]))

    async def _delay_offer(self, http: httpx.AsyncClient, ticket_id: str) -> Reply:
        """Retard sur l'étape en cours : motif à choisir, publié aux RH après confirmation (commentaire public)."""
        detail = await self._detail(http, ticket_id)
        task = next((t for t in (detail or {}).get('tasks') or [] if t['status'] == 'todo'), None)
        if detail is None or task is None:
            return Reply('Aucune étape ouverte sur ce dossier : rien à signaler.')
        name, reference, arrival = self._who(detail)
        text = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
        body = [text(f'⚠️ Signaler un retard · {name} · {reference}', weight='Bolder', size='Medium'),
                text(f"Étape concernée : **{LABELS[task['key']]}** · arrivée prévue le {arrival}."),
                {'type': 'Input.ChoiceSet', 'id': 'delay_reason', 'value': DELAY_REASONS[0][0], 'style': 'expanded',
                 'choices': [{'title': label, 'value': value} for value, label in DELAY_REASONS]},
                {'type': 'Input.Text', 'id': 'note', 'maxLength': 300, 'isMultiline': True,
                 'placeholder': 'Précision facultative (ex. livraison attendue jeudi)'},
                text('Le retard est tracé dans le dossier (commentaire visible des RH) et les RH sont prévenues dans '
                     'Teams. Aucune autre modification.', isSubtle=True, size='Small')]
        return await self._offer(f"Retard sur « {LABELS[task['key']]} » ({reference}) : choisissez le motif.",
                                 'Prévenir les RH', {'op': 'delay', 'ticket': ticket_id, 'key': task['key']}, body)

    async def _arrival_offer(self, http: httpx.AsyncClient, text: str) -> Reply:
        """Déclaration en langage naturel : aperçu à confirmer, rien n'est créé avant le clic."""
        today = datetime.now(PARIS).date()
        raw = parse_arrival(text, today)
        if self.extractor is not None and (not raw.get('name') or not raw.get('arrivalDate')):
            try:
                guess = await self.extractor(text)
                raw.update({k: v for k, v in (guess or {}).items() if not raw.get(k)})
            except Exception as exc:
                logger.warning('arrival_extraction_failed: %s', type(exc).__name__)
        fields, missing = clean_arrival(raw, today)
        return await self._arrival_preview(http, fields, missing)

    def _arrival_payload(self, fields: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
        return payload

    async def _arrival_preview(self, http: httpx.AsyncClient, fields: dict[str, Any], missing: list[str]) -> Reply:
        text_block = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
        if missing:
            return Reply(f"Pour déclarer une arrivée, il me manque {' et '.join(missing)}.", [{
                'type': 'AdaptiveCard', 'version': '1.4', 'body': [
                    text_block('Déclarer une arrivée', weight='Bolder', size='Medium'),
                    text_block(f"Il me manque {' et '.join(missing)}. Exemple : « Déclare l’arrivée de Jordan Martin le "
                               "5 janvier, service Comptabilité, site Saint-Denis, manager … »"),
                    text_block('Le service, le site et le manager sont facultatifs.', isSubtle=True, size='Small')],
                'actions': [{'type': 'Action.Submit', 'title': 'Accueil', 'data': {'action': self.HOME}}]}])
        people = (await http.get('/api/people')).raise_for_status().json()
        manager = match_person(fields.get('manager'), people)
        payload = self._arrival_payload(fields, {
            'name': fields['name'], 'arrivalDate': fields['arrivalDate'], 'department': fields.get('department'),
            'location': fields.get('location'), 'managerId': manager['id'] if manager else None})
        manager_label = (manager['name'] if manager else
                         f"{fields['manager']} (hors annuaire du pilote, non rattaché)" if fields.get('manager') else '—')
        body = [text_block('Nouvelle arrivée · aperçu', weight='Bolder', size='Medium'),
                {'type': 'FactSet', 'facts': [
                    {'title': 'Nom', 'value': fields['name']},
                    {'title': 'Arrivée', 'value': long_date(fields['arrivalDate'])},
                    {'title': 'Service', 'value': fields.get('department') or '—'},
                    {'title': 'Site', 'value': fields.get('location') or '—'},
                    {'title': 'Manager', 'value': manager_label}]},
                text_block('Étapes créées : ' + ', '.join(label for _, label in TASK_TEMPLATE) + '.', spacing='Small'),
                text_block('Vérifiez avant de confirmer. Rien n’est créé tant que vous ne cliquez pas ; pour corriger, '
                           'réécrivez simplement la demande.', isSubtle=True, size='Small')]
        return await self._offer(f"Nouvelle arrivée : {fields['name']}, {long_date(fields['arrivalDate'])}. "
                                 'Confirmez pour créer le dossier.', 'Déclarer cette arrivée',
                                 {'op': 'arrival', 'payload': payload}, body)

    @staticmethod
    async def _queue(http: httpx.AsyncClient) -> Reply:
        rows = (await http.get('/api/tickets', params={'support': 'true'})).raise_for_status().json()
        requests = [r for r in rows if r.get('kind') != 'onboarding' and r.get('status') not in ('resolved', 'closed')]
        text = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
        body = [text('Espace technicien · File support', weight='Bolder', size='Medium'),
                text(f'{len(requests)} demande(s) ouverte(s), la plus récente en premier.', isSubtle=True,
                     spacing='None')]
        for row in requests[:QUEUE_MAX]:
            meta = ' · '.join(filter(None, (row.get('category'), row.get('requester'),
                                            ticket_status_label(row.get('status')),
                                            datetime_label(row.get('updatedAt'), 'Europe/Paris'))))
            body.append({'type': 'Container', 'separator': True,
                         'selectAction': {'type': 'Action.Submit', 'data': {'action': OPEN, 'ticketId': row['id']}},
                         'items': [text(f"**{row['reference']}** · {row['title']}"),
                                   text(meta, isSubtle=True, size='Small', spacing='None')]})
        if not requests:
            body.append(text('Aucune demande ouverte pour le moment.'))
        lead = (f"File support : {len(requests)} demande(s) ouverte(s)"
                + (f", dont {', '.join(r['reference'] for r in requests[:3])}." if requests else '.'))
        return Reply(lead, [{'type': 'AdaptiveCard', 'version': '1.4', 'body': body, 'actions': [
            {'type': 'Action.Submit', 'title': 'Actualiser', 'data': {'action': QUEUE}},
            {'type': 'Action.Submit', 'title': 'Ouvrir le dossier d’arrivée', 'data': {'action': DOSSIER}},
            {'type': 'Action.Submit', 'title': 'Accueil', 'data': {'action': HOME}}]}])

    async def _active(self) -> dict[str, Any]:
        """Dossier sur lequel le technicien travaille, mémorisé entre les tours et les conteneurs."""
        return await self.cards.get(self._card_key('active')) or {}

    async def _open(self, http: httpx.AsyncClient, ticket_id: str | None) -> Reply:
        """Ouvre un dossier choisi et le mémorise comme dossier actif."""
        if ticket_id and ticket_id != TICKET_ID:
            if not re.fullmatch('[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', ticket_id):
                return await self._dashboard(http, 'Dossier inconnu. Choisissez-en un dans la liste.')
            row = (await http.get(f'/api/tickets/{ticket_id}', params={'support': 'true'})).raise_for_status().json()
            await self.cards.set(self._card_key('active'), {'ticketId': ticket_id,
                                                            'reference': row['ticket']['reference']})
            if row['ticket']['kind'] == 'onboarding':
                # Tout dossier d'arrivée se traite étape par étape, comme celui de Camille.
                return await self._screen(await self._detail(http, ticket_id))
            return await self._ticket(http, ticket_id)
        detail = await self._detail(http)
        if detail is None and not ticket_id:
            return await self._dashboard(http, 'Choisissez un dossier dans la liste, ou déclarez l’arrivée de Camille.')
        await self.cards.set(self._card_key('active'), {'ticketId': TICKET_ID, 'reference': REFERENCE})
        return await self._screen(detail)

    async def _dashboard(self, http: httpx.AsyncClient, lead: str = '') -> Reply:
        """Vue d'ensemble multi-utilisateurs : dossiers d'arrivée et demandes ouvertes, en lecture seule."""
        rows = (await http.get('/api/tickets', params={'support': 'true'})).raise_for_status().json()
        active = [r for r in rows if r.get('status') not in ('resolved', 'closed')]
        arrivals = [r for r in active if r.get('kind') == 'onboarding']
        requests = [r for r in active if r.get('kind') != 'onboarding']
        people = {r.get('beneficiaryId') or r.get('requesterId') for r in active} - {None}
        detail = await self._detail(http)
        text = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
        row = lambda title, meta, data: {'type': 'Container', 'separator': True,
                                         'selectAction': {'type': 'Action.Submit', 'data': data},
                                         'items': [text(title), text(meta, isSubtle=True, size='Small', spacing='None')]}
        body = [text('Espace technicien · Tableau de bord', weight='Bolder', size='Medium')]
        if lead:
            body.append(text(lead, color='Good'))
        active = await self._active()
        if active.get('ticketId') == TICKET_ID and detail is None:
            active = {}
        body.append({'type': 'FactSet', 'facts': [
            {'title': 'Dossiers d’arrivée en cours', 'value': str(len(arrivals))},
            {'title': 'Demandes ouvertes', 'value': str(len(requests))},
            {'title': 'Utilisateurs suivis', 'value': str(len(people))},
            {'title': 'Dossier actif', 'value': active.get('reference') or 'aucun (choisissez ci-dessous)'}]})
        body.append(text('Dossiers d’arrivée · cliquez pour travailler dessus', weight='Bolder', separator=True))
        for r in arrivals[:DASHBOARD_MAX]:
            meta = ' · '.join(filter(None, (f"{r.get('done', 0)}/{r.get('total', 0)} étapes",
                                            f"arrivée {r['arrivalDate']}" if r.get('arrivalDate') else None,
                                            ticket_status_label(r.get('status')),
                                            '▶ actif' if r['id'] == active.get('ticketId') else None)))
            body.append(row(f"**{r['reference']}** · {r['title']}", meta, {'action': DOSSIER, 'ticketId': r['id']}))
        if detail is None:
            body.append(text('Arrivée fictive de Camille le 1er décembre 2026 : aucun dossier déclaré.',
                             color='Attention'))
        body.append(text('Demandes ouvertes', weight='Bolder', separator=True))
        for r in requests[:DASHBOARD_MAX]:
            meta = ' · '.join(filter(None, (r.get('category'), r.get('requester'), ticket_status_label(r.get('status')),
                                            datetime_label(r.get('updatedAt'), 'Europe/Paris'))))
            body.append(row(f"**{r['reference']}** · {r['title']}", meta, {'action': OPEN, 'ticketId': r['id']}))
        if not requests:
            body.append(text('Aucune demande ouverte pour le moment.'))
        if len(requests) > DASHBOARD_MAX:
            body.append(text(f'… et {len(requests) - DASHBOARD_MAX} autre(s) dans la file support.', isSubtle=True))
        body.append(text('🔎 Posez une question (procédure, document SharePoint, échange récent…) : Work IQ cherche '
                         'dans Microsoft 365 avec vos droits.', isSubtle=True, size='Small', separator=True))
        actions = [{'type': 'Action.Submit', 'title': 'Voir la file support', 'data': {'action': QUEUE}},
                   *([self.plan_button()] if detail is not None else []),
                   {'type': 'Action.Submit', 'title': 'Réinitialiser la démo', 'data': {'action': RESET}}]
        summary = (f'Tableau de bord : {len(arrivals)} dossier(s) d’arrivée en cours, {len(requests)} demande(s) '
                   f'ouverte(s). Choisissez un dossier pour travailler dessus.')
        cards = [{'type': 'AdaptiveCard', 'version': '1.4', 'body': body, 'actions': actions}]
        if detail is None:
            # Seule action possible sur l'arrivée de Camille tant qu'elle n'est pas déclarée.
            cards += (await self._screen(None)).cards
        return Reply(f'{lead} {summary}'.strip(), cards)

    async def _reset_offer(self) -> Reply:
        token = secrets.token_hex(16)
        await self.cards.set(self._card_key('reset'), {'token': token, 'expires': time.time() + RESET_TTL})
        text = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
        return Reply('Réinitialiser la démo ? Confirmez sur la carte.', [{'type': 'AdaptiveCard', 'version': '1.4', 'body': [
            text('Réinitialiser la démo ?', weight='Bolder', size='Medium'),
            text(f'• Supprime le dossier d’arrivée de Camille ({REFERENCE}) et ses étapes.'),
            text('• Réarme l’accueil proactif et efface l’historique de conversation des profils pilotes.',
                 spacing='None'),
            text('• Les demandes fictives de référence restent en place. Aucune donnée réelle n’est touchée.',
                 spacing='None'),
            text(f'Cette carte expire dans {RESET_TTL // 60} minutes.', isSubtle=True, size='Small')], 'actions': [
            {'type': 'Action.Submit', 'title': 'Confirmer la réinitialisation',
             'data': {'action': RESET_CONFIRM, 'token': token}},
            {'type': 'Action.Submit', 'title': 'Annuler', 'data': {'action': HOME}}]}])

    async def _reset(self, http: httpx.AsyncClient, token) -> Reply:
        key = self._card_key('reset')
        record = await self.cards.get(key) or {}
        if (not isinstance(token, str) or not re.fullmatch('[0-9a-f]{32}', token)
                or not secrets.compare_digest(record.get('token', ''), token) or record.get('expires', 0) <= time.time()):
            return Reply('Carte de réinitialisation expirée ou déjà utilisée. Rien n’a été supprimé.')
        await self.cards.delete(key)
        if self.on_reset is None:
            return Reply('Réinitialisation indisponible dans cet environnement. Rien n’a été supprimé.')
        await self.on_reset()
        return await self._dashboard(http, 'Démo réinitialisée : dossier de Camille supprimé, accueil et '
                                           'historique réarmés.')

    # ------------------------------------------------------ Work IQ : remise du PC
    @staticmethod
    def _slot_label(start: datetime, end: datetime) -> str:
        s, e = start.astimezone(PARIS), end.astimezone(PARIS)
        return f'{DAYS[s.weekday()]} {s.day} {MONTHS[s.month - 1]} · {s:%H:%M}–{e:%H:%M}'

    @staticmethod
    def _invitation(detail, organizer: str) -> dict[str, Any]:
        ticket = detail['ticket']
        pending = {t['key'] for t in detail['tasks'] if t['status'] != 'done'}
        prepare = ['Pièce d’identité (contrôle à la remise).',
                   'Smartphone pour l’enrôlement MFA, réalisé sur place avec le support.',
                   'Aucun mot de passe n’est envoyé par courriel ou par chat : les identifiants provisoires sont '
                   'remis en main propre.']
        if 'charter' in pending:
            prepare.insert(0, 'Signer la charte informatique avant le rendez-vous (lien dans l’assistant Teams).')
        steps = ['Vérification d’identité, remise du PC et du chargeur.',
                 'Première connexion et changement du mot de passe provisoire.',
                 'Enrôlement MFA et test de connexion.',
                 'Vérification de Teams, Outlook et du portail d’assistance.']
        remaining = [LABELS[k] for k, _ in TASK_TEMPLATE if k in pending and k != 'pc_handover']
        subject = f'Remise du PC · Camille · {REFERENCE}'
        items = lambda rows: ''.join(f'<li>{r}</li>' for r in rows)
        html = (f'<p>Bonjour Camille,</p><p>Ce rendez-vous de 30 minutes finalise votre arrivée '
                f'(dossier <b>{REFERENCE}</b>, {ticket["done"]}/{ticket["total"]} étapes réalisées).</p>'
                f'<p><b>À préparer</b></p><ul>{items(prepare)}</ul><p><b>Déroulé</b></p><ul>{items(steps)}</ul>'
                + (f'<p><b>Étapes encore ouvertes côté support</b> : {", ".join(remaining)}.</p>' if remaining else '')
                + f'<p>Lieu : {HANDOVER_LOCATION}.<br/>Organisateur : {organizer or "support poste de travail"}.</p>'
                '<p><i>Invitation préparée par l’assistant Teams d’onboarding (POC, données fictives).</i></p>')
        plain = (f'Dossier {REFERENCE} ({ticket["done"]}/{ticket["total"]} étapes). À préparer : '
                 + ' '.join(prepare) + ' Déroulé : ' + ' '.join(steps))
        return {'subject': subject, 'html': html, 'plain': plain, 'prepare': prepare, 'steps': steps,
                'remaining': remaining}

    async def _plan(self, http: httpx.AsyncClient, identity: UserIdentity) -> Reply:
        detail = await self._detail(http)
        if detail is None:
            return await self._dashboard(http, f'Déclarez d’abord l’arrivée de Camille pour planifier {self.PLAN_WHAT}.')
        arrival = datetime.fromisoformat((detail.get('onboarding') or {}).get('arrivalDate')
                                         or detail['ticket'].get('arrivalDate') or ARRIVAL['arrivalDate']).date()
        today = datetime.now(PARIS).date()
        first = max(arrival, today)
        days = [d for d in (first + timedelta(days=i) for i in range(7)) if d.weekday() < 5][:3]
        start = datetime.combine(days[0], datetime.min.time(), PARIS)
        end = datetime.combine(days[-1], datetime.max.time().replace(microsecond=0), PARIS)
        now = datetime.now(timezone.utc) + timedelta(hours=1)
        found, note, guest = None, '', ('Camille', '')
        if self.scheduler is not None:
            try:
                found = await self.scheduler.availability(identity.object_id, self.profiles.newcomer, start, end)
                guest = (found.guest_name or 'Camille', found.guest_mail)
            except WorkIQConsentRequired as exc:
                text = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
                return Reply('Autorisez une fois l’accès Work IQ à votre agenda, puis relancez la planification.', [{
                    'type': 'AdaptiveCard', 'version': '1.4', 'body': [
                        text('🔐 Autoriser Work IQ (une seule fois)', weight='Bolder', size='Medium'),
                        text('Pour lire vos disponibilités et envoyer l’invitation en votre nom, connectez une fois '
                             'Work IQ à votre compte (droits délégués, jamais applicatifs).'),
                        text('Connectez-vous avec votre compte professionnel, fermez l’onglet, puis cliquez '
                             '« Réessayer ».', isSubtle=True, size='Small')], 'actions': [
                        {'type': 'Action.OpenUrl', 'title': 'Autoriser Work IQ', 'url': exc.url},
                        {'type': 'Action.Submit', 'title': 'Réessayer', 'data': {'action': self.PLAN}},
                        {'type': 'Action.Submit', 'title': 'Accueil', 'data': {'action': self.HOME}}]}])
            except WorkIQUnavailable as exc:
                logger.warning('workiq_availability_unavailable: %s', exc)
                note = ('Work IQ indisponible pour ce tour (consentement ou politique du tenant) : créneaux '
                        'calculés sur les heures ouvrées seulement, sans lecture d’agenda.')
            except Exception as exc:
                logger.warning('workiq_availability_failed: %s: %s', type(exc).__name__, str(exc)[:200])
                note = 'Lecture d’agenda impossible : créneaux calculés sur les heures ouvrées seulement.'
        else:
            note = 'Work IQ n’est pas configuré dans cet environnement : créneaux sur les heures ouvrées seulement.'
        common = spread(found.suggested, not_before=now) if found and found.suggested else []
        slots = common or find_slots(days, found.busy if found else [], not_before=now)
        if not slots:
            return await self._dashboard(http, 'Aucun créneau libre trouvé sur les trois prochains jours ouvrés.')
        token = secrets.token_hex(16)
        await self.cards.set(self._card_key('plan'), {
            'token': token, 'expires': time.time() + PLAN_TTL, 'guest': list(guest),
            'organizer': found.me_name if found else '', 'workiq': found is not None,
            'endpoint': found.endpoint if found else '',
            'slots': [[s.isoformat(), e.isoformat()] for s, e in slots]})
        text = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
        ticket = detail['ticket']
        body = [text(self.PLAN_TITLE, weight='Bolder', size='Medium'),
                text(f"Camille · {REFERENCE} · {ticket['done']}/{ticket['total']} étapes · arrivée le "
                     f"{self._slot_label(*(datetime.combine(arrival, datetime.min.time(), PARIS),) * 2).split(' · ')[0]}",
                     isSubtle=True, spacing='None')]
        if found:
            busy = len(found.busy)
            body.append(text(f"🔎 Disponibilités lues via **Work IQ** dans {', '.join(found.sources)} "
                             f"({busy} occupation(s) écartée(s)), avec vos droits Microsoft 365.", color='Good'))
            if common:
                body.append(text('🤝 Créneaux communs : Outlook (FindMeetingTimes) confirme que vous et Camille êtes '
                                 'libres.', color='Good', spacing='None'))
            if not found.guest_calendar_read:
                body.append(text('L’agenda de Camille n’est pas partagé avec vous : elle confirmera en répondant '
                                 'à l’invitation.', isSubtle=True, size='Small'))
        if note:
            body.append(text(note, color='Warning'))
        body.append(text('Créneaux libres proposés (30 min, heures ouvrées, pause déjeuner exclue) :',
                         weight='Bolder', separator=True))
        actions = [{'type': 'Action.Submit', 'title': self._slot_label(s, e),
                    'data': {'action': self.PLAN_PICK, 'token': token, 'slot': i}} for i, (s, e) in enumerate(slots)]
        actions.append({'type': 'Action.Submit', 'title': 'Accueil', 'data': {'action': self.HOME}})
        lead = (f"{len(slots)} créneau(x) libre(s) pour {self.PLAN_WHAT} de Camille"
                + (' (agenda lu via Work IQ).' if found else '.'))
        return Reply(lead, [{'type': 'AdaptiveCard', 'version': '1.4', 'body': body, 'actions': actions}])

    async def _plan_record(self, token, index) -> dict[str, Any] | None:
        record = await self.cards.get(self._card_key('plan')) or {}
        if (not isinstance(token, str) or not re.fullmatch('[0-9a-f]{32}', token) or not isinstance(index, int)
                or not secrets.compare_digest(record.get('token', ''), token) or record.get('expires', 0) <= time.time()
                or not 0 <= index < len(record.get('slots') or [])):
            return None
        return record

    async def _plan_pick(self, http: httpx.AsyncClient, token, index) -> Reply:
        record = await self._plan_record(token, index)
        if record is None:
            return Reply('Carte de planification expirée ou déjà utilisée. Relancez la planification.')
        detail = await self._detail(http)
        if detail is None:
            return Reply('Dossier introuvable. Rien n’a été envoyé.')
        start, end = (datetime.fromisoformat(v) for v in record['slots'][index])
        invite = self._invitation(detail, record.get('organizer', ''))
        guest_name, guest_mail = record.get('guest') or ('Camille', '')
        text = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
        bullets = lambda rows: '\n'.join(f'- {r}' for r in rows)
        body = [text('Aperçu de l’invitation', weight='Bolder', size='Medium'),
                {'type': 'FactSet', 'facts': [
                    {'title': 'Objet', 'value': invite['subject']},
                    {'title': 'Créneau', 'value': self._slot_label(start, end)},
                    {'title': 'Participants', 'value': f"Vous (organisateur) · {guest_name}"
                                                       + (f' <{guest_mail}>' if guest_mail else '')},
                    {'title': 'Lieu', 'value': self.LOCATION},
                    {'title': 'Ticket', 'value': f"{REFERENCE} · {detail['ticket']['done']}/"
                                                 f"{detail['ticket']['total']} étapes"}]},
                text('À préparer par Camille', weight='Bolder'), text(bullets(invite['prepare']), spacing='None'),
                text('Déroulé', weight='Bolder'), text(bullets(invite['steps']), spacing='None')]
        if invite['remaining']:
            body.append(text('Étapes encore ouvertes : ' + ', '.join(invite['remaining']) + '.', color='Warning'))
        body.append(text(self.PLAN_NOTE, isSubtle=True, size='Small'))
        return Reply(f"Aperçu de l’invitation « {invite['subject']} » pour le {self._slot_label(start, end)}.",
                     [{'type': 'AdaptiveCard', 'version': '1.4', 'body': body, 'actions': [
                         {'type': 'Action.Submit', 'title': 'Envoyer l’invitation',
                          'data': {'action': self.PLAN_SEND, 'token': token, 'slot': index}},
                         {'type': 'Action.Submit', 'title': 'Autres créneaux', 'data': {'action': self.PLAN}},
                         {'type': 'Action.Submit', 'title': 'Accueil', 'data': {'action': self.HOME}}]}])

    async def _record_slot(self, http: httpx.AsyncClient, me: dict[str, Any], detail, start: datetime,
                           end: datetime) -> None:
        """Trace le créneau dans le ticketing avant l'invitation (technicien : proposition de remise)."""
        http.headers['X-CSRF-TOKEN'] = me['csrfToken']
        (await http.post(f'{CASE_PATH}/handover', json={
            'expectedVersion': detail['onboarding']['version'],
            'startAt': start.astimezone(timezone.utc).isoformat(),
            'endAt': end.astimezone(timezone.utc).isoformat()})).raise_for_status()
        self._changed = True
        self._events.append({'kind': 'handover', 'ticket': TICKET_ID, 'label': self._slot_label(start, end)})

    async def _plan_send(self, http: httpx.AsyncClient, me: dict[str, Any], identity: UserIdentity, token,
                         index) -> Reply:
        record = await self._plan_record(token, index)
        if record is None:
            return Reply('Carte de planification expirée ou déjà utilisée. Rien n’a été envoyé.')
        # Usage unique : un double clic ne crée pas deux invitations.
        await self.cards.delete(self._card_key('plan'))
        detail = await self._detail(http)
        if detail is None or not isinstance(detail.get('onboarding'), dict):
            return Reply('Dossier introuvable. Rien n’a été envoyé.')
        start, end = (datetime.fromisoformat(v) for v in record['slots'][index])
        await self._record_slot(http, me, detail, start, end)
        invite = self._invitation(detail, record.get('organizer', ''))
        guest_name, guest_mail = record.get('guest') or ('Camille', '')
        label = self._slot_label(start, end)
        text = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
        compose = outlook_compose_link(subject=invite['subject'], body=invite['plain'], start=start, end=end,
                                       attendees=[guest_mail] if guest_mail else [], location=self.LOCATION)
        manual = lambda reason: Reply(
            f'Créneau du {label} tracé dans {REFERENCE}. {reason} Ouvrez l’invitation pré-remplie dans Outlook.',
            [{'type': 'AdaptiveCard', 'version': '1.4', 'body': [
                text('Créneau tracé dans le dossier ✅', weight='Bolder', size='Medium'),
                text(f'{label} · {self.RECORDED}'),
                text(reason, color='Warning'),
                text('L’invitation Outlook est pré-remplie (objet, participants, préparation). Rien n’est envoyé tant '
                     'que vous ne cliquez pas « Envoyer » dans Outlook.', isSubtle=True, size='Small')], 'actions': [
                {'type': 'Action.OpenUrl', 'title': 'Ouvrir l’invitation dans Outlook', 'url': compose},
                {'type': 'Action.Submit', 'title': 'Accueil', 'data': {'action': self.HOME}}]}])
        if self.scheduler is None or not record.get('workiq') or not guest_mail:
            return manual('Envoi direct indisponible : Work IQ non configuré ou adresse de Camille non résolue.')
        transaction = str(uuid.uuid5(uuid.NAMESPACE_URL, f'{self.PLAN_KEY}:{identity.tenant_id}:{TICKET_ID}:{start.isoformat()}'))
        try:
            event = await self.scheduler.invite(subject=invite['subject'], html=invite['html'], start=start, end=end,
                                                attendee=(guest_name, guest_mail), location=self.LOCATION,
                                                transaction_id=transaction, endpoint=record.get('endpoint', ''))
        except WorkIQPolicyDenied:
            return manual('La politique Work IQ du tenant n’autorise pas encore la création d’événements '
                          '(lecture seule par défaut) : envoi direct refusé, rien n’a été créé.')
        except WorkIQUncertain:
            return Reply(f'Créneau du {label} tracé dans {REFERENCE}. Résultat de l’envoi de l’invitation non '
                         'vérifié : contrôlez votre agenda Outlook avant toute nouvelle tentative.')
        except Exception as exc:
            logger.warning('workiq_invite_unavailable: %s: %s', type(exc).__name__, str(exc)[:200])
            return manual('Work IQ n’a pas pu créer l’événement ; rien n’a été créé.')
        actions = [{'type': 'Action.Submit', 'title': 'Accueil', 'data': {'action': self.HOME}}]
        if isinstance(event.get('webLink'), str) and event['webLink'].startswith('https://'):
            actions.insert(0, {'type': 'Action.OpenUrl', 'title': 'Ouvrir dans Outlook', 'url': event['webLink']})
        return Reply(f'Invitation envoyée à {guest_name} pour le {label} ({REFERENCE}).', [{
            'type': 'AdaptiveCard', 'version': '1.4', 'body': [
                text('✅ Invitation envoyée', weight='Bolder', size='Medium', color='Good'),
                {'type': 'FactSet', 'facts': [
                    {'title': 'Créneau', 'value': label}, {'title': 'Participants', 'value': f'Vous · {guest_name}'},
                    {'title': 'Ticket', 'value': REFERENCE}, {'title': 'Lieu', 'value': self.LOCATION}]},
                text('Événement créé dans votre agenda par le serveur Agenda Work IQ (au nom de votre compte), '
                     'invitation envoyée par '
                     'Outlook. ' + self.RECORDED,
                     isSubtle=True, size='Small')], 'actions': actions}])

    @staticmethod
    async def _ticket(http: httpx.AsyncClient, ticket_id: str) -> Reply:
        # Vue support : le technicien voit aussi les notes internes, jamais exposées au collaborateur.
        detail = (await http.get(f'/api/tickets/{ticket_id}', params={'support': 'true'})).raise_for_status().json()
        ticket = detail['ticket']
        text = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
        body = [text(f"{ticket['reference']} · {ticket['title']}", weight='Bolder', size='Medium'),
                {'type': 'FactSet', 'facts': [
                    {'title': 'Demandeur', 'value': ticket.get('requester') or '—'},
                    {'title': 'Catégorie', 'value': ticket.get('category') or '—'},
                    {'title': 'Statut', 'value': ticket_status_label(ticket.get('status'))},
                    {'title': 'Créée le', 'value': datetime_label(ticket.get('createdAt'), 'Europe/Paris') or '—'}]},
                text('Description', weight='Bolder'), text(detail.get('description') or '—')]
        comments = detail.get('comments') or []
        if comments:
            body.append(text('Échanges', weight='Bolder'))
            body += [text(f"{'🔒 Note interne' if c.get('visibility') == 'internal' else '💬 Public'} · "
                          f"{c.get('author', '')} : {c.get('body', '')}", size='Small') for c in comments[-5:]]
        body.append(text('Lecture seule dans l’assistant : le traitement se fait dans l’outil de ticketing.',
                         isSubtle=True, size='Small'))
        return Reply(f"Demande {ticket['reference']} — {ticket['title']} ({ticket_status_label(ticket.get('status'))}).",
                     [{'type': 'AdaptiveCard', 'version': '1.4', 'body': body, 'actions': [
                         {'type': 'Action.Submit', 'title': 'Retour à la file', 'data': {'action': QUEUE}},
                         {'type': 'Action.Submit', 'title': 'Accueil', 'data': {'action': HOME}}]}])

    def _parse(self, data) -> tuple[str, dict[str, str], bool] | None:
        if (not isinstance(data, dict) or data.get('action') != self.ACTION or not isinstance(data.get('handle'), str)
                or not re.fullmatch('[0-3][0-9a-f]{40}', data['handle']) or data.get('simulate', SIMULATE) != SIMULATE):
            return None
        # Saisies libres des cartes de retard et de relance : bornées, jamais interprétées comme une commande.
        checks = {k: v for k, v in data.items() if k not in ('action', 'handle', 'simulate', *FREE_INPUTS)}
        if any(not re.fullmatch('chk_[a-z_]+_[1-9]', k) or v not in ('true', 'false') for k, v in checks.items()):
            return None
        if any(not isinstance(data.get(k, ''), str) or len(data.get(k, '')) > 300 for k in FREE_INPUTS):
            return None
        return data['handle'], checks, 'simulate' in data

    async def turn(self, identity: UserIdentity, data=None, text: str | None = None) -> Reply:
        if (identity.tenant_id, identity.object_id) != (self.profiles.tenant, self.owner):
            return Reply('Accès refusé pour ce profil.')
        async with self._lock:
            self._changed, self._events = False, []
            reply = await self._turn(identity, data, text)
            changed, events = self._changed, self._events
        if (changed and self.on_change is not None) or (events and self.on_event is not None):
            task = asyncio.create_task(self._fire(changed, events))
            self._pending.add(task)
            task.add_done_callback(self._pending.discard)
        return reply

    async def _turn(self, identity: UserIdentity, data=None, text: str | None = None) -> Reply:
        try:
            async with httpx.AsyncClient(base_url=self.base_url, transport=self.transport, trust_env=False,
                                         headers={'X-User-Object-Id': identity.object_id}, timeout=8) as http:
                me = (await http.get('/api/me')).raise_for_status().json()
                if me['id'] != SUPPORT_ID or me.get('canSupport') is not True or me.get('canDeclareArrival') is not True:
                    return Reply('Compte ticketing technicien non autorisé.')
                if not (isinstance(data, dict) and data.get('action')):
                    data = None
                if data is None:
                    text = text or ''
                    if RESET_WORDS.search(text):
                        return await self._reset_offer()
                    if ARRIVAL_INTENT.search(text) and not re.search('camille', text, re.I):
                        return await self._arrival_offer(http, text)
                    if is_search(text) or (is_question(text) and not (
                            PLAN_WORDS.search(text) or DOSSIER_WORDS.search(text) or QUEUE_WORDS.search(text))):
                        return await self._search(text)
                    if PLAN_WORDS.search(text):
                        return await self._plan(http, identity)
                    if DOSSIER_WORDS.search(text):
                        named = TICKET_ID if re.search('camille', text, re.I) else None
                        return await self._open(http, named or (await self._active()).get('ticketId'))
                    if QUEUE_WORDS.search(text):
                        return await self._queue(http)
                    return await self._dashboard(http)
                action = data.get('action')
                if action == HOME:
                    return await self._dashboard(http)
                if action == RESET:
                    return await self._reset_offer()
                if action == RESET_CONFIRM:
                    return await self._reset(http, data.get('token'))
                if action == PLAN:
                    return await self._plan(http, identity)
                if action == PLAN_PICK:
                    return await self._plan_pick(http, data.get('token'), data.get('slot'))
                if action == PLAN_SEND:
                    return await self._plan_send(http, me, identity, data.get('token'), data.get('slot'))
                if action == QUEUE:
                    return await self._queue(http)
                if action == self.SEARCH and isinstance(data.get('q'), str) and data['q'].strip():
                    return await self._search(data['q'][:300])
                if action == self.EVENT_SEND:
                    return await self._event_send(data.get('token'))
                if action == DELAY and isinstance(data.get('ticketId'), str) and re.fullmatch(
                        '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', data['ticketId']):
                    return await self._delay_offer(http, data['ticketId'])
                if action == DOSSIER:
                    chosen = data.get('ticketId')
                    return await self._open(http, chosen if isinstance(chosen, str) else
                                            (await self._active()).get('ticketId'))
                if (isinstance(data, dict) and data.get('action') == OPEN
                        and isinstance(data.get('ticketId'), str)
                        and re.fullmatch('[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', data['ticketId'])):
                    return await self._ticket(http, data['ticketId'])
                parsed = self._parse(data)
                if parsed is None:
                    return Reply('Action non reconnue. Écrivez « dossier » pour rouvrir l’espace technicien.')
                handle, checks, simulate = parsed
                record = await self.cards.get(self._card_key(handle[0])) or {}
                if record.get('handle') != handle or record.get('expires', 0) <= time.time():
                    return Reply('Carte remplacée, expirée ou invalide. Rouvrez le dossier.')
                card = record['command']
                if card.get('op') == 'complete' and card.get('key') not in PROCEDURES:
                    return Reply('Carte remplacée, expirée ou invalide. Rouvrez le dossier.')
                expected = PROCEDURES[card['key']].check_ids() if card.get('op') == 'complete' else []
                if not set(checks) <= set(expected):
                    return Reply('Action non reconnue. Rouvrez le dossier.')
                case_id = card.get('ticket', TICKET_ID)
                if not re.fullmatch('[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', case_id):
                    return Reply('Carte remplacée, expirée ou invalide. Rouvrez le dossier.')
                if simulate:
                    if card.get('key') != 'software':
                        return Reply('Action non reconnue. Rouvrez le dossier.')
                    # Lecture seule : le journal est simulé, la validation exige toujours les contrôles.
                    screen = await self._screen(await self._detail(http, case_id))
                    return Reply('Installation simulée terminée (code retour 0). ' + screen.text,
                                 [install_card(install_log()), *screen.cards])
                missing = [c for c in expected if checks.get(c) != 'true']
                if missing:
                    # Aucune écriture : la même carte revient avec les contrôles encore à attester.
                    return await self._screen(await self._detail(http, case_id), missing)
                http.headers['X-CSRF-TOKEN'] = me['csrfToken']
                if card.get('op') == 'delay':
                    label = LABELS.get(card.get('key'), '')
                    reason = dict(DELAY_REASONS).get(data.get('delay_reason'), dict(DELAY_REASONS)['other'])
                    note = ' '.join(str(data.get('note') or '').split())[:300]
                    body = f"{DELAY_MARK} · {label} : {reason}" + (f' ({note})' if note else '')
                    # Usage unique : la carte est consommée avant l'écriture.
                    await self.cards.delete(self._card_key(handle[0]))
                    (await http.post(f'/api/tickets/{case_id}/comments', params={'support': 'true'},
                                     json={'body': body, 'internal': False})).raise_for_status()
                    self._events.append({'kind': 'delay', 'ticket': case_id, 'label': label,
                                         'reason': reason + (f' ({note})' if note else '')})
                    reply = await self._screen(await self._detail(http, case_id))
                    reply.text = f'Retard signalé aux RH sur « {label} ». {reply.text}'
                    return reply
                if card.get('op') == 'arrival':
                    # Clé stable par carte : un double clic ou une reprise renvoie la même référence.
                    key = str(uuid.uuid5(uuid.NAMESPACE_URL, f'onboarding:{identity.tenant_id}:{handle}'))
                    created = (await http.post('/api/onboarding', json=card['payload'],
                                               headers={'Idempotency-Key': key})).raise_for_status().json()
                    detail = await self._detail(http, created['id'])
                    if detail is None:
                        raise ValueError('Dossier introuvable après création.')
                    await self.cards.set(self._card_key('active'), {'ticketId': created['id'],
                                                                    'reference': created['reference']})
                    if not created.get('replayed'):
                        self._events.append({'kind': 'arrival', 'ticket': created['id'], 'by': 'support',
                                             'reference': created['reference'], 'name': card['payload']['name'],
                                             'date': long_date(card['payload']['arrivalDate'])})
                    return await self._created(detail, created)
                if card.get('op') == 'declare':
                    key = str(uuid.uuid5(uuid.NAMESPACE_URL, f'onboarding:{identity.tenant_id}:{TICKET_ID}'))
                    declared = (await http.post('/api/onboarding', json=ARRIVAL,
                                                headers={'Idempotency-Key': key})).raise_for_status().json()
                    if not declared.get('replayed'):
                        self._events.append({'kind': 'arrival', 'ticket': TICKET_ID, 'by': 'support'})
                elif card.get('op') == 'complete':
                    (await http.patch(f"/api/tickets/{case_id}/tasks/{card['task']}",
                                      json={'expectedVersion': card['version'], 'done': True})).raise_for_status()
                else:
                    return Reply('Action non reconnue. Rouvrez le dossier.')
                detail = await self._detail(http, case_id)
                if detail is None:
                    raise ValueError('Dossier introuvable après écriture.')
                if card['op'] == 'complete':
                    task = next(t for t in detail['tasks'] if t['id'] == card['task'])
                    if task['status'] != 'done' or task['version'] <= card['version']:
                        raise ValueError('Validation non vérifiable.')
                    self._changed = True
                    self._events.append({'kind': 'step', 'ticket': case_id, 'label': LABELS[task['key']]})
                    reply = await self._screen(detail)
                    reply.text = f"Étape « {LABELS[task['key']]} » validée. {reply.text}"
                    return reply
                self._changed = True
                await self.cards.set(self._card_key('active'), {'ticketId': TICKET_ID, 'reference': REFERENCE})
                return await self._screen(detail)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 409:
                return Reply('La version a changé. Rouvrez le dossier pour consulter son état avant de valider.')
            if exc.response.status_code == 404:
                return Reply('Ce dossier ou cette demande n’existe plus (la démo a peut-être été réinitialisée). '
                             'Écrivez « bonjour » pour revenir au tableau de bord.')
        except Exception as exc:
            logger.warning('technician_turn_unavailable: %s: %s', type(exc).__name__, str(exc)[:200])
        return Reply('Impossible de vérifier le dossier. Rouvrez-le avant de réessayer ; aucune confirmation disponible.')
