"""Approbations : chaque écriture demandée par l'agent devient une carte de confirmation, exécutée par ce code.

Correspondance avec Microsoft Agent Framework : les outils d'écriture sont déclarés `approval_mode="always_require"`.
Le modèle ne peut donc qu'émettre une demande d'approbation (`function_approval_request`) ; l'hôte la transforme en
carte (aperçu vérifié, jeton à usage unique, expiration), et seul le clic « Confirmer » de la personne exécute
l'écriture, avec une clé d'idempotence dérivée du jeton. Le modèle n'exécute jamais l'écriture lui-même.

Garde-fous appliqués ici, pas par le modèle : rôle du titulaire de l'espace, revalidation du dossier au moment du
clic (version, état), aucun secret stocké : le TAP n'existe que dans l'e-mail envoyé et dans la réponse au clic, où
il est affiché une seule fois à la RH (comme dans Entra) ; le modèle ne le voit jamais.
"""
from __future__ import annotations

import html as html_lib
import logging
import re
import secrets
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, urlencode

import httpx

from ..arrival_parser import clean_arrival, long_date, match_person
from ..assistant import Reply
from ..technician_procedures import PROCEDURES
from ..timeline import DELAY_MARK, DELAY_REASONS, FOLLOW_UP_MARK, LABELS, handover, pc_ready
from ..workiq_scheduling import (PARIS, WorkIQConsentRequired, WorkIQPolicyDenied, WorkIQUncertain,
                                 WorkIQUnavailable, outlook_compose_link)
from .catalog import (CREDENTIALS_MARK, account_comment, account_from_comments, credentials_sent, fold, new_tap,
                      profile_for, tap_window, upn_for)
from .dayone import link_on_account, update_link
from .portfolio import Portfolio, name_of, today_paris

