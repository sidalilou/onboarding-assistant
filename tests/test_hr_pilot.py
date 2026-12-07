"""Troisième profil du pilote : les RH déclarent l'arrivée, suivent la frise et relancent le support."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from types import SimpleNamespace as NS

import httpx

from agent.app import build_assistant
from agent.assistant import PROACTIVE_INDEX, CollectingSink
from agent.config import Settings
from agent.hr_desk import HR_ACTION, HR_DEMO, HR_FOLLOW, HRDesk, demo_arrival_date
from agent.identity import UserIdentity
from agent.pilot_profiles import PilotProfiles
from agent.storage import MemoryConversationStore
from agent.technician import ACTION, DELAY, DOSSIER, REFERENCE, TechnicianDesk
from agent.timeline import PARIS, milestones, risks
from mock_api.app import create_app
from mock_api.pilot_case import TICKET_ID, PilotCase
from mock_api.store import Store, parse_user_aliases
from test_technician_pilot import StateService, ticked, toggles
from testkit import action_data, run

TENANT = 'aaaaaaaa-0000-4000-8000-000000000001'
ALAN, CAMILLE, LEGACY, INES = [UserIdentity(f'bbbbbbbb-0000-4000-8000-00000000000{i}', tenant_id=TENANT)
                               for i in (1, 2, 3, 4)]
ALIASES = (f'{ALAN.object_id}=support,{CAMILLE.object_id}=autre-collaborateur,'
           f'{LEGACY.object_id}=collaborateur,{INES.object_id}=rh')
PROFILES = PilotProfiles.from_aliases(ALIASES, TENANT)
URL = 'http://127.0.0.1:8080'


def pilot(backend=None):
    seed = Store.seeded(rate_limit_per_minute=None)
    seed.user_aliases = parse_user_aliases(ALIASES)
    transport = httpx.ASGITransport(app=create_app(seed, pilot=PilotCase(backend or StateService())))
    cards = MemoryConversationStore()
    assistant = build_assistant(Settings(ticketing_api_base_url=URL), transport=transport, conversations=cards)
    assistant.employee_profiles = PROFILES
    tech = TechnicianDesk(PROFILES, URL, cards, transport=transport)
    hr = HRDesk(PROFILES, URL, cards, transport=transport)
    inbox: dict[str, list] = {ALAN.object_id: [], INES.object_id: [], CAMILLE.object_id: []}

    async def send(oid, reply):
        inbox[oid].append(reply)
        return True

    async def notifier(reference, reply):
        inbox[reference['oid']].append(reply)

    # Même câblage que l'hôte (`hosting/server.py`).
    assistant.workstation_gate = True
    tech.on_change = lambda: assistant.notify_user(PROFILES.newcomer, notifier)
    tech.on_event = lambda event: hr.notify_event(event, send)
    hr.on_event = lambda event: tech.alert(event, send)
    hr.on_change = tech.on_change
    assistant.on_ticket_created = lambda event: tech.alert(event, send)

    async def handover_answer(event):
        await hr.notify_event(event, send)
        await tech.alert(event, send)

    assistant.on_handover_answer = handover_answer
    return NS(tech=tech, hr=hr, assistant=assistant, inbox=inbox, send=send, notifier=notifier, cards=cards,
              transport=transport)


async def settle(p):
    await p.tech.drain()
    await p.hr.drain()
    await p.assistant.drain()


def texts(replies):
    return [r.text for r in replies]


def test_profiles_accept_one_optional_hr_alias_without_support_rights():
    assert PROFILES.hr == INES.object_id and INES.object_id not in PROFILES.employees | {PROFILES.technician}
    assert PilotProfiles.from_aliases(ALIASES.rsplit(',', 1)[0], TENANT).hr is None

    async def scenario():
        p = pilot()
        async with httpx.AsyncClient(base_url=URL, transport=p.transport,
                                     headers={'X-User-Object-Id': INES.object_id}) as http:
            me = (await http.get('/api/me')).json()
            assert me['canDeclareArrival'] and me['canFollowArrivals'] and not me['canSupport']
            assert (await http.get('/api/tickets', params={'support': 'true'})).status_code == 403
            rows = (await http.get('/api/tickets')).json()
            # Les arrivées seulement, jamais les demandes des collaborateurs.
            assert rows and {r['kind'] for r in rows} == {'onboarding'}
            poc10 = next(r for r in rows if r['reference'] == 'POC-10')
            detail = (await http.get(f"/api/tickets/{poc10['id']}")).json()
            assert all(c['visibility'] == 'public' for c in detail['comments']) and not detail['assistantSummary']
            task = detail['tasks'][2]
            http.headers['X-CSRF-TOKEN'] = me['csrfToken']
            refused = await http.patch(f"/api/tickets/{poc10['id']}/tasks/{task['id']}",
                                       json={'expectedVersion': task['version'], 'done': True})
            assert refused.status_code == 403
        assert 'Accès refusé' in (await p.hr.turn(ALAN, None, 'bonjour')).text
        assert 'Accès refusé' in (await p.tech.turn(INES, None, 'bonjour')).text
    run(scenario())


def test_hr_declares_camille_then_support_and_newcomer_are_notified_at_the_right_time():
    async def scenario():
        p = pilot()
        await p.cards.set(PROACTIVE_INDEX, {'oids': {CAMILLE.object_id: {'tenant': TENANT}}})
        await p.cards.set('conversation:' + CAMILLE.object_id, {'oid': CAMILLE.object_id})
        home = await p.hr.turn(INES, None, 'bonjour')
        assert 'Espace RH' in json.dumps(home.cards, ensure_ascii=False) and 'pas encore déclarée' in home.text
        preview = await p.hr.turn(INES, action_data(home.cards, HR_DEMO))
        arrival = demo_arrival_date(datetime.now(PARIS).date())
        assert 'Camille' in preview.text and str(arrival.day) in preview.text
        created = await p.hr.turn(INES, action_data(preview.cards, HR_ACTION))
        await settle(p)
        assert f'Arrivée déclarée : {REFERENCE}' in created.text and 'Dans les temps' in created.text
        assert 'créé dans l’ITSM' in created.text
        frise = json.dumps(created.cards, ensure_ascii=False)
        assert 'Frise d’arrivée' in frise and 'Déclaration RH' in frise and 'Remise du PC' in frise
        for owner in ('Responsable : RH', 'Responsable : Automatisation (annuaire)', 'Responsable : Technicien',
                      'Responsable : Nouvel arrivant, attestée à la remise'):
            assert owner in frise
        # Le technicien est prévenu dans Teams ; Camille n'a pas encore de compte, donc rien pour elle.
        alert, = p.inbox[ALAN.object_id]
        assert 'déclarée par les RH' in alert.text and action_data(alert.cards, DOSSIER)['ticketId'] == TICKET_ID
        assert p.inbox[CAMILLE.object_id] == []
        screen = await p.tech.turn(ALAN, action_data(alert.cards, DOSSIER))
        # Le compte n'est pas validé à la main : automatisation de l'annuaire à J-7 (simulable en démo).
        assert REFERENCE in screen.text and '0/5' in screen.text and 'automatisation' in screen.text
        assert not toggles(screen.cards) and 'Valider' not in json.dumps(screen.cards, ensure_ascii=False)
        await p.tech.turn(ALAN, action_data(screen.cards, ACTION))
        await settle(p)
        # Compte créé : premier message (court) pour Camille, frise à jour pour les RH.
        welcome, = p.inbox[CAMILLE.object_id]
        assert 'Bienvenue' in welcome.text and 'mobile ou web' in welcome.text and '1/5' in welcome.text
        assert 'start_request' not in json.dumps(welcome.cards) and 'list_tickets' not in json.dumps(welcome.cards)
        update, = p.inbox[INES.object_id]
        assert 'automatisation de l’annuaire' in update.text and '1/5' in update.text
        again = await p.hr.turn(INES, action_data(preview.cards, HR_ACTION))
        assert REFERENCE in again.text and len(p.inbox[ALAN.object_id]) == 1  # Double clic : une seule alerte.
    run(scenario())


def test_delay_reaches_hr_who_follows_up_with_support_without_any_step_change():
    async def scenario():
        p = pilot()
        preview = await p.hr.turn(INES, None, 'Déclare l’arrivée de Camille le 15 janvier, service Exploitation')
        await p.hr.turn(INES, action_data(preview.cards, HR_ACTION))
        await settle(p)
        screen = await p.tech.turn(ALAN, {'action': DOSSIER, 'ticketId': TICKET_ID})
        screen = await p.tech.turn(ALAN, ticked(screen.cards))  # Compte créé
        await settle(p)
        p.inbox[INES.object_id].clear()
        offer = await p.tech.turn(ALAN, action_data(screen.cards, DELAY))
        assert 'Préparation du matériel' in offer.text
        signal = {**action_data(offer.cards, ACTION), 'delay_reason': 'stock', 'note': 'livraison attendue jeudi'}
        done = await p.tech.turn(ALAN, signal)
        await settle(p)
        assert 'Retard signalé aux RH' in done.text and '1/5' in done.text
        assert 'Carte remplacée' in (await p.tech.turn(ALAN, signal)).text  # Usage unique.
        alert, = p.inbox[INES.object_id]
        assert 'Retard signalé par le technicien' in alert.text and 'rupture' in alert.text and 'jeudi' in alert.text
        assert 'En retard : Préparation du matériel' in json.dumps(alert.cards, ensure_ascii=False)
        # La relance RH : tracée dans le dossier, le technicien est prévenu, aucune étape ne change.
        follow = await p.hr.turn(INES, action_data(alert.cards, HR_FOLLOW))
        sent = await p.hr.turn(INES, {**action_data(follow.cards, HR_ACTION), 'note': 'Arrivée dans 3 jours, merci !'})
        await settle(p)
        assert 'Relance envoyée' in sent.text and '1/5' in sent.text
        relance = p.inbox[ALAN.object_id][-1]
        assert 'Relance RH' in relance.text and 'merci' in relance.text
        assert action_data(relance.cards, DOSSIER)['ticketId'] == TICKET_ID
        # Le balayage ne renvoie pas une alerte déjà transmise pour la même étape.
        assert (await p.hr.sweep(p.send))['alerted'] == 0
    run(scenario())


def test_sweep_alerts_hr_once_per_overdue_step_of_its_own_arrivals():
    async def scenario():
        p = pilot()
        soon = datetime.now(PARIS).date() + timedelta(days=3)
        preview = await p.hr.turn(INES, None, f'Déclare l’arrivée de Jordan Martin le {soon:%d/%m/%Y}')
        created = await p.hr.turn(INES, action_data(preview.cards, HR_ACTION))
        await settle(p)
        assert 'En retard' in created.text
        p.inbox[INES.object_id].clear()
        stats = await p.hr.sweep(p.send)
        # Compte (J-7) et matériel (J-5) dépassés ; le dossier de référence POC-10 n'est pas une déclaration RH.
        assert stats == {'checked': 1, 'alerted': 2}
        assert all('Échéance dépassée' in t and 'Jordan Martin' in t for t in texts(p.inbox[INES.object_id]))
        assert (await p.hr.sweep(p.send))['alerted'] == 0
    run(scenario())


def test_teams_routes_hr_to_its_own_space_and_refuses_cross_profile_actions(monkeypatch):
    async def scenario():
        from unittest.mock import AsyncMock

        from agent.hosting import m365_app
        monkeypatch.setattr(m365_app, 'reply_activity', lambda reply: reply)
        p = pilot()
        handlers = {}

        def route(key):
            def register(handler):
                handlers[key] = handler
                return handler
            return register

        m365_app.register_handlers(NS(activity=route, conversation_update=route), p.assistant, TENANT,
                                   technician=p.tech, hr=p.hr, trusted_activity=lambda identity: True)
        for method in ('on_message', 'on_card_action', 'on_installation'):
            monkeypatch.setattr(p.assistant, method, AsyncMock(side_effect=AssertionError(method)))
        activity = {'from': {'aadObjectId': INES.object_id}, 'channelId': 'msteams', 'text': 'bonjour',
                    'conversation': {'tenantId': TENANT, 'conversationType': 'personal'}}
        context = NS(activity=activity, send_activity=AsyncMock())
        await handlers['message'](context, None)
        assert 'Espace RH' in json.dumps(context.send_activity.await_args.args[0].cards, ensure_ascii=False)
        context.activity = {**activity, 'value': {'action': 'pilot_technician_delay', 'ticketId': TICKET_ID}}
        await handlers['message'](context, None)
        assert 'Action non reconnue' in context.send_activity.await_args.args[0].text
        # Microsoft 365 Copilot : fil 1:1 annoncé « msteams:COPILOT » / « groupChat », accepté sans écraser
        # la conversation Teams utilisée pour les notifications push.
        await p.cards.set('desk-conversation:' + INES.object_id, {'conversation': {'id': 'teams-1to1'}})
        copilot = {**activity, 'channelId': 'msteams:COPILOT',
                   'conversation': {'tenantId': TENANT, 'conversationType': 'groupChat', 'id': '19:x@thread.v2'}}
        context.activity = copilot
        await handlers['message'](context, None)
        assert 'Espace RH' in json.dumps(context.send_activity.await_args.args[0].cards, ensure_ascii=False)
        assert (await p.cards.get('desk-conversation:' + INES.object_id))['conversation']['id'] == 'teams-1to1'
        # Ouverture d'un fil Copilot (installationUpdate puis membersAdded) : aucun écran d'accueil en double.
        sent = context.send_activity.await_count
        context.activity = {**copilot, 'type': 'installationUpdate', 'action': 'add', 'recipient': {'id': 'bot'},
                            'members_added': [{'id': 'bot'}]}
        await handlers['installationUpdate'](context, None)
        await handlers['membersAdded'](context, None)
        assert context.send_activity.await_count == sent
        context.activity = {**copilot, 'channelId': 'msteams'}  # Vrai groupe Teams : refusé.
        await handlers['message'](context, None)
        assert 'identifier' in context.send_activity.await_args.args[0]
        context.activity = {**activity, 'from': {'aadObjectId': CAMILLE.object_id}, 'value': {'action': HR_DEMO}}
        await handlers['message'](context, None)
        assert 'autre profil' in context.send_activity.await_args.args[0]
    run(scenario())


def test_collaborator_request_notifies_the_technician_directly():
    async def scenario():
        p = pilot()
        p.assistant._spawn(p.assistant.on_ticket_created({
            'kind': 'request', 'ticket': TICKET_ID, 'reference': 'POC-11', 'title': 'Accès Outlook', 'who': 'Camille'}))
        await settle(p)
        alert, = p.inbox[ALAN.object_id]
        assert 'Nouvelle demande POC-11 de Camille' in alert.text
    run(scenario())


def test_timeline_marks_overdue_signalled_and_completed_steps():
    today = date(2099, 1, 10)
    detail = {'ticket': {'reference': 'POC-1', 'createdAt': '2099-01-01T09:00:00Z', 'arrivalDate': '2099-01-14'},
              'onboarding': {'arrivalDate': '2099-01-14'},
              'tasks': [{'key': k, 'label': '', 'position': i, 'status': s, 'completedAt': '2099-01-05T10:00:00Z'}
                        for i, (k, s) in enumerate([('account', 'done'), ('hardware', 'todo'), ('software', 'todo'),
                                                    ('charter', 'todo'), ('pc_handover', 'todo')], 1)],
              'comments': [{'visibility': 'public', 'body': '⚠️ Retard signalé · Installation des logiciels : licence'}]}
    rows = {r.key: r for r in milestones(detail, today)}
    assert rows['account'].state == 'done' and rows['account'].when == '05/01'
    assert rows['hardware'].state == 'late' and rows['hardware'].when == 'avant le 09/01'
    assert rows['software'].state == 'signalled' and rows['software'].note == 'licence'
    assert rows['charter'].state == 'todo' and [r.key for r in risks(list(rows.values()))] == ['hardware', 'software']


def test_hr_confirms_for_the_newcomer_after_a_phone_call_and_a_decline_brings_a_new_proposal():
    async def scenario():
        from dataclasses import replace

        from agent.hr_desk import HR_CONFIRM, HR_INVITE, HR_PLAN, HR_PLAN_PICK, HR_PLAN_SEND
        from agent.timeline import handover
        p = pilot()
        await p.cards.set(PROACTIVE_INDEX, {'oids': {CAMILLE.object_id: {'tenant': TENANT}}})
        await p.cards.set('conversation:' + CAMILLE.object_id, {'oid': CAMILLE.object_id})
        preview = await p.hr.turn(INES, action_data((await p.hr.turn(INES, None, 'bonjour')).cards, HR_DEMO))
        await p.hr.turn(INES, action_data(preview.cards, HR_ACTION))
        early = await p.hr.turn(INES, {'action': HR_PLAN})
        assert 'pas encore prêt' in early.text  # Les RH proposent la réunion quand le PC est prêt.
        screen = await p.tech.turn(ALAN, {'action': DOSSIER, 'ticketId': TICKET_ID})
        for _ in range(3):  # Compte (automatisation simulée), matériel, logiciels.
            screen = await p.tech.turn(ALAN, ticked(screen.cards))
        await settle(p)

        async def propose():
            slots = await p.hr.turn(INES, {'action': HR_PLAN})
            pick = await p.hr.turn(INES, action_data(slots.cards, HR_PLAN_PICK))
            reply = await p.hr.turn(INES, action_data(pick.cards, HR_PLAN_SEND))
            await settle(p)
            return reply

        sent = await propose()
        assert action_data(sent.cards, HR_CONFIRM) and 'OpenUrl' not in json.dumps(sent.cards)
        with_invite = [a for c in sent.cards for a in c['actions'] if a['data'].get('action') == HR_INVITE]
        assert not with_invite  # Pas d'invitation avant l'accord.
        # Camille demande un autre créneau : les RH sont prévenues et peuvent reproposer.
        arrivante = replace(CAMILLE, name='Camille Test')
        proposal = p.inbox[CAMILLE.object_id][-1]
        form = await p.assistant.on_card_action(arrivante, action_data(proposal.cards, 'request_other_slot'),
                                                CollectingSink())
        declined = {**action_data(form.cards, 'decline_handover_slot'), 'note': 'Plutôt l’après-midi'}
        await p.assistant.on_card_action(arrivante, declined, CollectingSink())
        await settle(p)
        told = p.inbox[INES.object_id][-1]
        assert 'demande un autre créneau' in told.text and 'après-midi' in told.text and action_data(told.cards, HR_PLAN)
        assert 'demande un autre créneau' in p.inbox[ALAN.object_id][-1].text
        sent = await propose()
        # Sans réponse de Camille (pas de poste), confirmation par les RH après un appel, tracée dans le dossier.
        before = len(p.inbox[CAMILLE.object_id])
        offer = await p.hr.turn(INES, action_data(sent.cards, HR_CONFIRM))
        done = await p.hr.turn(INES, action_data(offer.cards, HR_ACTION))
        await settle(p)
        assert 'accord obtenu par téléphone' in done.text and action_data(done.cards, HR_INVITE)
        async with p.hr._client() as http:
            detail = await p.hr._detail(http, TICKET_ID)
        assert handover(detail)['status'] == 'accepted' and handover(detail)['by'] == 'hr'
        assert any('par les RH pour le nouvel arrivant' in c['body'] for c in detail['comments'])
        assert len(p.inbox[CAMILLE.object_id]) == before + 1 and 'RH' in p.inbox[CAMILLE.object_id][-1].text
        assert 'accord transmis par les RH' in p.inbox[ALAN.object_id][-1].text
        assert 'Carte remplacée' in (await p.hr.turn(INES, action_data(offer.cards, HR_ACTION))).text
    run(scenario())


def test_routine_creates_the_account_at_j_minus_7_like_the_directory_automation():
    async def scenario():
        p = pilot()
        soon = datetime.now(PARIS).date() + timedelta(days=5)
        later = datetime.now(PARIS).date() + timedelta(days=20)
        for name, day in (('Jordan Martin', soon), ('Noa Bernard', later)):
            preview = await p.hr.turn(INES, None, f'Déclare l’arrivée de {name} le {day:%d/%m/%Y}')
            await p.hr.turn(INES, action_data(preview.cards, HR_ACTION))
        await settle(p)
        p.inbox[ALAN.object_id].clear()
        p.inbox[INES.object_id].clear()
        stats = await p.tech.automation_sweep(p.send)
        await settle(p)
        assert stats['automated'] == 1  # J-7 atteint pour Jordan seulement ; POC-10 a déjà son compte.
        assert 'Compte de Jordan Martin créé par l’automatisation' in p.inbox[ALAN.object_id][-1].text
        assert 'automatisation de l’annuaire' in p.inbox[INES.object_id][-1].text
        assert (await p.tech.automation_sweep(p.send))['automated'] == 0
    run(scenario())


def test_arrival_without_a_pilot_teams_account_is_handed_over_on_technician_attestation():
    async def scenario():
        p = pilot()
        day = datetime.now(PARIS).date() + timedelta(days=20)
        preview = await p.hr.turn(INES, None, f'Déclare l’arrivée de Jordan Martin le {day:%d/%m/%Y}')
        created = await p.hr.turn(INES, action_data(preview.cards, HR_ACTION))
        await settle(p)
        jordan = next(a for c in created.cards for a in c['actions'] if a['data'].get('ticketId'))['data']['ticketId']
        screen = await p.tech.turn(ALAN, {'action': DOSSIER, 'ticketId': jordan})
        for _ in range(3):  # Compte (automatisation), matériel, logiciels.
            screen = await p.tech.turn(ALAN, ticked(screen.cards))
        # Pas de compte Teams du pilote pour accepter un créneau : la remise reste attestée par le technicien.
        assert toggles(screen.cards)[0] == 'chk_pc_handover_1'
        frise = await p.hr.turn(INES, {'action': 'pilot_hr_timeline', 'ticketId': jordan})
        assert 'convenu par les RH et le technicien' in json.dumps(frise.cards, ensure_ascii=False)
    run(scenario())
