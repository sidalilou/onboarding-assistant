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
from .timeline import (ACCOUNT_DAYS, AUTOMATION_MARK, DELAY_MARK, DELAY_REASONS, WATCH_DAYS, handover, handover_note,
                       pc_ready, who)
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
# Réunion de remise du PC (pilotée par les RH ; ici seulement en repli sans profil RH) : créneaux, proposition au
# nouvel arrivant, puis invitation Outlook une fois le créneau accepté.
PLAN, PLAN_PICK, PLAN_SEND = 'pilot_technician_plan', 'pilot_technician_plan_pick', 'pilot_technician_plan_send'
INVITE = 'pilot_technician_invite'
PLAN_TTL = 900
INVITE_TTL = 30 * 86400
PLAN_WORDS = re.compile(r'planifi|cr[ée]neau|rendez|\brdv\b|invitation|disponibilit|agenda|remise', re.I)
PLAN_BUTTON = {'type': 'Action.Submit', 'title': '📅 Proposer la réunion de remise (Work IQ)', 'data': {'action': PLAN}}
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
CASE_PATH = '/api/tickets/' + TICKET_ID


def demo_arrival_date(today) -> Any:
    """Arrivée de démonstration dans deux semaines (jour ouvré) : aucune échéance n'est encore dépassée."""
    day = today + timedelta(days=WATCH_DAYS)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