logger = logging.getLogger(__name__)
CONFIRM, CANCEL = 'agentic_confirm', 'agentic_cancel'
TTL = 900
MAX_BATCH = 10
UUID = re.compile('^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
EMAIL = re.compile(r'^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$')
# Opérations autorisées par rôle : contrôlées à la création de la carte ET au clic.
OPS = {
    'hr': {'arrivals', 'follow', 'handover', 'confirm_for', 'credentials', 'event', 'mail', 'account', 'risk_mail'},
    'technician': {'account', 'complete', 'delay', 'event'},
    'newcomer': {'request'},
}
FREE_INPUTS = ('note', 'delay_reason', 'to')
LOCATION = 'Accueil · salle de remise (site fictif)'
# Cartes envoyées par la routine (risque détecté) : la RH peut les traiter plus tard dans la journée.
PROACTIVE_TTL = 3 * 86400
# Temporary Access Pass affiché une seule fois à la RH : jamais rejoué (double clic) ni stocké.
SHOWN_ONCE = re.compile(r'`[A-Za-z0-9]{12}`')
REQUEST_CATEGORIES = {'WORKSTATION': 'Poste de travail', 'HARDWARE': 'Matériel', 'QUESTION': 'Question / information'}
SECRET_TEXT = re.compile(r'(?i)(mot de passe|password|passe|code|pin|tap)\s*[:=]\s*\S+')
STEP_REASON = {'account': 'account', 'hardware': 'stock', 'software': 'licence'}
REASON_WORDS = (('stock', re.compile(r'(?i)stock|rupture|livraison|mat[ée]riel|[ée]cran|pc\b|hardware')),
                ('licence', re.compile(r'(?i)licen[cs]e|logiciel|software')),
                ('account', re.compile(r'(?i)compte|annuaire|account')))


def delay_reason_for(step: str, reason: str, note: str = '') -> str:
    """Motif cohérent avec l'étape en retard : le modèle propose, l'étape et la précision tranchent."""
    reasons = dict(DELAY_REASONS)
    text = f'{reason} {note}'
    hinted = next((value for value, pattern in REASON_WORDS if pattern.search(text)), None)
    expected = STEP_REASON.get(step)
    if reason in reasons and reason != 'other' and (expected is None or reason == expected):
        return reason
    if hinted and (expected is None or hinted == expected):
        return hinted
    return expected or (reason if reason in reasons else 'other')


IMPACTS = {'account': 'pas de compte pour la première connexion',
           'hardware': 'poste ou équipement incomplet à la remise',
           'software': 'logiciels métier absents à la remise'}


def manager_key(tenant: str, ticket: str) -> str:
    return f'manager-mail:{tenant}:{ticket}'


class ApprovalError(ValueError):
    """Demande refusée avant toute carte (rôle, dossier, donnée invalide) : message lisible pour le modèle."""


def text_block(value: str, **extra: Any) -> dict[str, Any]:
    return {'type': 'TextBlock', 'text': value, 'wrap': True, **extra}


def slot_label(start: datetime, end: datetime) -> str:
    s, e = start.astimezone(PARIS), end.astimezone(PARIS)
    return f"{long_date(s.date())} · {s:%H:%M}–{e:%H:%M}"


class Approvals:
    """Cartes d'approbation d'un espace (RH ou technicien) : préparation, puis exécution au clic."""

    def __init__(self, desk: Any, role: str) -> None:
        self.desk, self.role = desk, role

    # ------------------------------------------------------------ stockage
    def _key(self, token: str) -> str:
        return f'agentic-approval:{self.desk.profiles.tenant}:{self.desk.owner}:{token}'

    async def _issue(self, op: str, args: dict[str, Any], title: str, facts: list[tuple[str, str]],
                     body: list[dict[str, Any]] | None = None, confirm: str = 'Confirmer', lead: str = '',
                     ttl: int = TTL) -> Reply:
        if op not in OPS[self.role]:
            raise ApprovalError('Action non autorisée pour ce profil.')
        token = secrets.token_hex(16)
        await self.desk.cards.set(self._key(token), {'op': op, 'args': args, 'expires': time.time() + ttl})
        validity = f'{ttl // 86400} jours' if ttl >= 86400 else f'{ttl // 60} minutes'
        card = {'type': 'AdaptiveCard', 'version': '1.5', 'body': [
            text_block(title, weight='Bolder', size='Medium'),
            *([{'type': 'FactSet', 'facts': [{'title': k, 'value': v} for k, v in facts]}] if facts else []),
            *(body or []),
            text_block('Rien n’est écrit tant que vous ne cliquez pas « ' + confirm + f' ». Carte valable {validity}, '
                       'à usage unique.', isSubtle=True, size='Small')],
            'actions': [{'type': 'Action.Submit', 'title': confirm, 'style': 'positive',
                         'data': {'action': CONFIRM, 'token': token}},
                        {'type': 'Action.Submit', 'title': 'Annuler', 'data': {'action': CANCEL, 'token': token}}]}
        return Reply(lead or f'{title} : vérifiez la carte puis confirmez.', [card])

    async def cancel(self, token: Any) -> Reply:
        if isinstance(token, str) and re.fullmatch('[0-9a-f]{32}', token):
            await self.desk.cards.delete(self._key(token))
        return Reply('Annulé : rien n’a été écrit.')

    async def execute(self, http: httpx.AsyncClient, me: dict[str, Any], identity: Any, data: dict[str, Any]) -> Reply:
        token = data.get('token')
        if not isinstance(token, str) or not re.fullmatch('[0-9a-f]{32}', token):
            return Reply('Carte invalide : rien n’a été écrit.')
        done = await self.desk.cards.get(self._key(token) + ':done')
        if done:
            return Reply(done.get('text') or 'Cette action a déjà été exécutée.')
        record = await self.desk.cards.get(self._key(token)) or {}
        if not record or record.get('expires', 0) <= time.time() or record.get('op') not in OPS[self.role]:
            return Reply('Carte expirée, déjà utilisée ou remplacée : rien n’a été écrit. Redemandez-le simplement.')
        # Usage unique : la carte est consommée avant l'écriture (un double clic n'écrit pas deux fois).
        await self.desk.cards.delete(self._key(token))
        inputs = {k: ' '.join(str(data.get(k) or '').split())[:300] for k in FREE_INPUTS if isinstance(data.get(k), str)}
        checks = {k: v for k, v in data.items() if re.fullmatch('chk_[a-z_]+_[1-9]', str(k))}
        http.headers['X-CSRF-TOKEN'] = me['csrfToken']
        op, args = record['op'], record['args']
        key = str(uuid.uuid5(uuid.NAMESPACE_URL, f'agentic:{self.desk.profiles.tenant}:{token}'))
        handler = getattr(self, f'_do_{op}')
        reply = await handler(http, me, identity, args, inputs=inputs, checks=checks, key=key)
        # Un double clic rejoue la réponse, jamais le code affiché une seule fois.
        replay = SHOWN_ONCE.sub('(code déjà affiché une seule fois, non conservé)', reply.text)
        await self.desk.cards.set(self._key(token) + ':done', {'text': replay, 'at': time.time()})
        return reply

    # ------------------------------------------------- arrivées (RH, lot)
    async def prepare_arrivals(self, http: httpx.AsyncClient, arrivals: list[dict[str, Any]]) -> Reply:
        if not isinstance(arrivals, list) or not arrivals:
            raise ApprovalError('Aucune arrivée à déclarer.')
        if len(arrivals) > MAX_BATCH:
            raise ApprovalError(f'{MAX_BATCH} arrivées au plus par lot.')
        today = today_paris()
        people = (await http.get('/api/people')).raise_for_status().json()
        payloads, facts, problems = [], [], []
        existing = {(name_of(r).casefold(), r.get('arrivalDate')) for r in await Portfolio(http, False).rows()}
        for item in arrivals:
            raw = {'name': item.get('nom'), 'arrivalDate': item.get('date_arrivee'),
                   'department': item.get('service'), 'location': item.get('site'), 'manager': item.get('manager')}
            fields, missing = clean_arrival(raw, today)
            if missing:
                problems.append(f"{item.get('nom') or 'arrivée sans nom'} : il manque {' et '.join(missing)}")
                continue
            if (fields['name'].casefold(), fields['arrivalDate']) in existing:
                problems.append(f"{fields['name']} le {fields['arrivalDate']} : déjà déclarée")
                continue
            manager = match_person(fields.get('manager'), people)
            payloads.append({'name': fields['name'], 'arrivalDate': fields['arrivalDate'],
                             'department': fields.get('department'), 'location': fields.get('location'),
                             'managerId': manager['id'] if manager else None})
            profile = profile_for(fields.get('department'))
            facts.append((fields['name'], f"{long_date(fields['arrivalDate'])} · {fields.get('department') or 'service ?'}"
                                          f" · {fields.get('location') or 'site ?'} · profil {profile.label}"))
        if not payloads:
            raise ApprovalError('Aucune arrivée valide : ' + ' ; '.join(problems))
        body = [text_block('Pour chaque arrivée : ticket créé dans l’ITSM avec ses étapes (compte J-7 par '
                           'l’automatisation, matériel J-5, logiciels J-3, remise et charte le jour J). Le technicien '
                           'est prévenu.', size='Small')]
        if problems:
            body.append(text_block('Écartées : ' + ' ; '.join(problems), color='Warning', size='Small'))
        plural = 's' if len(payloads) > 1 else ''
        return await self._issue('arrivals', {'payloads': payloads}, f'Déclarer {len(payloads)} arrivée{plural}',
                                 facts, body, confirm=f'Déclarer {len(payloads)} arrivée{plural}')

    async def _do_arrivals(self, http, me, identity, args, *, key, **_):
        created = []
        for index, payload in enumerate(args['payloads']):
            item_key = str(uuid.uuid5(uuid.UUID(key), str(index)))
            result = (await http.post('/api/onboarding', json=payload,
                                      headers={'Idempotency-Key': item_key})).raise_for_status().json()
            created.append((payload, result))
            if not result.get('replayed'):
                self.desk._events.append({'kind': 'arrival', 'ticket': result['id'], 'by': self.role,
                                          'reference': result['reference'], 'name': payload['name'],
                                          'date': long_date(payload['arrivalDate'])})
        lines = '\n'.join(f"- **{p['name']}** · {r['reference']} · arrivée le {long_date(p['arrivalDate'])}"
                          for p, r in created)
        return Reply(f'Arrivée(s) déclarée(s) dans l’ITSM :\n{lines}\n\nLe technicien est prévenu ; le compte sera '
                     'créé par l’automatisation à J-7.')

    # --------------------------------------------- compte simulé (Entra)
    async def prepare_account(self, http: httpx.AsyncClient, detail: dict[str, Any]) -> Reply:
        task = next((t for t in detail.get('tasks') or [] if t['key'] == 'account'), None)
        if task is None or task['status'] == 'done':
            account = account_from_comments(detail.get('comments') or [])
            raise ApprovalError('Le compte est déjà créé' + (f" ({account['upn']})." if account else '.'))
        onboarding = detail.get('onboarding') or {}
        name = name_of({**detail['ticket'], 'onboarding': onboarding})
        profile = profile_for(onboarding.get('department'))
        taken = await self._taken_upns()
        upn = upn_for(name, taken)
        facts = [('Dossier', f"{detail['ticket']['reference']} · {name}"), ('Identifiant (UPN)', upn),
                 ('Boîte aux lettres', upn), ('Groupes', ', '.join(profile.groups)),
                 ('Licences', ', '.join(profile.licences)), ('Profil', profile.label)]
        body = [text_block('Simulation de l’automatisation de l’annuaire (J-7) : aucun compte réel n’est créé. '
                           'L’étape « Création du compte » est cochée et tracée dans le dossier. Aucun mot de passe : '
                           'un Temporary Access Pass sera généré seulement à l’envoi des identifiants.', size='Small')]
        return await self._issue('account', {'ticket': detail['ticket']['id'], 'task': task['id'],
                                             'version': task['version'], 'upn': upn},
                                 'Créer le compte (simulation Entra)', facts, body, confirm='Créer le compte')

    async def _taken_upns(self) -> set[str]:
        async with self._automation() as auto:
            details = await Portfolio(auto, True).details()
        return {a['upn'] for d in details if (a := account_from_comments(d.get('comments') or []))}

    def _automation(self) -> httpx.AsyncClient:
        # L'automatisation de l'annuaire agit avec l'identité de service du support, jamais celle du modèle.
        return httpx.AsyncClient(base_url=self.desk.base_url, transport=self.desk.transport, trust_env=False,
                                 headers={'X-User-Object-Id': self.desk.profiles.technician}, timeout=20)

    async def _do_account(self, http, me, identity, args, **_):
        async with self._automation() as auto:
            session = (await auto.get('/api/me')).raise_for_status().json()
            auto.headers['X-CSRF-TOKEN'] = session['csrfToken']
            portfolio = Portfolio(auto, True)
            detail = await portfolio.detail(args['ticket'])
            task = next(t for t in detail['tasks'] if t['id'] == args['task'])
            if task['status'] == 'done':
                account = account_from_comments(detail.get('comments') or [])
                return Reply('Le compte était déjà créé' + (f" : **{account['upn']}**." if account else '.'))
            profile = profile_for((detail.get('onboarding') or {}).get('department'))
            upn = args['upn'] if args['upn'] not in await self._taken_upns() else upn_for(
                name_of({**detail['ticket'], 'onboarding': detail.get('onboarding') or {}}), await self._taken_upns())
            (await auto.patch(f"/api/tickets/{args['ticket']}/tasks/{task['id']}",
                              json={'expectedVersion': task['version'], 'done': True})).raise_for_status()
            (await auto.post(f"/api/tickets/{args['ticket']}/comments", params={'support': 'true'},
                             json={'body': account_comment(upn, profile), 'internal': False})).raise_for_status()
            detail = await portfolio.detail(args['ticket'])
        name = name_of({**detail['ticket'], 'onboarding': detail.get('onboarding') or {}})
        # Premier compte créé : le compte Teams de test « arrivant » incarne cette arrivée le jour J.
        await link_on_account(self.desk, detail)
        self.desk._changed = True
        self.desk._events.append({'kind': 'step', 'ticket': args['ticket'], 'label': LABELS['account'], 'key': 'account',
                                  'by': 'automation', 'reference': detail['ticket']['reference'], 'name': name})
        self.desk._events.append({'kind': 'account', 'ticket': args['ticket'], 'reference': detail['ticket']['reference'],
                                  'name': name})
        return Reply(f"Compte simulé créé pour **{name}** ({detail['ticket']['reference']}) :\n"
                     f"- Identifiant : **{upn}**\n- Groupes : {', '.join(profile.groups)}\n"
                     f"- Licences : {', '.join(profile.licences)}\n\nProchaine étape côté RH : transmettre le "
                     'Temporary Access Pass de première connexion au manager.')

    # ------------------------------------- identifiants (TAP, e-mail Work IQ)
    async def prepare_credentials(self, detail: dict[str, Any], recipient: str, recipient_kind: str) -> Reply:
        account = account_from_comments(detail.get('comments') or [])
        if not account:
            raise ApprovalError('Le compte n’est pas encore créé : simulez d’abord la création du compte.')
        if not EMAIL.fullmatch(str(recipient or '').strip()):
            raise ApprovalError('Adresse e-mail du destinataire invalide.')
        kind = recipient_kind if recipient_kind in ('manager', 'adresse personnelle') else 'manager'
        onboarding = detail.get('onboarding') or {}
        arrival = date.fromisoformat(str(onboarding.get('arrivalDate') or detail['ticket'].get('arrivalDate'))[:10])
        start, end = tap_window(arrival, today_paris())
        name = name_of({**detail['ticket'], 'onboarding': onboarding})
        facts = [('Dossier', f"{detail['ticket']['reference']} · {name}"), ('Identifiant', account['upn']),
                 ('Destinataire', f'{recipient.strip()} ({kind})'),
                 ('Temporary Access Pass', f"généré à l’envoi, usage unique, valable le {long_date(start.date())} "
                                           f"de {start:%H:%M} à {end:%H:%M}")]
        body = [text_block('Comme dans Entra, le code est généré au clic et vous est affiché une seule fois dans la '
                           'réponse ; il part dans l’e-mail envoyé depuis votre boîte Outlook (vos droits). Il n’est '
                           'conservé nulle part : ni historique, ni dossier, ni journal, ni carte. Si l’envoi est '
                           'refusé, un brouillon est déposé dans vos Brouillons Outlook.', size='Small'),
                text_block('Simulation : aucun compte ni code réel.', isSubtle=True, size='Small')]
        if credentials_sent(detail.get('comments') or []):
            body.insert(0, text_block('Des identifiants ont déjà été transmis : un nouvel envoi remplace l’ancien code.',
                                      color='Warning'))
        return await self._issue('credentials', {'ticket': detail['ticket']['id'], 'to': recipient.strip(),
                                                 'kind': kind, 'upn': account['upn'], 'name': name,
                                                 'arrival': arrival.isoformat()},
                                 'Envoyer les identifiants', facts, body, confirm='Envoyer l’e-mail')

    async def _do_credentials(self, http, me, identity, args, **_):
        scheduler = self.desk.scheduler
        start, end = tap_window(date.fromisoformat(args['arrival']), today_paris())
        validity = f"valable le {long_date(start.date())} de {start:%H:%M} à {end:%H:%M}"
        tap = new_tap()
        status, note = 'non envoyé par e-mail', ''
        if scheduler is None:
            note = ('L’envoi d’e-mail n’est pas configuré : aucun e-mail envoyé. Transmettez ce code au manager par un '
                    'canal sûr, ou il sera remis en présentiel le jour J.')
        else:
            mail = (f"<p>Bonjour,</p><p>Voici les informations de première connexion de "
                    f"<b>{html_lib.escape(args['name'])}</b> (simulation de démonstration, aucun compte réel).</p><ul>"
                    f"<li>Identifiant : <b>{html_lib.escape(args['upn'])}</b></li><li>Temporary Access Pass (usage "
                    f"unique) : <b>{tap}</b></li><li>{validity.capitalize()}</li></ul><p>Merci de le remettre en main "
                    'propre le jour de l’arrivée ; il permet d’enregistrer la méthode MFA. Ne le transférez pas.</p>'
                    '<p>Assistant d’accueil (POC)</p>')
            try:
                outcome = await scheduler.send_mail(to=[args['to']], subject=f"Première connexion · {args['name']}",
                                                    html=mail)
                status = f"envoyé au {args['kind']} par e-mail (depuis votre boîte Outlook)" if outcome == 'sent' else \
                    'déposé dans vos Brouillons Outlook (à envoyer vous-même)'
                note = f"E-mail de première connexion {status}."
            except WorkIQConsentRequired as exc:
                return Reply('Autorisez une fois l’envoi d’e-mails depuis votre compte, puis redemandez l’envoi. Rien '
                             f'n’a été envoyé et aucun code n’a été généré. [Se connecter]({exc.url})')
            except WorkIQPolicyDenied:
                note = ('Le serveur Mail de Microsoft 365 refuse l’envoi et le brouillon : aucun e-mail. Transmettez ce '
                        'code au manager par un canal sûr, ou il sera remis en présentiel le jour J.')
            except WorkIQUncertain:
                status = 'envoi par e-mail non vérifiable'
                note = ('Envoi non vérifiable : consultez vos Éléments envoyés et Brouillons Outlook avant de '
                        'redemander (un nouvel envoi remplace ce code).')
            except Exception as exc:  # noqa: BLE001
                logger.warning('credentials_mail_failed: %s', type(exc).__name__)
                note = ('L’e-mail n’a pas pu être envoyé. Transmettez ce code au manager par un canal sûr, ou il sera '
                        'remis en présentiel le jour J.')
            finally:
                mail = ''  # noqa: F841 — le code n'est conservé nulle part
        trace = (f"{CREDENTIALS_MARK} · Temporary Access Pass {status.split(' (')[0]} · affiché une seule fois aux RH"
                 f" · {validity} · code non conservé")
        (await http.post(f"/api/tickets/{args['ticket']}/comments",
                         json={'body': trace, 'internal': False})).raise_for_status()
        if args['kind'] == 'manager':
            await self.desk.cards.set(manager_key(self.desk.profiles.tenant, args['ticket']), {'to': args['to']})
        # Comme dans Entra : le code est montré une seule fois à la personne qui le crée, puis oublié.
        reply = Reply(f"Temporary Access Pass de **{args['name']}** (identifiant **{args['upn']}**), simulé, "
                      f"affiché une seule fois :\n\n`{tap}`\n\nUsage unique, {validity}. {note} Le code n’est conservé "
                      'nulle part (ni historique, ni dossier, ni journal) ; l’envoi est tracé dans le dossier, sans le '
                      'code.')
        tap = ''  # noqa: F841
        return reply
    # ---------------------------------------------------- réunion de remise
    async def prepare_handover(self, detail: dict[str, Any], start: datetime, end: datetime,
                               technician: tuple[str, str] | None, extra: list[str]) -> Reply:
        if not pc_ready(detail):
            raise ApprovalError('Le PC n’est pas encore prêt (matériel et logiciels) : la réunion de remise se '
                                'propose ensuite.')
        if handover(detail)['status'] == 'accepted':
            raise ApprovalError('Le rendez-vous de remise est déjà confirmé.')
        if start <= datetime.now(timezone.utc) or end <= start or end - start > timedelta(hours=4):
            raise ApprovalError('Créneau futur de 4 heures au plus attendu.')
        # Manager connu (identifiants ou risque déjà envoyés) : invité d'office, visible sur la carte avant le clic.
        manager = (await self.desk.cards.get(manager_key(self.desk.profiles.tenant, detail['ticket']['id'])) or {})
        emails = [e.strip() for e in dict.fromkeys([*extra, manager.get('to') or ''])
                  if EMAIL.fullmatch(e.strip()) and (not technician or e.strip().lower() != technician[1].lower())][:4]
        name = name_of({**detail['ticket'], 'onboarding': detail.get('onboarding') or {}})
        who = ['Vous (organisatrice)', f'technicien ({technician[1]})' if technician else 'technicien (prévenu dans Teams)']
        who += emails
        facts = [('Dossier', f"{detail['ticket']['reference']} · {name}"), ('Créneau', slot_label(start, end)),
                 ('Participants', ' · '.join(who)), ('Lieu', LOCATION)]
        body = [text_block('Le créneau est tracé dans le dossier comme « proposé » (jamais confirmé avant l’accord de '
                           'l’arrivant, que vous pourrez enregistrer ensuite). Au clic, un vrai événement est créé dans '
                           'votre agenda Outlook et les participants reçoivent l’invitation ; si l’agenda refuse, un '
                           'lien d’invitation pré-remplie vous est donné, à envoyer vous-même.', size='Small')]
        return await self._issue('handover', {
            'ticket': detail['ticket']['id'], 'version': (detail.get('onboarding') or {}).get('version'),
            'start': start.isoformat(), 'end': end.isoformat(), 'name': name,
            'reference': detail['ticket']['reference'],
            'attendees': [*([technician[1]] if technician else []), *emails]},
            'Proposer la réunion de remise du PC', facts, body, confirm='Proposer et inviter')

    async def _do_handover(self, http, me, identity, args, **_):
        start, end = datetime.fromisoformat(args['start']), datetime.fromisoformat(args['end'])
        (await http.post(f"/api/tickets/{args['ticket']}/handover", json={
            'expectedVersion': args['version'], 'startAt': start.astimezone(timezone.utc).isoformat(),
            'endAt': end.astimezone(timezone.utc).isoformat()})).raise_for_status()
        label = slot_label(start, end)
        self.desk._changed = True
        self.desk._events.append({'kind': 'handover', 'ticket': args['ticket'], 'reference': args['reference'],
                                  'name': args['name'], 'label': label, 'by': 'hr'})
        subject = f"Remise du PC et accueil · {args['name']} · {args['reference']}"
        description = ('Accueil RH, remise du PC par le technicien, première connexion avec le Temporary Access Pass, '
                       'enregistrement MFA, signature de la charte attestée par le technicien. Pièce d’identité.')
        sent = await self._send_event(subject, start, end, args['attendees'], description)
        return Reply(f"Réunion de remise proposée pour **{args['name']}** le {label} (tracée dans le dossier, en "
                     f"attente de l’accord de l’arrivant). {sent.text}", sent.cards)

    async def _send_event(self, subject: str, start: datetime, end: datetime, attendees: list[str],
                          description: str) -> Reply:
        compose = outlook_compose_link(subject=subject, body=description, start=start, end=end,
                                       attendees=attendees, location=LOCATION)
        # Repli explicite : rien n'est parti, la personne envoie elle-même l'invitation pré-remplie.
        manual = lambda reason: Reply(f'{reason} Aucune invitation n’est partie : [ouvrir l’invitation pré-remplie '  # noqa: E731
                                      f'dans Outlook]({compose}), puis cliquez « Envoyer ».')
        scheduler = self.desk.scheduler
        if scheduler is None or not attendees:
            return manual('Agenda Outlook non configuré ou aucun participant résolu.')
        try:
            event = await scheduler.create_event(subject=subject, start=start, end=end, attendees=attendees,
                                                 html=f'<p>{html_lib.escape(description)}</p>', location=LOCATION)
        except WorkIQConsentRequired as exc:
            return Reply(f'Autorisez une fois l’accès à votre agenda ([se connecter]({exc.url})) puis redemandez ; '
                         f'aucune invitation n’est partie. Ou [envoyez vous-même l’invitation pré-remplie]({compose}).')
        except WorkIQPolicyDenied:
            return manual('L’agenda Microsoft 365 refuse la création de l’événement.')
        except WorkIQUncertain:
            return Reply('Envoi de l’invitation non vérifiable : contrôlez votre agenda Outlook avant de réessayer.')
        except (WorkIQUnavailable, Exception) as exc:  # noqa: BLE001
            logger.warning('agentic_event_failed: %s', type(exc).__name__)
            return manual('L’agenda Outlook n’a pas pu créer l’événement.')
        if not str((event or {}).get('id') or '').strip():
            return Reply('Envoi de l’invitation non vérifiable : contrôlez votre agenda Outlook avant de réessayer.')
        return Reply('Invitation Outlook envoyée : l’événement est dans votre agenda (vous organisez) et '
                     f"{', '.join(attendees)} {'a' if len(attendees) == 1 else 'ont'} reçu l’invitation.")

    async def prepare_confirm_for(self, detail: dict[str, Any]) -> Reply:
        slot = handover(detail)
        if slot['status'] != 'proposed':
            raise ApprovalError('Aucun créneau en attente de réponse de l’arrivant.')
        name = name_of({**detail['ticket'], 'onboarding': detail.get('onboarding') or {}})
        return await self._issue('confirm_for', {'ticket': detail['ticket']['id'], 'version': slot['version'],
                                                 'start': slot['start'].isoformat(), 'name': name,
                                                 'reference': detail['ticket']['reference'],
                                                 'label': slot_label(slot['start'], slot['end'])},
                                 'Enregistrer l’accord de l’arrivant',
                                 [('Dossier', f"{detail['ticket']['reference']} · {name}"),
                                  ('Créneau', slot_label(slot['start'], slot['end']))],
                                 [text_block('À utiliser uniquement si l’arrivant a donné son accord (téléphone, '
                                             'e-mail personnel, manager). Tracé « accord obtenu par les RH ».')],
                                 confirm='Enregistrer l’accord')

    async def _do_confirm_for(self, http, me, identity, args, **_):
        detail = await Portfolio(http, False).detail(args['ticket'])
        slot = handover(detail)
        if slot['status'] != 'proposed' or slot['start'].isoformat() != args['start']:
            return Reply('Le créneau a changé ou a déjà reçu une réponse : rien n’a été modifié.')
        (await http.post(f"/api/tickets/{args['ticket']}/handover/response", json={
            'expectedVersion': slot['version'], 'accept': True, 'onBehalf': True,
            'note': 'accord obtenu par les RH'})).raise_for_status()
        self.desk._changed = True
        self.desk._events.append({'kind': 'handover_answer', 'ticket': args['ticket'], 'reference': args['reference'],
                                  'name': args['name'], 'accepted': True, 'label': args['label'], 'by': 'hr'})
        return Reply(f"Accord de **{args['name']}** enregistré pour le {args['label']} : rendez-vous de remise "
                     'confirmé, le technicien est prévenu.')

    # ------------------------------------------------------- relance (RH)
    async def prepare_follow(self, detail: dict[str, Any], message: str) -> Reply:
        open_steps = [LABELS[t['key']] for t in detail.get('tasks') or []
                      if t['status'] != 'done' and t['key'] in ('account', 'hardware', 'software')]
        if not open_steps:
            raise ApprovalError('Les étapes du support sont terminées : pas de relance nécessaire.')
        name = name_of({**detail['ticket'], 'onboarding': detail.get('onboarding') or {}})
        note = ' '.join(str(message or '').split())[:300] or f'Pouvez-vous faire le point sur « {open_steps[0]} » ?'
        body = [{'type': 'Input.Text', 'id': 'note', 'value': note, 'maxLength': 300, 'isMultiline': True,
                 'label': 'Message (modifiable)'},
                text_block('Tracée dans le dossier (commentaire public) ; le technicien est prévenu dans Teams.',
                           size='Small')]
        return await self._issue('follow', {'ticket': detail['ticket']['id'], 'note': note, 'name': name,
                                            'reference': detail['ticket']['reference']},
                                 'Relancer le support', [('Dossier', f"{detail['ticket']['reference']} · {name}"),
                                                         ('Étapes ouvertes', ', '.join(open_steps))], body,
                                 confirm='Envoyer la relance')

    async def _do_follow(self, http, me, identity, args, *, inputs, **_):
        note = inputs.get('note') or args['note']
        (await http.post(f"/api/tickets/{args['ticket']}/comments",
                         json={'body': f'{FOLLOW_UP_MARK} : {note}', 'internal': False})).raise_for_status()
        self.desk._events.append({'kind': 'follow', 'ticket': args['ticket'], 'reference': args['reference'],
                                  'name': args['name'], 'note': note})
        return Reply(f"Relance envoyée sur {args['reference']} ({args['name']}) : tracée dans le dossier, le "
                     'technicien est prévenu.')

    # ------------------------------------------- validation d'étape (tech)
    async def prepare_complete(self, detail: dict[str, Any], step: str | None) -> Reply:
        tasks = sorted(detail.get('tasks') or [], key=lambda t: t.get('position') or 0)
        open_tasks = [t for t in tasks if t['status'] != 'done']
        wanted = next((t for t in open_tasks if step and (t['key'] == step or LABELS[t['key']].casefold()
                                                          .startswith(step.casefold()[:8]))), None)
        task = wanted or (open_tasks[0] if open_tasks else None)
        if task is None:
            raise ApprovalError('Toutes les étapes sont déjà terminées.')
        if task['key'] == 'account':
            raise ApprovalError('Le compte est créé par l’automatisation : utilisez la simulation de création du compte.')
        if task['key'] in ('pc_handover', 'charter') and handover(detail)['status'] != 'accepted':
            raise ApprovalError('La remise se fait au rendez-vous confirmé : la réunion de remise n’est pas encore '
                                'acceptée.')
        procedure = PROCEDURES[task['key']]
        name = name_of({**detail['ticket'], 'onboarding': detail.get('onboarding') or {}})
        body = [text_block(f'Objectif : {procedure.objective}'),
                text_block('Contrôles à attester (tous requis)', weight='Bolder'),
                *({'type': 'Input.Toggle', 'id': cid, 'title': label, 'value': 'false', 'valueOn': 'true',
                   'valueOff': 'false', 'wrap': True} for cid, label in procedure.checks),
                text_block(f'Preuve attendue : {procedure.evidence}', size='Small'),
                text_block(procedure.caution, color='Warning', size='Small')]
        return await self._issue('complete', {'ticket': detail['ticket']['id'], 'task': task['id'],
                                              'version': task['version'], 'key': task['key'], 'name': name,
                                              'reference': detail['ticket']['reference']},
                                 f"Valider « {LABELS[task['key']]} »",
                                 [('Dossier', f"{detail['ticket']['reference']} · {name}")], body,
                                 confirm='Valider l’étape')

    async def _do_complete(self, http, me, identity, args, *, checks, **_):
        expected = PROCEDURES[args['key']].check_ids()
        missing = [PROCEDURES[args['key']].label(c) for c in expected if checks.get(c) != 'true']
        if missing:
            return Reply('Validation refusée, rien n’a été enregistré. Contrôles non attestés : ' + ' ; '.join(missing)
                         + '. Redemandez la validation pour obtenir une nouvelle carte.')
        (await http.patch(f"/api/tickets/{args['ticket']}/tasks/{args['task']}",
                          json={'expectedVersion': args['version'], 'done': True})).raise_for_status()
        self.desk._changed = True
        self.desk._events.append({'kind': 'step', 'ticket': args['ticket'], 'label': LABELS[args['key']],
                                  'key': args['key'], 'by': 'support', 'reference': args['reference'],
                                  'name': args['name']})
        return Reply(f"Étape « {LABELS[args['key']]} » validée pour **{args['name']}** ({args['reference']}). "
                     'Les RH sont prévenues.')

    # ------------------------------------------------- retard (technicien)
    async def prepare_delay(self, detail: dict[str, Any], reason: str, note: str) -> Reply:
        task = next((t for t in sorted(detail.get('tasks') or [], key=lambda t: t.get('position') or 0)
                     if t['status'] != 'done'), None)
        if task is None:
            raise ApprovalError('Aucune étape ouverte : rien à signaler.')
        name = name_of({**detail['ticket'], 'onboarding': detail.get('onboarding') or {}})
        chosen = delay_reason_for(task['key'], reason, note)
        body = [{'type': 'Input.ChoiceSet', 'id': 'delay_reason', 'value': chosen, 'style': 'expanded',
                 'choices': [{'title': label, 'value': value} for value, label in DELAY_REASONS]},
                {'type': 'Input.Text', 'id': 'note', 'value': ' '.join(str(note or '').split())[:300],
                 'maxLength': 300, 'isMultiline': True, 'label': 'Précision (modifiable)'},
                text_block('Tracé dans le dossier (commentaire visible des RH) ; les RH sont prévenues.', size='Small')]
        return await self._issue('delay', {'ticket': detail['ticket']['id'], 'key': task['key'], 'name': name,
                                           'reference': detail['ticket']['reference']},
                                 f"Signaler un retard sur « {LABELS[task['key']]} »",
                                 [('Dossier', f"{detail['ticket']['reference']} · {name}")], body,
                                 confirm='Prévenir les RH')

    async def _do_delay(self, http, me, identity, args, *, inputs, **_):
        label = LABELS[args['key']]
        reason = dict(DELAY_REASONS).get(inputs.get('delay_reason'), dict(DELAY_REASONS)['other'])
        note = inputs.get('note', '')
        body = f"{DELAY_MARK} · {label} : {reason}" + (f' ({note})' if note else '')
        (await http.post(f"/api/tickets/{args['ticket']}/comments", params={'support': 'true'},
                         json={'body': body, 'internal': False})).raise_for_status()
        self.desk._events.append({'kind': 'delay', 'ticket': args['ticket'], 'label': label,
                                  'reason': reason + (f' ({note})' if note else '')})
        return Reply(f"Retard signalé sur « {label} » pour {args['name']} ({args['reference']}) : les RH sont prévenues.")

    # ---------------------------------- invitation et e-mail (pack d'accueil)
    async def prepare_event(self, subject: str, start: datetime, end: datetime, attendees: list[str],
                            description: str) -> Reply:
        emails = [e.strip() for e in attendees if EMAIL.fullmatch(e.strip())][:6]
        if not emails:
            raise ApprovalError('Au moins une adresse e-mail valide de participant est requise.')
        if start <= datetime.now(timezone.utc) or end <= start or end - start > timedelta(hours=4):
            raise ApprovalError('Créneau futur de 4 heures au plus attendu.')
        subject = ' '.join(subject.split())[:200]
        return await self._issue('event', {'subject': subject, 'start': start.isoformat(), 'end': end.isoformat(),
                                           'attendees': emails, 'description': description[:2000]},
                                 'Envoyer une invitation', [('Objet', subject), ('Créneau', slot_label(start, end)),
                                                            ('Participants', ', '.join(emails))],
                                 [text_block(description[:600], size='Small')] if description else [],
                                 confirm='Envoyer l’invitation')

    async def _do_event(self, http, me, identity, args, **_):
        start, end = datetime.fromisoformat(args['start']), datetime.fromisoformat(args['end'])
        sent = await self._send_event(args['subject'], start, end, args['attendees'], args['description'])
        return Reply(f"« {args['subject']} » le {slot_label(start, end)} : {sent.text}", sent.cards)

    async def prepare_mail(self, to: list[str], subject: str, body: str) -> Reply:
        emails = [e.strip() for e in to if EMAIL.fullmatch(e.strip())][:5]
        if not emails or len(subject.strip()) < 3 or len(body.strip()) < 10:
            raise ApprovalError('Destinataire, objet et texte requis.')
        return await self._issue('mail', {'to': emails, 'subject': subject.strip()[:200], 'body': body.strip()[:3000]},
                                 'Envoyer un e-mail', [('À', ', '.join(emails)), ('Objet', subject.strip()[:200])],
                                 [text_block(body.strip()[:1500])], confirm='Envoyer l’e-mail')

    async def _do_mail(self, http, me, identity, args, **_):
        compose = 'https://outlook.office.com/mail/deeplink/compose?' + urlencode(
            {'to': ','.join(args['to']), 'subject': args['subject'], 'body': args['body']}, quote_via=quote)
        html = ''.join(f'<p>{html_lib.escape(line)}</p>' for line in args['body'].splitlines() if line.strip())
        scheduler = self.desk.scheduler
        if scheduler is None:
            return Reply(f'L’envoi d’e-mail n’est pas configuré, rien n’est parti : [ouvrir un brouillon Outlook]'
                         f'({compose}).')
        try:
            outcome = await scheduler.send_mail(to=args['to'], subject=args['subject'], html=html)
        except WorkIQConsentRequired as exc:
            return Reply(f'Autorisez une fois l’envoi d’e-mails ([se connecter]({exc.url})) puis redemandez l’envoi ; '
                         'rien n’est parti.')
        except WorkIQPolicyDenied:
            return Reply('Le serveur Mail de Microsoft 365 refuse l’envoi, rien n’est parti : [ouvrir un brouillon '
                         f'Outlook pré-rempli]({compose}).')
        except WorkIQUncertain:
            return Reply('Envoi non vérifiable : consultez vos Éléments envoyés Outlook avant de réessayer.')
        except Exception as exc:  # noqa: BLE001
            logger.warning('agentic_mail_failed: %s', type(exc).__name__)
            return Reply(f'L’e-mail n’a pas pu être envoyé, rien n’est parti : [ouvrir un brouillon Outlook]({compose}).')
        return Reply('E-mail ' + ('envoyé' if outcome == 'sent' else 'déposé dans vos Brouillons Outlook')
                     + f" : « {args['subject']} ».")

    # ------------------------------------------ risque détecté (routine → RH)
    async def prepare_risk_mail(self, detail: dict[str, Any], risks: list[str], impacts: list[str]) -> Reply:
        """E-mail d'information au manager, prêt en un clic : la routine n'a pas les droits délégués de la RH."""
        onboarding = detail.get('onboarding') or {}
        name = name_of({**detail['ticket'], 'onboarding': onboarding})
        arrival = long_date(str(onboarding.get('arrivalDate') or detail['ticket'].get('arrivalDate'))[:10])
        known = (await self.desk.cards.get(manager_key(self.desk.profiles.tenant, detail['ticket']['id'])) or {})
        subject = f'Arrivée de {name} le {arrival} : point d’attention'
        text = (f'Bonjour,\n\nL’assistant d’accueil a détecté un risque sur la préparation de l’arrivée de {name}, '
                f'prévue le {arrival} :\n' + '\n'.join(f'- {r}' for r in risks)
                + f"\n\nImpact possible le jour J : {', '.join(dict.fromkeys(impacts))}.\nLe support informatique "
                'est informé et traite le point ; nous vous tenons au courant.\n\nL’équipe RH')
        return await self._risk_card({'ticket': detail['ticket']['id'], 'reference': detail['ticket']['reference'],
                                      'name': name, 'to': known.get('to') or '', 'subject': subject, 'body': text})

    async def _risk_card(self, args: dict[str, Any], warning: str = '') -> Reply:
        body = [*([text_block(warning, color='Warning')] if warning else []),
                {'type': 'Input.Text', 'id': 'to', 'value': args['to'], 'maxLength': 254, 'style': 'Email',
                 'label': 'Manager (adresse e-mail)', 'placeholder': 'adresse du manager'},
                text_block(args['body'][:1500], size='Small'),
                text_block('Envoyé depuis votre boîte Outlook et tracé dans le dossier, sans autre modification.',
                           isSubtle=True, size='Small')]
        return await self._issue('risk_mail', args, 'Informer le manager', [
            ('Dossier', f"{args['reference']} · {args['name']}"), ('Objet', args['subject'])], body,
            confirm='Envoyer au manager', ttl=PROACTIVE_TTL)

    async def _do_risk_mail(self, http, me, identity, args, *, inputs, **_):
        to = (inputs.get('to') or args['to'] or '').strip()
        if not EMAIL.fullmatch(to):
            # Carte consommée : une nouvelle carte identique est proposée, rien n'a été envoyé.
            card = await self._risk_card({**args, 'to': to}, 'Adresse e-mail du manager invalide ou absente.')
            return Reply('Adresse du manager invalide : rien n’a été envoyé. Corrigez-la sur la nouvelle carte.',
                         card.cards)
        sent = await self._do_mail(http, me, identity, {'to': [to], 'subject': args['subject'], 'body': args['body']})
        if sent.text.startswith('E-mail '):
            await self.desk.cards.set(manager_key(self.desk.profiles.tenant, args['ticket']), {'to': to})
            (await http.post(f"/api/tickets/{args['ticket']}/comments", json={
                'body': 'Manager informé du risque détecté par l’assistant (e-mail Outlook de la RH).',
                'internal': False})).raise_for_status()
        return Reply(f"Manager de **{args['name']}** ({args['reference']}) : {sent.text}", sent.cards)

    # ------------------------------------- demande au support (arrivant, jour J)
    async def prepare_request(self, category: str, title: str, description: str) -> Reply:
        wanted = fold(str(category or '')).upper()
        code = next((c for c, label in REQUEST_CATEGORIES.items()
                     if wanted in (c, fold(label).upper()) or wanted.startswith(c[:5])), None)
        if code is None:
            raise ApprovalError('Catégorie attendue : ' + ', '.join(REQUEST_CATEGORIES) + '.')
        title = ' '.join(str(title or '').split())[:120]
        description = str(description or '').strip()[:2000]
        if len(title) < 3 or len(description) < 10:
            raise ApprovalError('Titre et description (besoin, symptôme, impact, déjà essayé) requis.')
        if SECRET_TEXT.search(f'{title}\n{description}'):
            raise ApprovalError('La demande contient un mot de passe ou un code : retirez-le, le support ne le '
                                'demande jamais.')
        body = [text_block(description[:1500]),
                text_block('Pré-remplie à partir de notre échange. La référence s’affiche une fois la demande créée ; '
                           'le technicien est prévenu.', isSubtle=True, size='Small')]
        return await self._issue('request', {'code': code, 'title': title, 'description': description},
                                 'Envoyer une demande au support',
                                 [('Catégorie', REQUEST_CATEGORIES[code]), ('Titre', title)], body,
                                 confirm='Envoyer au support')

    async def _do_request(self, http, me, identity, args, *, key, **_):
        categories = (await http.get('/api/categories')).raise_for_status().json()
        category = next((c for c in categories if c.get('code') == args['code'] and c.get('kind') == 'request'), None)
        if category is None:
            return Reply('Catégorie indisponible dans le ticketing : rien n’a été créé.')
        result = (await http.post('/api/tickets', json={'categoryId': category['id'], 'title': args['title'],
                                                         'description': args['description']},
                                  headers={'Idempotency-Key': key})).raise_for_status().json()
        if not result.get('replayed'):
            link = await update_link(self.desk.cards, self.desk.profiles.tenant, tickets=1) or {}
            self.desk._events.append({'kind': 'request', 'ticket': result['id'], 'reference': result['reference'],
                                      'title': args['title'], 'who': link.get('name') or identity.name or
                                      'le nouvel arrivant'})
        return Reply(f"Demande **{result['reference']}** créée et transmise au support : « {args['title']} ». Le "
                     'technicien est prévenu.')