def demo_arrival(today) -> dict[str, Any]:
    return {'name': 'Camille (pilote fictif)', 'arrivalDate': demo_arrival_date(today).isoformat(),
            'arrivingUserId': OTHER_COLLABORATOR_ID}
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
    ROLE = 'technician'
    STARTERS = (('📋 Ma file de préparation', 'Quelle est ma file de préparation ?'),
                ('🖥️ Préparer un poste', 'Que dois-je préparer pour la prochaine arrivée ?'),
                ('✅ Valider une étape', 'Je veux valider une étape.'),
                ('🎫 File support', 'Quelles demandes de support sont ouvertes ?'))
    ACTION, HOME, QUEUE, DOSSIER = ACTION, HOME, QUEUE, DOSSIER
    PLAN, PLAN_PICK, PLAN_SEND, INVITE = PLAN, PLAN_PICK, PLAN_SEND, INVITE
    PLAN_TITLE, PLAN_WHAT, PLAN_KEY = '📅 Proposer la réunion de remise du PC', 'la réunion de remise du PC', 'handover'
    LOCATION = HANDOVER_LOCATION
    PLAN_NOTE = ('L’envoi propose ce créneau à Camille dans sa conversation Teams (lisible sur mobile ou web : elle '
                 'n’a pas encore son poste). Rien n’est réservé : l’invitation Outlook n’est créée qu’après son accord.')
    SEARCH, SPACE = 'pilot_technician_search', 'Espace technicien'
    EVENT_SEND = 'pilot_technician_workiq_event'

    @property
    def owner(self) -> str:
        return self.profiles.technician

    @property
    def plans_handover(self) -> bool:
        """La réunion de remise est proposée par les RH ; le technicien ne la propose qu'en repli, sans profil RH."""
        return not self.profiles.hr

    def _client(self) -> httpx.AsyncClient:
        """Client du ticketing au nom du titulaire de l'espace (routines, notifications)."""
        return httpx.AsyncClient(base_url=self.base_url, transport=self.transport, trust_env=False,
                                 headers={'X-User-Object-Id': self.owner}, timeout=8)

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
        # Orchestration agentique (ORCHESTRATION_MODE=agentic) : agent Harness du profil ; None = parcours historique.
        self.agent = None
        self._approvals = None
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
        slot = {'declare': '0', 'confirm_for': '0', 'arrival': '2', 'delay': '3', 'follow': '3'}.get(command['op'], '1')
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
                *([text(f"Réunion de remise : {handover_note(detail)}.", color='Good')]
                  if task['key'] == 'pc_handover' else []),
                *([text('Signée par le nouvel arrivant pendant la remise, sur son poste : vous attestez la signature.')]
                  if task['key'] == 'charter' else []),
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
            arrival = long_date(demo_arrival_date(datetime.now(PARIS).date()).isoformat())
            if not self.plans_handover:
                return Reply(f'Espace technicien · L’arrivée de Camille n’est pas encore déclarée : les RH la déclarent '
                             'dans leur espace, et vous êtes prévenu dès que le ticket est créé dans l’ITSM.')
            return await self._offer(f'Espace technicien · Arrivée fictive de Camille le {arrival}. Aucun dossier '
                                     'déclaré (repli sans profil RH).', 'Déclarer cette arrivée', {'op': 'declare'})
        ticket = detail['ticket']
        name, reference, _ = self._who(detail)
        title = f"Espace technicien · {name} · {reference} : {ticket['done']}/{ticket['total']} étapes réalisées."
        task = next((t for t in sorted(detail['tasks'], key=lambda t: t.get('position') or 0)
                     if t['status'] == 'todo'), None)
        if task is None:
            return Reply(title + ' Dossier complet. Écrivez « accueil » pour le tableau de bord ou « tickets » '
                                 'pour la file support.')
        label = LABELS[task['key']]
        delay = {'type': 'Action.Submit', 'title': '⚠️ Signaler un retard',
                 'data': {'action': DELAY, 'ticketId': ticket['id']}}
        if task['key'] == 'account':
            # Compte créé par l'automatisation de l'annuaire à J-7 : rien à valider à la main.
            due = self._due(detail, ACCOUNT_DAYS)
            command = {'op': 'automate', 'ticket': ticket['id'], 'task': task['id'], 'key': 'account',
                       'version': task['version']}
            return await self._offer(
                title + f' « {label} » : automatisation de l’annuaire à J-{ACCOUNT_DAYS}'
                + (f' ({due})' if due else '') + ', rien à faire de votre côté.',
                f'🤖 Simuler l’automatisation J-{ACCOUNT_DAYS} (démo)', command,
                self._automation_body(detail, due), extra=[delay])
        slot = handover(detail)
        # Seul le dossier pilote a un nouvel arrivant avec Teams pour accepter le créneau ; les autres arrivées
        # se remettent comme avant, sur attestation du technicien.
        if task['key'] == 'pc_handover' and ticket['id'] == TICKET_ID and slot['status'] != 'accepted':
            # La réunion de remise est organisée par les RH et acceptée par le nouvel arrivant avant la remise.
            extra = [delay]
            if self.plans_handover and ticket['id'] == TICKET_ID:
                extra.insert(0, self.plan_button())
            return self._wait_screen(detail, task, title, extra)
        command = {'op': 'complete', 'ticket': ticket['id'], 'task': task['id'], 'key': task['key'],
                   'version': task['version']}
        invite = self.invite_button(detail) if self.plans_handover and task['key'] == 'pc_handover' else None
        return await self._offer(title + f' Validez « {label} » après la procédure et ses contrôles.',
                                 f'Valider : {label}', command, self._procedure_body(detail, task, missing or []),
                                 simulate=task['key'] == 'software', extra=[delay] + ([invite] if invite else []))

    @staticmethod
    def _due(detail, days: int) -> str:
        arrival = (detail.get('onboarding') or {}).get('arrivalDate') or detail['ticket'].get('arrivalDate')
        if not arrival:
            return ''
        day = datetime.fromisoformat(arrival[:10]).date() - timedelta(days=days)
        return f'{day:%d/%m}'

    def _automation_body(self, detail, due: str) -> list[dict[str, Any]]:
        name, reference, arrival = self._who(detail)
        ticket = detail['ticket']
        text = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
        return [text(f'Espace technicien · {name} · {reference}', weight='Bolder', size='Medium'),
                text(f"{ticket['done']}/{ticket['total']} étapes réalisées · arrivée prévue le {arrival}",
                     isSubtle=True, spacing='None'),
                text('Étape en cours : Création du compte', weight='Bolder', separator=True),
                text(f'Responsable : automatisation de l’annuaire, déclenchée à J-{ACCOUNT_DAYS}'
                     + (f' (le {due})' if due else '') + ' à partir de la date d’arrivée saisie par les RH.'),
                text('Rien à valider de votre côté : l’étape se coche toute seule et vous êtes prévenu. La '
                     'préparation du matériel commence ensuite.'),
                text('Démo : la routine simule l’automatisation quand J-7 est atteint ; le bouton ci-dessous la '
                     'déclenche sans attendre. Aucun compte réel n’est créé.', isSubtle=True, size='Small')]

    def _wait_screen(self, detail, task, title: str, extra: list[dict[str, Any]]) -> Reply:
        name, reference, arrival = self._who(detail)
        text = lambda value, **extra_: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra_}
        state = handover_note(detail)
        body = [text(f'Espace technicien · {name} · {reference}', weight='Bolder', size='Medium'),
                text(f"{detail['ticket']['done']}/{detail['ticket']['total']} étapes réalisées · arrivée prévue le "
                     f'{arrival}', isSubtle=True, spacing='None'),
                text(f"Étape en cours : {LABELS[task['key']]}", weight='Bolder', separator=True),
                text(f'Réunion de remise : {state}.'),
                text('Les RH proposent le créneau (vous êtes invité) et le nouvel arrivant l’accepte dans sa '
                     'conversation Teams. La validation de la remise s’ouvre ici une fois le rendez-vous confirmé.',
                     isSubtle=True, size='Small')]
        actions = extra + self._nav()
        return Reply(title + f' Remise du PC : {state}.', [{'type': 'AdaptiveCard', 'version': '1.4', 'body': body,
                                                           'actions': actions}])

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

    async def _run_automation(self, http: httpx.AsyncClient, case_id: str, task_id: str, version: int):
        """Automatisation de l'annuaire (simulée) : coche « Création du compte » et le trace dans le dossier."""
        (await http.patch(f'/api/tickets/{case_id}/tasks/{task_id}',
                          json={'expectedVersion': version, 'done': True})).raise_for_status()
        (await http.post(f'/api/tickets/{case_id}/comments', params={'support': 'true'}, json={
            'body': f'{AUTOMATION_MARK} (J-{ACCOUNT_DAYS}, simulation de démo : aucun compte réel).',
            'internal': False})).raise_for_status()
        if self.agent is not None:
            # Annuaire simulé : identifiant, groupes et licences du profil, tracés dans le dossier (jamais de secret).
            from .agentic.catalog import account_comment, account_from_comments, profile_for, upn_for
            from .agentic.portfolio import Portfolio, name_of

            current = await Portfolio(http, True).detail(case_id)
            taken = {a['upn'] for d in await Portfolio(http, True).details()
                     if (a := account_from_comments(d.get('comments') or []))}
            onboarding = current.get('onboarding') or {}
            upn = upn_for(name_of({**current['ticket'], 'onboarding': onboarding}), taken)
            (await http.post(f'/api/tickets/{case_id}/comments', params={'support': 'true'}, json={
                'body': account_comment(upn, profile_for(onboarding.get('department'))),
                'internal': False})).raise_for_status()
        detail = await self._detail(http, case_id)
        task = next((t for t in (detail or {}).get('tasks') or [] if t['id'] == task_id), None)
        if task is None or task['status'] != 'done':
            raise ValueError('Automatisation non vérifiable.')
        name, reference, _ = self._who(detail)
        if self.agent is not None:
            from .agentic.dayone import link_on_account

            # Premier compte créé : le compte Teams de test « arrivant » incarne cette arrivée le jour J.
            await link_on_account(self, detail)
        self._changed = True
        self._events.append({'kind': 'step', 'ticket': case_id, 'label': LABELS['account'], 'key': 'account',
                             'by': 'automation', 'reference': reference, 'name': name})
        return detail

    async def automation_sweep(self, send=None) -> dict[str, int]:
        """Routine : à J-7, l'automatisation de l'annuaire crée le compte (simulée sur le bouchon)."""
        stats = {'checked': 0, 'automated': 0}
        today = datetime.now(PARIS).date()
        alerts: list[dict[str, Any]] = []
        async with self._lock:
            self._changed, self._events = False, []
            try:
                await self._automate_due(today, stats, alerts)
            except Exception as exc:  # noqa: BLE001 — la routine continue (point au nouvel arrivant, alertes RH)
                stats['errors'] = 1
                logger.warning('account_automation_unavailable: %s: %s', type(exc).__name__, str(exc)[:200])
            changed, events = self._changed, self._events
        await self._fire(changed, events)
        for item in alerts if send is not None else []:
            try:
                await self.alert(item, send)
            except Exception as exc:  # noqa: BLE001 — une notification ratée ne bloque pas la routine
                logger.warning('automation_alert_failed: %s', type(exc).__name__)
        return stats

    async def _automate_due(self, today, stats: dict[str, int], alerts: list[dict[str, Any]]) -> None:
        async with self._client() as http:
            me = (await http.get('/api/me')).raise_for_status().json()
            http.headers['X-CSRF-TOKEN'] = me['csrfToken']
            rows = (await http.get('/api/tickets', params={'support': 'true'})).raise_for_status().json()
            for row in rows:
                if row.get('kind') != 'onboarding' or row.get('status') in ('resolved', 'closed'):
                    continue
                arrival = row.get('arrivalDate')
                if not arrival or today < datetime.fromisoformat(arrival[:10]).date() - timedelta(days=ACCOUNT_DAYS):
                    continue
                stats['checked'] += 1
                detail = await self._detail(http, row['id'])
                task = next((t for t in (detail or {}).get('tasks') or []
                             if t['key'] == 'account' and t['status'] != 'done'), None)
                if task is None:
                    continue
                try:
                    detail = await self._run_automation(http, row['id'], task['id'], task['version'])
                except httpx.HTTPStatusError as exc:
                    logger.warning('account_automation_failed_%s', exc.response.status_code)
                    continue
                stats['automated'] += 1
                name, reference, _ = self._who(detail)
                alerts.append({'kind': 'account', 'ticket': row['id'], 'reference': reference, 'name': name})

    async def alert(self, event: dict[str, Any], send) -> None:
        """Notification proactive au technicien : arrivée déclarée, relance ou réunion de remise (RH), compte créé
        par l'automatisation, réponse du nouvel arrivant au créneau, nouvelle demande."""
        kind, ticket_id = event.get('kind'), event.get('ticket')
        if kind not in ('arrival', 'follow', 'request', 'account', 'handover', 'handover_answer', 'risk') or \
                not isinstance(ticket_id, str):
            return
        if kind == 'handover' and event.get('by') != 'hr':
            return  # Proposition faite depuis cet espace (repli) : rien à se notifier.
        text = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
        reference, name = event.get('reference', ''), event.get('name') or 'le nouvel arrivant'
        if kind == 'request':
            lead = f"🆕 Nouvelle demande {reference} de {event.get('who') or 'un collaborateur'} : " \
                   f"{event.get('title', '')}"
            open_action = {'type': 'Action.Submit', 'title': 'Voir la demande',
                           'data': {'action': OPEN, 'ticketId': ticket_id}}
        else:
            lead = {
                'arrival': f"📥 Nouvelle arrivée déclarée par les RH : {event.get('name', '')}, le "
                           f"{event.get('date', '')} (ticket {reference} créé dans l’ITSM). Le compte sera créé par "
                           f"l’automatisation à J-{ACCOUNT_DAYS} ; le matériel et les logiciels vous attendent ensuite.",
                'follow': f"📣 Relance RH sur {reference} ({name}) : "
                          f"{event.get('note') or 'merci de faire le point sur les étapes en retard.'}",
                'account': f"🤖 Compte de {name} créé par l’automatisation de l’annuaire (J-{ACCOUNT_DAYS}, "
                           f"{reference}) : la préparation du matériel peut commencer.",
                'risk': f"⚠️ Risque détecté par l’assistant sur l’arrivée de {name} ({reference}, "
                        f"{event.get('when', '')}) : {' ; '.join(event.get('risks') or [])}. Les RH sont prévenues "
                        'et l’information du manager est prête de leur côté.',
                'handover': f"📅 Les RH proposent la réunion de remise du PC à {name} : {event.get('label', '')} "
                            f"({reference}). Vous y êtes invité ; en attente de la réponse de {name}.",
                'handover_answer': (
                    f"✅ Rendez-vous de remise confirmé : {event.get('label', '')} ({reference}, "
                    + ('accord transmis par les RH' if event.get('by') == 'hr' else f'accepté par {name}')
                    + '). Préparez le poste pour la remise.') if event.get('accepted') else (
                    f"🔁 {name} demande un autre créneau de remise ({reference})"
                    + (f" : {event['note']}" if event.get('note') else '') + '. Les RH en proposent un nouveau.'),
            }[kind]
            open_action = {'type': 'Action.Submit', 'title': 'Ouvrir le dossier',
                           'data': {'action': DOSSIER, 'ticketId': ticket_id}}
        if self._plain():
            await send(self.owner, Reply(lead))
            await self._note(lead)
            return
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
            body.append(text('Arrivée de Camille : pas encore déclarée par les RH.' if not self.plans_handover else
                             'Arrivée fictive de Camille : aucun dossier déclaré.', color='Attention'))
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
                   *([{'type': 'Action.Submit', 'title': 'Ouvrir le dossier de Camille', 'data': {'action': DOSSIER,
                                                                                                'ticketId': TICKET_ID}}]
                     if detail is not None else []),
                   {'type': 'Action.Submit', 'title': 'Réinitialiser la démo', 'data': {'action': RESET}}]
        summary = (f'Tableau de bord : {len(arrivals)} dossier(s) d’arrivée en cours, {len(requests)} demande(s) '
                   f'ouverte(s). Choisissez un dossier pour travailler dessus.')
        cards = [{'type': 'AdaptiveCard', 'version': '1.4', 'body': body, 'actions': actions}]
        if detail is None and self.plans_handover:
            # Repli sans profil RH : seule action possible sur l'arrivée de Camille tant qu'elle n'est pas déclarée.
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
        """Contenu de la réunion de remise : accueil RH, remise du PC par le technicien, charte signée sur place."""
        ticket = detail['ticket']
        pending = {t['key'] for t in detail['tasks'] if t['status'] != 'done'}
        prepare = ['Pièce d’identité (contrôle à la remise).',
                   'Smartphone pour l’enrôlement MFA, réalisé sur place avec le technicien.',
                   'Aucun mot de passe n’est envoyé par courriel ou par chat : les identifiants provisoires sont '
                   'remis en main propre.']
        steps = ['Accueil par les RH et présentation des premiers jours.',
                 'Remise du PC et du chargeur par le technicien, vérification d’identité.',
                 'Première connexion, changement du mot de passe provisoire et enrôlement MFA.',
                 'Signature de la charte informatique, sur le poste remis.',
                 'Vérification de Teams, Outlook et du portail d’assistance.']
        remaining = [LABELS[k] for k, _ in TASK_TEMPLATE if k in pending and k not in ('pc_handover', 'charter')]
        subject = f'Remise du PC et accueil · Camille · {REFERENCE}'
        items = lambda rows: ''.join(f'<li>{r}</li>' for r in rows)
        html = (f'<p>Bonjour Camille,</p><p>Vous avez accepté ce créneau dans l’assistant Teams. Ce rendez-vous de '
                f'30 minutes lance votre arrivée (dossier <b>{REFERENCE}</b>, {ticket["done"]}/{ticket["total"]} '
                f'étapes réalisées).</p><p><b>À apporter</b></p><ul>{items(prepare)}</ul><p><b>Déroulé</b></p>'
                f'<ul>{items(steps)}</ul>'
                + (f'<p><b>Étapes encore ouvertes côté support</b> : {", ".join(remaining)}.</p>' if remaining else '')
                + f'<p>Organisation : {organizer or "ressources humaines"} ; remise du PC par le support poste de '
                  'travail.</p><p><i>Invitation préparée par l’assistant Teams d’onboarding (POC, données '
                  'fictives).</i></p>')
        plain = (f'Dossier {REFERENCE} ({ticket["done"]}/{ticket["total"]} étapes). À apporter : '
                 + ' '.join(prepare) + ' Déroulé : ' + ' '.join(steps))
        return {'subject': subject, 'html': html, 'plain': plain, 'prepare': prepare, 'steps': steps,
                'remaining': remaining}

    def _plan_others(self) -> tuple[str, ...]:
        """Autres participants dont l'agenda est consulté (le technicien, quand les RH organisent)."""
        return ()

    async def _after_plan(self, http: httpx.AsyncClient, lead: str) -> Reply:
        return await self._dashboard(http, lead)

    def invite_button(self, detail) -> dict[str, Any] | None:
        """« Envoyer l'invitation Outlook » : seulement pour un créneau accepté par le nouvel arrivant."""
        slot = handover(detail)
        if slot['status'] != 'accepted' or detail['ticket']['id'] != TICKET_ID:
            return None
        return {'type': 'Action.Submit', 'title': '📨 Envoyer l’invitation Outlook (Work IQ)',
                'data': {'action': self.INVITE, 'start': slot['start'].isoformat()}}

    async def _plan(self, http: httpx.AsyncClient, identity: UserIdentity) -> Reply:
        detail = await self._detail(http)
        if detail is None:
            return await self._after_plan(http, f'Déclarez d’abord l’arrivée de Camille pour proposer {self.PLAN_WHAT}.')
        if not pc_ready(detail):
            return await self._after_plan(http, f'Le PC de Camille n’est pas encore prêt (matériel et logiciels, '
                                                f'préparés par le technicien) : {self.PLAN_WHAT} se propose ensuite.')
        if handover(detail)['status'] == 'accepted':
            return await self._after_plan(http, 'Le rendez-vous de remise est déjà confirmé par Camille.')
        arrival = datetime.fromisoformat((detail.get('onboarding') or {}).get('arrivalDate')
                                         or detail['ticket'].get('arrivalDate')).date()
        today = datetime.now(PARIS).date()
        first = max(arrival, today)
        days = [d for d in (first + timedelta(days=i) for i in range(7)) if d.weekday() < 5][:3]
        start = datetime.combine(days[0], datetime.min.time(), PARIS)
        end = datetime.combine(days[-1], datetime.max.time().replace(microsecond=0), PARIS)
        now = datetime.now(timezone.utc) + timedelta(hours=1)
        found, note, guest = None, '', ('Camille', '')
        others = self._plan_others()
        if self.scheduler is not None:
            try:
                found = await self.scheduler.availability(identity.object_id, self.profiles.newcomer, start, end,
                                                          **({'others': others} if others else {}))
                guest = (found.guest_name or 'Camille', found.guest_mail)
            except WorkIQConsentRequired as exc:
                text = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
                return Reply('Autorisez une fois l’accès Work IQ à votre agenda, puis relancez la proposition.', [{
                    'type': 'AdaptiveCard', 'version': '1.4', 'body': [
                        text('🔐 Autoriser Work IQ (une seule fois)', weight='Bolder', size='Medium'),
                        text('Pour lire les disponibilités et, après l’accord de Camille, envoyer l’invitation en votre '
                             'nom, connectez une fois Work IQ à votre compte (droits délégués, jamais applicatifs).'),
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
            return await self._after_plan(http, 'Aucun créneau libre trouvé sur les trois premiers jours ouvrés.')
        token = secrets.token_hex(16)
        await self.cards.set(self._card_key('plan'), {
            'token': token, 'expires': time.time() + PLAN_TTL, 'guest': list(guest),
            'others': [list(o) for o in (found.others if found else [])],
            'organizer': found.me_name if found else '', 'workiq': found is not None,
            'endpoint': found.endpoint if found else '',
            'slots': [[s.isoformat(), e.isoformat()] for s, e in slots]})
        text = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
        ticket = detail['ticket']
        body = [text(self.PLAN_TITLE, weight='Bolder', size='Medium'),
                text(f"Camille · {REFERENCE} · {ticket['done']}/{ticket['total']} étapes · PC prêt · arrivée le "
                     f"{self._slot_label(*(datetime.combine(arrival, datetime.min.time(), PARIS),) * 2).split(' · ')[0]}",
                     isSubtle=True, spacing='None')]
        if found:
            busy = len(found.busy)
            body.append(text(f"🔎 Disponibilités lues via **Work IQ** dans {', '.join(found.sources)} "
                             f"({busy} occupation(s) écartée(s)), avec vos droits Microsoft 365.", color='Good'))
            if common:
                body.append(text('🤝 Créneaux communs : Outlook (FindMeetingTimes) indique que tous les participants '
                                 'sont libres.', color='Good', spacing='None'))
            if not found.guest_calendar_read:
                body.append(text('L’agenda de Camille n’est pas partagé avec vous : elle répondra à la proposition '
                                 'dans sa conversation Teams.', isSubtle=True, size='Small'))
        if note:
            body.append(text(note, color='Warning'))
        body.append(text('Créneaux libres (30 min, heures ouvrées, pause déjeuner exclue), le jour de l’arrivée en '
                         'priorité :', weight='Bolder', separator=True))
        actions = [{'type': 'Action.Submit', 'title': self._slot_label(s, e),
                    'data': {'action': self.PLAN_PICK, 'token': token, 'slot': i}} for i, (s, e) in enumerate(slots)]
        actions.append({'type': 'Action.Submit', 'title': 'Accueil', 'data': {'action': self.HOME}})
        lead = (f"{len(slots)} créneau(x) libre(s) pour {self.PLAN_WHAT} de Camille"
                + (' (agendas lus via Work IQ).' if found else '.'))
        return Reply(lead, [{'type': 'AdaptiveCard', 'version': '1.4', 'body': body, 'actions': actions}])

    async def _plan_record(self, token, index) -> dict[str, Any] | None:
        record = await self.cards.get(self._card_key('plan')) or {}
        if (not isinstance(token, str) or not re.fullmatch('[0-9a-f]{32}', token) or not isinstance(index, int)
                or not secrets.compare_digest(record.get('token', ''), token) or record.get('expires', 0) <= time.time()
                or not 0 <= index < len(record.get('slots') or [])):
            return None
        return record

    @staticmethod
    def _participants(record: dict[str, Any]) -> str:
        guest_name, guest_mail = record.get('guest') or ('Camille', '')
        people = [f'{guest_name}' + (f' <{guest_mail}>' if guest_mail else '')]
        people += [f'{name or "technicien"} <{mail}>' for name, mail in record.get('others') or []]
        return 'Vous (organisateur) · ' + ' · '.join(people)

    async def _plan_pick(self, http: httpx.AsyncClient, token, index) -> Reply:
        record = await self._plan_record(token, index)
        if record is None:
            return Reply('Carte de proposition expirée ou déjà utilisée. Relancez la proposition.')
        detail = await self._detail(http)
        if detail is None:
            return Reply('Dossier introuvable. Rien n’a été envoyé.')
        start, end = (datetime.fromisoformat(v) for v in record['slots'][index])
        invite = self._invitation(detail, record.get('organizer', ''))
        text = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
        bullets = lambda rows: '\n'.join(f'- {r}' for r in rows)
        body = [text('Aperçu de la proposition à Camille', weight='Bolder', size='Medium'),
                {'type': 'FactSet', 'facts': [
                    {'title': 'Réunion', 'value': invite['subject']},
                    {'title': 'Créneau', 'value': self._slot_label(start, end)},
                    {'title': 'Participants', 'value': self._participants(record)
                     + ('' if record.get('others') else ' · technicien (prévenu dans Teams)')},
                    {'title': 'Lieu', 'value': self.LOCATION},
                    {'title': 'Ticket', 'value': f"{REFERENCE} · {detail['ticket']['done']}/"
                                                 f"{detail['ticket']['total']} étapes"}]},
                text('À apporter par Camille', weight='Bolder'), text(bullets(invite['prepare']), spacing='None'),
                text('Déroulé', weight='Bolder'), text(bullets(invite['steps']), spacing='None')]
        if invite['remaining']:
            body.append(text('Étapes encore ouvertes : ' + ', '.join(invite['remaining']) + '.', color='Warning'))
        body.append(text(self.PLAN_NOTE, isSubtle=True, size='Small'))
        return Reply(f"Aperçu de la proposition à Camille pour le {self._slot_label(start, end)}.",
                     [{'type': 'AdaptiveCard', 'version': '1.4', 'body': body, 'actions': [
                         {'type': 'Action.Submit', 'title': 'Envoyer la proposition à Camille',
                          'data': {'action': self.PLAN_SEND, 'token': token, 'slot': index}},
                         {'type': 'Action.Submit', 'title': 'Autres créneaux', 'data': {'action': self.PLAN}},
                         {'type': 'Action.Submit', 'title': 'Accueil', 'data': {'action': self.HOME}}]}])

    async def _record_slot(self, http: httpx.AsyncClient, me: dict[str, Any], detail, start: datetime,
                           end: datetime) -> None:
        """Trace la proposition dans le ticketing : un créneau proposé, jamais une réservation."""
        http.headers['X-CSRF-TOKEN'] = me['csrfToken']
        params = {'support': 'true'} if me.get('canSupport') else None
        (await http.post(f'{CASE_PATH}/handover', params=params, json={
            'expectedVersion': detail['onboarding']['version'],
            'startAt': start.astimezone(timezone.utc).isoformat(),
            'endAt': end.astimezone(timezone.utc).isoformat()})).raise_for_status()
        self._changed = True
        self._events.append({'kind': 'handover', 'ticket': TICKET_ID, 'reference': REFERENCE, 'name': 'Camille',
                             'label': self._slot_label(start, end), 'by': 'support' if me.get('canSupport') else 'hr'})

    async def _plan_send(self, http: httpx.AsyncClient, me: dict[str, Any], identity: UserIdentity, token,
                         index) -> Reply:
        record = await self._plan_record(token, index)
        if record is None:
            return Reply('Carte de proposition expirée ou déjà utilisée. Rien n’a été envoyé.')
        # Usage unique : un double clic ne crée pas deux propositions.
        await self.cards.delete(self._card_key('plan'))
        detail = await self._detail(http)
        if detail is None or not isinstance(detail.get('onboarding'), dict):
            return Reply('Dossier introuvable. Rien n’a été envoyé.')
        if handover(detail)['status'] == 'accepted':
            return Reply('Le rendez-vous de remise est déjà confirmé par Camille : aucune nouvelle proposition.')
        start, end = (datetime.fromisoformat(v) for v in record['slots'][index])
        await self._record_slot(http, me, detail, start, end)
        # Conservé pour l'invitation Outlook, envoyée seulement après l'accord de Camille.
        await self.cards.set(self._card_key('invite'), {
            'guest': record.get('guest'), 'others': record.get('others') or [], 'organizer': record.get('organizer'),
            'workiq': record.get('workiq'), 'endpoint': record.get('endpoint'), 'start': start.isoformat(),
            'expires': time.time() + INVITE_TTL})
        return await self._after_plan(http, f'Proposition envoyée à Camille : {self._slot_label(start, end)}. Elle '
                                            'répond dans sa conversation Teams ; l’invitation Outlook sera créée après '
                                            'son accord.')

    async def _invite_send(self, http: httpx.AsyncClient, identity: UserIdentity, start_iso) -> Reply:
        """Invitation Outlook de la réunion de remise, seulement pour le créneau accepté par Camille."""
        detail = await self._detail(http)
        slot = handover(detail) if detail else {'status': 'none'}
        if slot['status'] != 'accepted' or not isinstance(start_iso, str) or slot['start'].isoformat() != start_iso:
            return Reply('Ce créneau n’est pas (ou plus) accepté par Camille : aucune invitation envoyée.')
        start, end = slot['start'], slot['end']
        label = self._slot_label(start, end)
        # Un envoi par créneau et par déclaration du dossier (une démo réinitialisée repart de zéro).
        marker = (f"handover-invited:{self.profiles.tenant}:{TICKET_ID}:{detail['ticket'].get('createdAt')}:"
                  f'{start.isoformat()}')
        if not await self.cards.set_if_absent(marker, {'at': time.time()}):
            return Reply(f'L’invitation pour le {label} a déjà été envoyée : vérifiez votre agenda Outlook.')
        record = await self.cards.get(self._card_key('invite')) or {}
        invite = self._invitation(detail, record.get('organizer') or '')
        guest_name, guest_mail = record.get('guest') or ('Camille', '')
        others = tuple(tuple(o) for o in record.get('others') or [])
        text = lambda value, **extra: {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}
        home = {'type': 'Action.Submit', 'title': 'Accueil', 'data': {'action': self.HOME}}
        compose = outlook_compose_link(subject=invite['subject'], body=invite['plain'], start=start, end=end,
                                       attendees=[m for m in (guest_mail, *(o[1] for o in others)) if m],
                                       location=self.LOCATION)

        async def manual(reason: str) -> Reply:
            await self.cards.delete(marker)
            return Reply(f'{reason} Ouvrez l’invitation pré-remplie dans Outlook.', [{
                'type': 'AdaptiveCard', 'version': '1.4', 'body': [
                    text('Invitation à envoyer depuis Outlook', weight='Bolder', size='Medium'),
                    text(f'{label} · rendez-vous accepté par Camille.'), text(reason, color='Warning'),
                    text('L’invitation Outlook est pré-remplie (objet, participants, déroulé). Rien n’est envoyé tant '
                         'que vous ne cliquez pas « Envoyer » dans Outlook.', isSubtle=True, size='Small')],
                'actions': [{'type': 'Action.OpenUrl', 'title': 'Ouvrir l’invitation dans Outlook', 'url': compose},
                            home]}])

        if self.scheduler is None or not record.get('workiq') or not guest_mail:
            return await manual('Envoi direct indisponible : Work IQ non configuré ou adresse de Camille non résolue.')
        transaction = str(uuid.uuid5(uuid.NAMESPACE_URL, f'{self.PLAN_KEY}:{identity.tenant_id}:{TICKET_ID}:'
                                                         f'{start.isoformat()}'))
        try:
            event = await self.scheduler.invite(subject=invite['subject'], html=invite['html'], start=start, end=end,
                                                attendee=(guest_name, guest_mail), location=self.LOCATION,
                                                transaction_id=transaction, endpoint=record.get('endpoint', ''),
                                                **({'others': others} if others else {}))
        except WorkIQPolicyDenied:
            return await manual('La politique Work IQ du tenant n’autorise pas encore la création d’événements '
                                '(lecture seule par défaut) : envoi direct refusé, rien n’a été créé.')
        except WorkIQUncertain:
            return Reply(f'Résultat de l’envoi de l’invitation pour le {label} non vérifié : contrôlez votre agenda '
                         'Outlook avant toute nouvelle tentative.')
        except Exception as exc:
            logger.warning('workiq_invite_unavailable: %s: %s', type(exc).__name__, str(exc)[:200])
            return await manual('Work IQ n’a pas pu créer l’événement ; rien n’a été créé.')
        actions = [home]
        if isinstance(event.get('webLink'), str) and event['webLink'].startswith('https://'):
            actions.insert(0, {'type': 'Action.OpenUrl', 'title': 'Ouvrir dans Outlook', 'url': event['webLink']})
        people = ' · '.join([guest_name, *(o[0] or 'technicien' for o in others)])
        return Reply(f'Invitation envoyée à {people} pour le {label} ({REFERENCE}).', [{
            'type': 'AdaptiveCard', 'version': '1.4', 'body': [
                text('✅ Invitation envoyée', weight='Bolder', size='Medium', color='Good'),
                {'type': 'FactSet', 'facts': [
                    {'title': 'Créneau', 'value': label}, {'title': 'Participants', 'value': f'Vous · {people}'},
                    {'title': 'Ticket', 'value': REFERENCE}, {'title': 'Lieu', 'value': self.LOCATION}]},
                text('Créneau accepté par Camille dans Teams ; événement créé dans votre agenda par le serveur Agenda '
                     'Work IQ (au nom de votre compte), invitation envoyée par Outlook.', isSubtle=True,
                     size='Small')], 'actions': actions}])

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

    # ------------------------------------------------------------ orchestration agentique
    def welcome(self, identity: UserIdentity, lead: str = '') -> Reply:
        """Démarrage : quelques prompts cliquables, ensuite tout se fait en langage naturel."""
        first = (identity.name or '').split(' ')[0]
        title = f'Bonjour {first} !' if first else 'Bonjour !'
        body = [{'type': 'TextBlock', 'text': title, 'weight': 'Bolder', 'size': 'Medium', 'wrap': True},
                {'type': 'TextBlock', 'wrap': True, 'text': lead or self.WELCOME},
                {'type': 'TextBlock', 'wrap': True, 'isSubtle': True, 'size': 'Small',
                 'text': 'Écrivez librement ; toute écriture vous est d’abord présentée sur une carte à confirmer.'}]
        actions = [{'type': 'Action.Submit', 'title': title_, 'data': {
            'action': 'agentic_prompt', 'prompt': prompt, 'msteams': {'type': 'imBack', 'value': prompt}}}
            for title_, prompt in self.STARTERS]
        # Texte vide : la carte porte déjà le message (sinon Copilot affiche deux bulles identiques).
        return Reply('', [{'type': 'AdaptiveCard', 'version': '1.5', 'body': body, 'actions': actions}])

    WELCOME = ('Je prépare avec vous les arrivées : file des préparations triée par échéance, poste selon le '
               'service et stock, procédures, validation des étapes, retards à signaler aux RH.')
    GREETINGS = re.compile(r'^\s*(bonjour|salut|hello|aide|help|menu|d[ée]marrer|start)\s*[.!?]*\s*$',
                           re.I)
    # « Réinitialiser… » : réinitialisation de démo (parcours historique) ; l'arrivant parle de son mot de passe.
    RESET_TO_LEGACY = True

    async def _agentic(self, http: httpx.AsyncClient, me: dict[str, Any], identity: UserIdentity, data,
                       text: str | None) -> Reply | None:
        """Tour agentique ; None = laisser la main au parcours historique (anciennes cartes, réinitialisation)."""
        from .agentic.approvals import CANCEL, CONFIRM, Approvals

        if self._approvals is None:
            self._approvals = Approvals(self, self.ROLE)
        if isinstance(data, dict):
            action = data.get('action')
            if action == CONFIRM:
                try:
                    return await self._approvals.execute(http, me, identity, data)
                except httpx.HTTPStatusError as exc:
                    logger.warning('agentic_write_http_%s', exc.response.status_code)
                    if exc.response.status_code == 409:
                        return Reply('Le dossier a changé entre-temps : rien n’a été modifié. Redemandez l’action '
                                     'pour obtenir une carte à jour.')
                    return Reply('Le ticketing a refusé l’écriture : rien n’a été modifié.')
            if action == CANCEL:
                return await self._approvals.cancel(data.get('token'))
            if action == 'agentic_prompt' and isinstance(data.get('prompt'), str):
                text = data['prompt'][:500]
            else:
                return None
        text = (text or '').strip()
        if self.RESET_TO_LEGACY and RESET_WORDS.search(text):
            return None
        if not text or self.GREETINGS.match(text):
            return self.welcome(identity)
        reply, _ = await self.agent.turn(self, self.ROLE, http, identity, text, typing=self.progress)
        return reply

    def _plain(self) -> bool:
        """Notifications en texte riche (mode agentique) plutôt qu'en cartes de navigation."""
        return self.agent is not None

    async def _note(self, text: str) -> None:
        """Notification ajoutée au fil de l'agent : « prépare son dossier » vise alors la dernière arrivée annoncée."""
        if self.agent is not None and self.owner:
            try:
                await self.agent.note(self.owner, text)
            except Exception:  # noqa: BLE001 — le contexte est facultatif
                logger.warning('agentic_note_failed')

    async def digest(self, send) -> bool:
        """Synthèse quotidienne proactive (une fois par jour, après 8 h) : arrivées, retards, actions à faire."""
        from .agentic.digest import build_digest

        now = datetime.now(PARIS)
        if not self.owner or now.hour < 8 or now.weekday() >= 5:
            return False
        if not await self.cards.set_if_absent(self._digest_key(now.date()), {'at': time.time()}):
            return False
        async with self._client() as http:
            text = await build_digest(http, self.ROLE, now.date())
        await send(self.owner, Reply(text))
        await self._note(text)
        return True

    def _digest_key(self, day) -> str:
        return f'digest:{self.profiles.tenant}:{self.owner}:{day}'

    async def forget_digest(self) -> None:
        await self.cards.delete(self._digest_key(datetime.now(PARIS).date()))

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
                if self.agent is not None:
                    reply = await self._agentic(http, me, identity, data, text)
                    if reply is not None:
                        return reply
                if data is None:
                    text = text or ''
                    if RESET_WORDS.search(text):
                        return await self._reset_offer()
                    if ARRIVAL_INTENT.search(text) and not re.search('camille', text, re.I):
                        if not self.plans_handover:
                            return await self._dashboard(http, 'Les arrivées sont déclarées par les RH dans leur '
                                                               'espace : vous êtes prévenu dès que le ticket est créé.')
                        return await self._arrival_offer(http, text)
                    if is_search(text) or (is_question(text) and not (
                            PLAN_WORDS.search(text) or DOSSIER_WORDS.search(text) or QUEUE_WORDS.search(text))):
                        return await self._search(text)
                    if PLAN_WORDS.search(text):
                        if not self.plans_handover:
                            return await self._open(http, TICKET_ID)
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
                if action in (PLAN, PLAN_PICK, PLAN_SEND, INVITE) and not self.plans_handover:
                    return await self._open(http, TICKET_ID)
                if action == PLAN:
                    return await self._plan(http, identity)
                if action == PLAN_PICK:
                    return await self._plan_pick(http, data.get('token'), data.get('slot'))
                if action == PLAN_SEND:
                    return await self._plan_send(http, me, identity, data.get('token'), data.get('slot'))
                if action == INVITE:
                    return await self._invite_send(http, identity, data.get('start'))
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
                if card.get('op') == 'automate' and card.get('key') == 'account':
                    detail = await self._run_automation(http, case_id, card['task'], card['version'])
                    reply = await self._screen(detail)
                    reply.text = (f'Compte créé par l’automatisation de l’annuaire (simulation J-{ACCOUNT_DAYS}). '
                                  + reply.text)
                    return reply
                if card.get('op') == 'declare':
                    if not self.plans_handover:
                        return Reply('Les arrivées sont déclarées par les RH. Rien n’a été créé.')
                    key = str(uuid.uuid5(uuid.NAMESPACE_URL, f'onboarding:{identity.tenant_id}:{TICKET_ID}'))
                    declared = (await http.post('/api/onboarding', json=demo_arrival(datetime.now(PARIS).date()),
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
                    name, reference, _ = self._who(detail)
                    self._events.append({'kind': 'step', 'ticket': case_id, 'label': LABELS[task['key']],
                                         'key': task['key'], 'by': 'support', 'reference': reference, 'name': name})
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
