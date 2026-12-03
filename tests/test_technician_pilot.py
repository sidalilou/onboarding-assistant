"""Parcours pilote : vrais handlers et API Swagger, service d'état partagé remplacé hors ligne."""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import httpx
import pytest

from agent.app import build_assistant
from agent.assistant import PROACTIVE_INDEX, CollectingSink
from agent.config import Settings
from agent.hosting.m365_app import register_handlers
from agent.hosting import server
from agent.identity import UserIdentity
from agent.pilot_profiles import PilotProfiles
from agent.storage import MemoryConversationStore
from agent.technician import ACTION, CASE_PATH, DOSSIER, PLAN, PLAN_PICK, PLAN_SEND, REFERENCE, TechnicianDesk
from mock_api.app import create_app
from mock_api.pilot_case import CaseConflict, FoundryCaseBackend, PilotCase
from mock_api.pilot_case import TICKET_ID as PILOT_TICKET_ID
from mock_api.store import Store, parse_user_aliases
from testkit import CONFIRMED_WORD, action_data, run

TENANT = 'aaaaaaaa-0000-4000-8000-000000000001'
ALAN, CAMILLE, LEGACY = [UserIdentity(f'bbbbbbbb-0000-4000-8000-00000000000{i}', tenant_id=TENANT) for i in (1, 2, 3)]
ALIASES = f'{ALAN.object_id}=support,{CAMILLE.object_id}=autre-collaborateur,{LEGACY.object_id}=collaborateur'
PROFILES = PilotProfiles.from_aliases(ALIASES, TENANT)
URL = 'http://127.0.0.1:8080'


class StateService:
    def __init__(self):
        self.wire, self.etag, self.failure = None, 0, None
        self.others: dict[str, str] = {}

    @asynccontextmanager
    async def transaction(self, key=None):
        if key not in (None, PILOT_TICKET_ID):
            # Agrégat des demandes créées pendant le pilote (partagé entre conteneurs).
            async def save(value):
                self.others[key] = json.dumps(value)

            yield (json.loads(self.others[key]) if key in self.others else None), save
            return
        version, wire = self.etag, self.wire

        async def commit(value):
            await asyncio.sleep(0)  # Autorise deux sessions à avoir lu le même ETag.
            if version != self.etag:
                raise CaseConflict
            if self.failure == 'before':
                raise OSError
            self.wire, self.etag = json.dumps(value), version + 1
            if self.failure == 'after':
                raise TimeoutError

        yield json.loads(wire) if wire else None, commit


def toggles(cards):
    return [n['id'] for c in cards for n in c['body'] if n.get('type') == 'Input.Toggle']


def ticked(cards, skip=()):
    """Ce que Teams fusionne dans `value` à l'envoi : données de l'action + valeur de chaque toggle."""
    return {**action_data(cards, ACTION), **{i: 'false' if i in skip else 'true' for i in toggles(cards)}}


def instance(backend, cards=None):
    seed = Store.seeded(rate_limit_per_minute=None)
    seed.user_aliases = parse_user_aliases(ALIASES)
    transport = httpx.ASGITransport(app=create_app(seed, pilot=PilotCase(backend)))
    assistant = build_assistant(Settings(ticketing_api_base_url=URL), transport=transport, conversations=cards)
    assistant.employee_profiles = PROFILES
    desk = TechnicianDesk(PROFILES, URL, assistant.conversations, transport=transport)
    return NS(desk=desk, assistant=assistant, seed=seed, transport=transport)


def test_two_instances_and_restart_share_only_the_declared_case():
    async def scenario():
        shared, cards = StateService(), MemoryConversationStore()
        a, b = instance(shared, cards), instance(shared, cards)
        progress = b.assistant.tools_for(CAMILLE).get_my_onboarding_progress
        assert not (await progress())['found']
        declare = action_data((await a.desk.turn(ALAN, {'action': DOSSIER})).cards, ACTION)
        assert not shared.wire
        screen = await b.desk.turn(ALAN, declare)
        assert REFERENCE in screen.text and '0/5' in screen.text
        assert (await a.desk.turn(ALAN, declare)).text == screen.text and shared.etag == 1
        complete = ticked(screen.cards)
        assert '0/5' in (await progress())['progress']['progressLabel']
        replies = await asyncio.gather(a.desk.turn(ALAN, complete), b.desk.turn(ALAN, complete))
        assert sum('1/5' in r.text for r in replies) == 1
        assert sum('version' in r.text for r in replies) == 1
        # Compte coché par l'automatisation (simulée) puis tracé dans le dossier : deux écritures.
        assert shared.etag == 3 and 'automatisation de l’annuaire' in ''.join(r.text for r in replies)
        assert 'Compte créé' not in (await a.desk.turn(ALAN, complete)).text
        c = instance(shared)  # Pas de tickets, compteurs, cartes ni sessions HTTP hérités.
        current = (await c.assistant.tools_for(CAMILLE).get_my_onboarding_progress())['progress']
        assert (current['reference'], current['done'], current['total']) == (REFERENCE, 1, 5)
        assert '1/5' in (await c.desk.turn(ALAN, {'action': DOSSIER})).text
        legacy = (await c.assistant.tools_for(LEGACY).get_my_onboarding_progress())['progress']
        assert (legacy['reference'], legacy['done']) == ('POC-10', 2)
        async with httpx.AsyncClient(base_url=URL, transport=c.transport) as http:
            http.headers['X-User-Object-Id'] = ALAN.object_id
            me = (await http.get('/api/me')).json()
            http.headers['X-CSRF-TOKEN'] = me['csrfToken']
            assert (await http.post(CASE_PATH + '/comments?support=true', json={'body':'Confidentiel fictif', 'internal':True})).status_code == 204
            http.headers['X-User-Object-Id'] = CAMILLE.object_id
            assert 'Confidentiel' not in (await http.get(CASE_PATH)).raise_for_status().text
            assert (await http.get(CASE_PATH + '?support=true')).status_code == 403
            http.headers['X-User-Object-Id'] = LEGACY.object_id
            assert (await http.get(CASE_PATH)).status_code == 404
    run(scenario())


@pytest.mark.parametrize('failure,expected', [('before', 0), ('after', 1)])
def test_uncertain_write_never_confirms_and_reopens_canonical_revision(failure, expected):
    async def scenario():
        service = StateService()
        a = instance(service)
        declare = action_data((await a.desk.turn(ALAN, {'action': DOSSIER})).cards, ACTION)
        complete = ticked((await a.desk.turn(ALAN, declare)).cards)
        service.failure = failure
        failed = await a.desk.turn(ALAN, complete)
        assert 'Impossible de vérifier' in failed.text and not failed.cards
        assert f'{expected}/5' in (await instance(service).desk.turn(ALAN, {'action': DOSSIER})).text
    run(scenario())


def test_notification_for_a_deleted_request_explains_instead_of_failing():
    async def scenario():
        from agent.technician import OPEN
        a = instance(StateService())
        reply = await a.desk.turn(ALAN, {'action': OPEN, 'ticketId': '916760dc-8aa6-4763-85dd-32b6e2ca690a'})
        assert 'n’existe plus' in reply.text and 'Impossible de vérifier' not in reply.text
    run(scenario())


async def answer_slot(side, accept=True):
    """Camille répond au créneau proposé (API du ticketing, comme son clic dans Teams)."""
    async with httpx.AsyncClient(base_url=URL, transport=side.transport,
                                 headers={'X-User-Object-Id': CAMILLE.object_id}) as http:
        me = (await http.get('/api/me')).json()
        http.headers['X-CSRF-TOKEN'] = me['csrfToken']
        version = (await http.get(CASE_PATH)).json()['onboarding']['version']
        (await http.post(CASE_PATH + '/handover/response',
                         json={'expectedVersion': version, 'accept': accept})).raise_for_status()


def test_each_step_requires_all_its_checks_before_any_write():
    async def scenario():
        service = StateService()
        a = instance(service)
        screen = await a.desk.turn(ALAN, action_data((await a.desk.turn(ALAN, {'action': DOSSIER})).cards, ACTION))
        # Compte : automatisation de l'annuaire à J-7, aucun contrôle manuel ni bouton « Valider ».
        assert toggles(screen.cards) == [] and 'automatisation' in screen.text
        assert 'Valider' not in json.dumps(screen.cards, ensure_ascii=False)
        screen = await a.desk.turn(ALAN, action_data(screen.cards, ACTION))
        assert '1/5' in screen.text
        etag, ids = service.etag, toggles(screen.cards)
        assert ids == ['chk_hardware_1', 'chk_hardware_2', 'chk_hardware_3', 'chk_hardware_4']
        refused = await a.desk.turn(ALAN, ticked(screen.cards, skip={'chk_hardware_3'}))
        text = json.dumps(refused.cards, ensure_ascii=False)
        assert 'Contrôles manquants' in text and 'Accessoires' in text and service.etag == etag
        assert action_data(refused.cards, ACTION) == action_data(screen.cards, ACTION)
        for extra in [{'chk_software_1': 'true'}, {'chk_hardware_1': 'oui'}, {'role': 'support'}]:
            assert not (await a.desk.turn(ALAN, {**ticked(screen.cards), **extra})).cards
        assert service.etag == etag
        for done, key in enumerate(['hardware', 'software'], 2):
            assert toggles(screen.cards)[0] == f'chk_{key}_1'
            screen = await a.desk.turn(ALAN, ticked(screen.cards))
            assert f'{done}/5' in screen.text
        # Remise du PC : rien à valider tant que le créneau n'est pas accepté par Camille.
        assert toggles(screen.cards) == [] and 'Remise du PC' in screen.text
        offer = await a.desk.turn(ALAN, action_data(screen.cards, PLAN))  # Repli : pas de profil RH.
        pick = await a.desk.turn(ALAN, action_data(offer.cards, PLAN_PICK))
        await a.desk.turn(ALAN, action_data(pick.cards, PLAN_SEND))
        screen = await a.desk.turn(ALAN, {'action': DOSSIER})
        assert toggles(screen.cards) == [] and 'en attente de la réponse' in screen.text
        await answer_slot(a)
        screen = await a.desk.turn(ALAN, {'action': DOSSIER})
        for done, key in enumerate(['pc_handover', 'charter'], 4):
            assert toggles(screen.cards)[0] == f'chk_{key}_1'
            screen = await a.desk.turn(ALAN, ticked(screen.cards))
            assert f'{done}/5' in screen.text
        assert 'Dossier complet' in screen.text and not screen.cards
    run(scenario())


def test_validated_step_notifies_newcomer_at_once_and_sweep_stays_idempotent():
    async def scenario():
        a = instance(StateService())
        storage, sent = a.assistant.conversations, []
        await storage.set(PROACTIVE_INDEX, {'oids': {CAMILLE.object_id: {'tenant': TENANT}}})
        await storage.set('conversation:' + CAMILLE.object_id, {'id': 'conversation-arrivant'})

        async def notifier(reference, reply):
            sent.append((reference['id'], reply.text))

        a.desk.on_change = lambda: a.assistant.notify_user(PROFILES.newcomer, notifier)
        screen = await a.desk.turn(ALAN, action_data((await a.desk.turn(ALAN, {'action': DOSSIER})).cards, ACTION))
        await a.desk.drain()
        # Pas encore de compte, donc ni Teams ni PC : le nouvel arrivant n'est pas encore sollicité.
        assert sent == []
        screen = await a.desk.turn(ALAN, action_data(screen.cards, ACTION))  # Automatisation J-7 (simulée).
        await asyncio.gather(*a.desk._pending)
        assert len(sent) == 1 and sent[0][0] == 'conversation-arrivant' and '1/5' in sent[0][1]
        refused = await a.desk.turn(ALAN, ticked(screen.cards, skip={'chk_hardware_1'}))
        await asyncio.gather(*a.desk._pending)
        assert len(sent) == 1
        await a.desk.turn(ALAN, ticked(refused.cards))
        await asyncio.gather(*a.desk._pending)
        assert len(sent) == 2 and '2/5' in sent[1][1]
        assert (await a.assistant.run_sweep(notifier))['notified'] == 0 and len(sent) == 2
    run(scenario())


def test_without_workstation_the_newcomer_only_gets_the_welcome_and_the_handover_slot():
    async def scenario():
        a = instance(StateService())
        a.assistant.workstation_gate = True
        storage, sent = a.assistant.conversations, []
        await storage.set(PROACTIVE_INDEX, {'oids': {CAMILLE.object_id: {'tenant': TENANT}}})
        await storage.set('conversation:' + CAMILLE.object_id, {'id': 'conversation-arrivant'})

        async def notifier(reference, reply):
            sent.append(reply)

        a.desk.on_change = lambda: a.assistant.notify_user(PROFILES.newcomer, notifier)
        screen = await a.desk.turn(ALAN, action_data((await a.desk.turn(ALAN, {'action': DOSSIER})).cards, ACTION))
        screen = await a.desk.turn(ALAN, action_data(screen.cards, ACTION))
        await a.desk.drain()
        welcome, = sent
        cards = json.dumps(welcome.cards, ensure_ascii=False)
        assert 'Bienvenue' in welcome.text and 'mobile ou web' in welcome.text
        assert 'start_request' not in cards and 'list_tickets' not in cards and 'demandes au support' in cards
        for _ in range(2):  # Matériel puis logiciels : étapes du technicien, rien pour l'arrivant sans poste.
            screen = await a.desk.turn(ALAN, ticked(screen.cards))
            await a.desk.drain()
        assert len(sent) == 1 and '3/5' in screen.text
        offer = await a.desk.turn(ALAN, action_data(screen.cards, PLAN))
        pick = await a.desk.turn(ALAN, action_data(offer.cards, PLAN_PICK))
        await a.desk.turn(ALAN, action_data(pick.cards, PLAN_SEND))
        await a.desk.drain()
        proposal = sent[-1]
        text = proposal.text + json.dumps(proposal.cards, ensure_ascii=False)
        assert len(sent) == 2 and 'accept_handover_slot' in text and 'request_other_slot' in text
        assert 'proposé' in text and not CONFIRMED_WORD.search(text) and 'preview_calendar_slot' not in text
        briefing = await a.assistant.on_card_action(CAMILLE, {'action': 'show_briefing'}, CollectingSink())
        guide = next(e for e in briefing.cards[0]['body'] if e.get('id') == 'guide')
        assert len(guide['items']) == 1  # Avant la remise : accueil sur site seulement (pas la première connexion).
        assert (await a.assistant.run_sweep(notifier))['notified'] == 0 and len(sent) == 2
    run(scenario())


def simulate_data(cards):
    return next(a['data'] for c in cards for a in c.get('actions', []) if a['data'].get('simulate'))


def test_software_install_simulation_shows_log_without_any_write():
    async def scenario():
        service = StateService()
        a = instance(service)
        screen = await a.desk.turn(ALAN, action_data((await a.desk.turn(ALAN, {'action': DOSSIER})).cards, ACTION))
        assert not [x for c in screen.cards for x in c.get('actions', []) if x['data'].get('simulate')]
        for _ in range(2):
            screen = await a.desk.turn(ALAN, ticked(screen.cards))
        assert toggles(screen.cards)[0] == 'chk_software_1'
        etag, data = service.etag, simulate_data(screen.cards)
        assert not (await a.desk.turn(CAMILLE, data)).cards
        assert not (await a.desk.turn(ALAN, {**data, 'simulate': 'uninstall'})).cards
        log = await a.desk.turn(ALAN, data)
        text = json.dumps(log.cards, ensure_ascii=False)
        assert 'code retour 0' in log.text and 'SIMULATION' in text and 'Client VPN' in text and 'exit 0' in text
        assert service.etag == etag and '2/5' in log.text and toggles(log.cards)[0] == 'chk_software_1'
        assert 'code retour 0' in (await a.desk.turn(ALAN, data)).text and service.etag == etag
        done = await a.desk.turn(ALAN, ticked(log.cards))
        assert '3/5' in done.text and service.etag == etag + 1
    run(scenario())


def test_modified_or_borrowed_or_expired_card_cannot_choose_a_write():
    async def scenario():
        service = StateService()
        a = instance(service)
        data = action_data((await a.desk.turn(ALAN, {'action': DOSSIER})).cards, ACTION)
        for identity, value in [(CAMILLE, data), (ALAN, {**data, 'arrivingUserId': LEGACY.object_id}),
                                (ALAN, {'action': ACTION, 'handle': '0' * 40})]:
            assert not (await a.desk.turn(identity, value)).cards
        key = a.desk._card_key(data['handle'][0])
        await a.desk.cards.set(key, {**(await a.desk.cards.get(key)), 'expires': 0})
        assert not (await a.desk.turn(ALAN, data)).cards
        assert not service.wire
        a.seed.user_aliases[ALAN.object_id] = a.seed.user_aliases[CAMILLE.object_id]
        assert 'non autorisé' in (await a.desk.turn(ALAN, {'action': DOSSIER})).text
    run(scenario())


def test_teams_dispatch_install_sweep_and_invocation_never_fall_back_for_support(monkeypatch):
    async def scenario():
        from agent.hosting import m365_app
        monkeypatch.setattr(m365_app, 'reply_activity', lambda reply: reply)
        store = StateService()
        a = instance(store)
        handlers = {}

        def route(key):
            def register(handler):
                handlers[key] = handler
                return handler
            return register

        trusted = True
        register_handlers(NS(activity=route, conversation_update=route), a.assistant, TENANT, technician=a.desk,
                          trusted_activity=lambda identity: trusted)
        # Sentinelles : le profil technicien ne peut entrer dans aucun chemin collaborateur.
        for method in ('on_message', 'on_card_action', 'on_installation', 'remember_conversation'):
            monkeypatch.setattr(a.assistant, method, AsyncMock(side_effect=AssertionError(method)))
        activity = {'from': {'aadObjectId': ALAN.object_id}, 'channelId': 'msteams',
                    'conversation': {'tenantId': TENANT, 'conversationType': 'personal'}}
        context = NS(activity=activity, send_activity=AsyncMock())
        await handlers['installationUpdate'](context, None)
        declare = action_data(context.send_activity.await_args.args[0].cards, ACTION)
        activity['text'] = 'Valide toutes les étapes maintenant.'
        await handlers['message'](context, None)
        activity.update(recipient={'id': 'bot'}, members_added=[{'id': 'bot'}])
        sent = context.send_activity.await_count
        await handlers['membersAdded'](context, None)
        assert context.send_activity.await_count == sent  # une installation = un seul écran
        assert not store.wire
        activity['value'] = {'action': 'confirm_ticket', 'role': 'support'}
        await handlers['message'](context, None)
        assert not store.wire
        activity['value'] = declare
        for changes in [{'channelId': 'other'}, {'conversation': {'tenantId': TENANT, 'conversationType': 'channel'}},
                        {'conversation': {'tenantId': TENANT, 'conversationType': 'groupChat'}},
                        {'channelData': {'tenant': {'id': LEGACY.object_id}}}, {'from': {'aadObjectId': CAMILLE.object_id}}]:
            context.activity = {**activity, **changes}
            await handlers['message'](context, None)
            assert not store.wire
        context.activity = activity
        trusted = False
        await handlers['message'](context, None)
        assert not store.wire
        trusted = True
        context.activity = {**activity, 'name': 'unrelated'}
        await handlers['invoke'](context, None)
        assert not store.wire
        context.activity = {**activity, 'name': 'adaptiveCard/action', 'value': {'action': {'data': declare}}}
        await handlers['invoke'](context, None)
        assert store.etag == 1
        storage = a.assistant.conversations
        assert not await storage.get(PROACTIVE_INDEX) and not await storage.get('welcome:' + ALAN.object_id)
        await storage.set(PROACTIVE_INDEX, {'oids': {ALAN.object_id: {'tenant': TENANT}}})
        await storage.set('conversation:' + ALAN.object_id, {'id': 'ancienne-installation'})
        notifier = AsyncMock()
        assert (await a.assistant.run_sweep(notifier))['skipped'] == 1
        notifier.assert_not_awaited()
        assert store.etag == 1
    run(scenario())


class FoundryStorageConflictError(Exception):
    pass


class RacingCards(MemoryConversationStore):
    """Simule un second tour Teams qui écrit la même carte juste avant nous (409 côté Foundry)."""

    def __init__(self):
        super().__init__()
        self.raced = False

    async def set(self, key, value):
        if key.startswith('pilot-card:') and not self.raced:
            self.raced = True
            await super().set(key, {**value, 'handle': value['handle'][0] + 'f' * 40})
            raise FoundryStorageConflictError('409')
        await super().set(key, value)


def test_concurrent_install_turns_share_one_card_without_unavailable_message():
    async def scenario():
        cards = RacingCards()
        a = instance(StateService(), cards)
        first, second = await asyncio.gather(a.desk.turn(ALAN, None), a.desk.turn(ALAN, None))
        assert cards.raced
        for reply in (first, second):
            assert 'Impossible' not in reply.text
            assert action_data(reply.cards, ACTION)['handle'].endswith('f' * 40)
    run(scenario())


def test_sdk_adapter_retries_a_conflicting_write():
    from agent.storage import SdkStorageAdapter

    class Storage:
        calls = 0

        async def write(self, changes):
            Storage.calls += 1
            if Storage.calls == 1:
                raise FoundryStorageConflictError('409')
            self.saved = changes

    storage = Storage()
    adapter = SdkStorageAdapter.__new__(SdkStorageAdapter)
    adapter._storage, adapter._item_cls = storage, lambda value: value
    run(adapter.set('k', {'v': 1}))
    assert Storage.calls == 2 and storage.saved == {'k': {'v': 1}}


@pytest.mark.parametrize('spec,tenant', [(ALIASES + ',*=collaborateur', TENANT), (ALIASES, None),
                                        (ALIASES + ',' + ALAN.object_id + '=collaborateur', TENANT),
                                        (f'*=support,{CAMILLE.object_id}=autre-collaborateur', TENANT)])
def test_ambiguous_or_open_support_configuration_is_rejected(spec, tenant):
    with pytest.raises(ValueError):
        PilotProfiles.from_aliases(spec, tenant)


def test_pilot_host_never_installs_the_simulator_or_a_mutating_invocation(monkeypatch):
    sdk = pytest.importorskip('azure.ai.agentserver.activity')
    from test_hosting_adapters import FakeSdkStorage

    class StubHost:
        def __init__(self, routes):
            self.routes = routes
            self.agent_app = NS(options=NS(storage=FakeSdkStorage()), activity=self.route, conversation_update=self.route)

        @staticmethod
        def route(key):
            return lambda handler: handler

    monkeypatch.setattr(sdk, 'ActivityAgentServerHost', StubHost)
    monkeypatch.setattr(server, 'DemoCase', lambda *a, **kw: pytest.fail('simulateur construit'))
    monkeypatch.setenv('EMBEDDED_MOCK_API', '1')
    monkeypatch.setenv('MOCK_USER_ALIASES', ALIASES)
    host = server.build_host(Settings(expected_tenant_id=TENANT))
    invocation, = (r.endpoint for r in host.routes if r.path == '/invocations')
    for wrap in (False, True):
        for task, status, error in [('demo_advance', 400, 'demo_disabled'), ('pilot_technician_confirm', 400, 'unknown_task'),
                                    ('onboarding_sweep', 200, None)]:
            payload = {'task': task, 'role': 'support'}
            response = run(invocation(NS(json=AsyncMock(return_value={'input': payload} if wrap else payload))))
            assert (response.status_code, json.loads(response.body).get('error')) == (status, error)


def test_activity_gate_requires_platform_subject_bound_to_tenant_and_sender(monkeypatch):
    core = pytest.importorskip('azure.ai.agentserver.core')
    ctx = NS(call_id='opaque-call', user_id='opaque-partition', original_subject=None)
    monkeypatch.setattr(core, 'get_request_context', lambda: ctx)
    monkeypatch.setenv('FOUNDRY_HOSTING_ENVIRONMENT', 'test')
    assert not server.hosted_activity(ALAN)
    ctx.original_subject = NS(idtype='user', tid=TENANT.upper(), oid=ALAN.object_id.upper())
    assert server.hosted_activity(ALAN) and not server.hosted_activity(CAMILLE)
    ctx.original_subject.idtype = 'app'
    assert not server.hosted_activity(ALAN)
    # Publication Tenant (Agent 365) : sans sujet utilisateur, seul le tenant attendu est accepté.
    monkeypatch.setenv('TEAMS_TENANT_AUTH', '1')
    monkeypatch.setenv('EXPECTED_TENANT_ID', TENANT)
    assert server.hosted_activity(ALAN)
    assert not server.hosted_activity(UserIdentity(ALAN.object_id, tenant_id='aaaaaaaa-0000-4000-8000-000000000099'))
    ctx.original_subject.idtype = 'user'
    assert not server.hosted_activity(CAMILLE)  # Un sujet utilisateur présent doit toujours correspondre.
    monkeypatch.delenv('FOUNDRY_HOSTING_ENVIRONMENT')
    assert not server.hosted_activity(ALAN)


def test_foundry_adapter_no_file_fallback_and_conditional_writes(monkeypatch):
    sdk = pytest.importorskip('azure.ai.agentserver.core.storage')
    backend = FoundryCaseBackend(TENANT)

    async def scenario():
        monkeypatch.delenv('FOUNDRY_HOSTING_ENVIRONMENT', raising=False)
        with pytest.raises(RuntimeError):
            async with backend.transaction():
                pass
        monkeypatch.setenv('FOUNDRY_HOSTING_ENVIRONMENT', 'test')
        from unittest.mock import MagicMock
        store = MagicMock(get_item=AsyncMock(return_value=None), create_item=AsyncMock(), set_item=AsyncMock())
        factory = AsyncMock(return_value=store)
        monkeypatch.setattr(sdk.FoundryStateStore, 'get_or_create', factory)
        async with backend.transaction() as (old, commit):
            assert old is None
            await commit({'v': 1})
        store.create_item.assert_awaited_once()
        store.create_item.side_effect = sdk.FoundryStorageConflictError('déjà créé')
        with pytest.raises(CaseConflict):
            async with backend.transaction() as (_, commit):
                await commit({'v': 1})
        store.get_item.return_value = NS(etag='E1', value={'v': 1})
        store.set_item.side_effect = sdk.FoundryStoragePreconditionError('obsolète')
        with pytest.raises(CaseConflict):
            async with backend.transaction() as (old, commit):
                assert old == {'v': 1}
                await commit({'v': 2})
        assert store.set_item.await_args.kwargs == {'if_match': 'E1'}
        assert factory.await_args.kwargs == {'user_isolation': False}
    run(scenario())


def test_alan_sees_camille_ticket_in_support_queue_with_internal_notes():
    async def scenario():
        from agent.technician import OPEN, QUEUE
        from mock_api.store import stable_id
        a = instance(StateService())
        async with httpx.AsyncClient(transport=a.transport, base_url=URL,
                                     headers={'X-User-Object-Id': CAMILLE.object_id}) as http:
            token = (await http.get('/api/me')).json()['csrfToken']
            created = await http.post('/api/tickets', headers={'X-CSRF-TOKEN': token, 'Idempotency-Key': '6f1c2a3e-0000-4000-8000-00000000a001'},
                                      json={'categoryId': stable_id('cat:workstation'), 'title': 'Écran noir',
                                            'description': 'L’écran reste noir au démarrage.'})
            ticket = created.raise_for_status().json()
        async with httpx.AsyncClient(transport=a.transport, base_url=URL,
                                     headers={'X-User-Object-Id': ALAN.object_id}) as http:
            token = (await http.get('/api/me')).json()['csrfToken']
            (await http.post(f"/api/tickets/{ticket['id']}/comments", params={'support': 'true'},
                             headers={'X-CSRF-TOKEN': token},
                             json={'body': 'Tester le câble de rechange.', 'internal': True})).raise_for_status()
        ref = ticket['reference']
        queue = await a.desk.turn(ALAN, None, 'Montre-moi les tickets en cours')
        assert ref in queue.text and 'File support' in queue.text
        opened = next(d for d in __import__('testkit').find_actions(queue.cards)
                      if d['action'] == OPEN and d['ticketId'] == ticket['id'])
        assert ref in (await a.desk.turn(ALAN, {'action': QUEUE})).text
        detail = await a.desk.turn(ALAN, opened)
        body = json.dumps(detail.cards, ensure_ascii=False)
        assert ref in detail.text and 'Écran noir' in body and 'Tester le câble de rechange.' in body
        assert action_data((await a.desk.turn(ALAN, {'action': DOSSIER})).cards, QUEUE) == {'action': QUEUE}
        assert 'tickets' not in (await a.desk.turn(CAMILLE, None, 'tickets')).text.lower()
    run(scenario())


def test_typed_queue_request_with_leftover_teams_value_shows_queue(monkeypatch):
    async def scenario():
        from agent.hosting import m365_app
        monkeypatch.setattr(m365_app, 'reply_activity', lambda reply: reply)
        a = instance(StateService())
        assert 'File support' in (await a.desk.turn(ALAN, {}, 'retour à la file')).text
        handlers = {}

        def route(key):
            def register(handler):
                handlers[key] = handler
                return handler
            return register

        register_handlers(NS(activity=route, conversation_update=route), a.assistant, TENANT, technician=a.desk,
                          trusted_activity=lambda identity: True)
        for text, value in [('retour à la file', {}), ('<p>Retour\u00a0à la file</p>', {'cardState': 1}),
                            ('<at>Assistant</at> tickets', None)]:
            activity = {'from': {'aadObjectId': ALAN.object_id}, 'channelId': 'msteams', 'text': text, 'value': value,
                        'conversation': {'tenantId': TENANT, 'conversationType': 'personal'}}
            context = NS(activity=activity, send_activity=AsyncMock())
            await handlers['message'](context, None)
            assert context.send_activity.await_args.args[0].text.startswith('File support'), text
    run(scenario())


def test_request_created_in_one_container_is_visible_to_support_in_another():
    async def scenario():
        from agent.technician import OPEN, QUEUE
        shared = StateService()
        camille_side, alan_side = instance(shared), instance(shared)
        async with httpx.AsyncClient(base_url=URL, transport=camille_side.transport,
                                     headers={'X-User-Object-Id': CAMILLE.object_id}) as http:
            me = (await http.get('/api/me')).json()
            category = next(c for c in (await http.get('/api/categories')).json() if c.get('kind') != 'onboarding')
            created = (await http.post('/api/tickets', headers={'X-CSRF-TOKEN': me['csrfToken'],
                                                                'Idempotency-Key': '6f1c2d3e-4b5a-4c6d-8e7f-001122334455'},
                                       json={'categoryId': category['id'], 'title': 'Problème de Wi-Fi à domicile',
                                             'description': 'Le Wi-Fi coupe toutes les 5 minutes.'}))
        assert created.status_code == 201, created.text
        reference = created.json()['reference']
        queue = await alan_side.desk.turn(ALAN, {'action': QUEUE})
        body = json.dumps(queue.cards, ensure_ascii=False)
        assert reference in body and 'Problème de Wi-Fi à domicile' in body
        detail = await alan_side.desk.turn(ALAN, action_data(queue.cards, OPEN))
        assert reference in detail.text
        # Camille la retrouve aussi depuis un autre conteneur (« Toutes mes demandes »).
        async with httpx.AsyncClient(base_url=URL, transport=alan_side.transport,
                                     headers={'X-User-Object-Id': CAMILLE.object_id}) as http:
            assert reference in [r['reference'] for r in (await http.get('/api/tickets')).json()]
    run(scenario())


def test_technician_declares_any_arrival_in_natural_language():
    async def scenario():
        shared, cards = StateService(), MemoryConversationStore()
        a, b = instance(shared, cards), instance(shared, cards)

        async def arrivals(side):
            async with httpx.AsyncClient(base_url=URL, transport=side.transport,
                                         headers={'X-User-Object-Id': ALAN.object_id}) as http:
                rows = (await http.get('/api/tickets', params={'support': 'true'})).json()
            return [r for r in rows if r['kind'] == 'onboarding' and 'Jordan' in r['title']]

        incomplete = await a.desk.turn(ALAN, None, "Déclare l'arrivée de Jordan Martin")
        assert 'la date d’arrivée' in incomplete.text and not await arrivals(a)
        preview = await a.desk.turn(ALAN, None, "Déclare l'arrivée de Jordan Martin le 5 janvier, "
                                                "service Comptabilité, site Saint-Denis")
        body = json.dumps(preview.cards, ensure_ascii=False)
        assert 'Comptabilité' in body and 'Saint-Denis' in body and '5 janvier' in body
        assert not await arrivals(a)  # Rien n'est créé avant la confirmation.
        confirm = action_data(preview.cards, ACTION)
        created = await a.desk.turn(ALAN, confirm)
        assert 'Arrivée déclarée : POC-' in created.text and '0/5' in created.text and 'Jordan Martin' in created.text
        reference = created.text.split('Arrivée déclarée : ')[1].split('.')[0]
        again = await a.desk.turn(ALAN, confirm)
        assert reference in again.text and len(await arrivals(b)) == 1  # Double clic : même dossier, partagé.
        home = await b.desk.turn(ALAN, None, 'bonjour')
        home_body = json.dumps(home.cards, ensure_ascii=False)
        assert reference in home_body and '▶ actif' in home_body
        screen = await b.desk.turn(ALAN, None, 'dossier')
        actions = [x.get('data', {}).get('action') for c in screen.cards for x in c.get('actions', [])]
        assert reference in screen.text and 'pilot_technician_plan' not in actions  # Work IQ : Camille seulement.
        done = await b.desk.turn(ALAN, ticked(screen.cards))
        assert 'automatisation' in done.text and '1/5' in done.text
        assert '1/5' in (await a.desk.turn(ALAN, None, 'dossier')).text
        # Le modèle peut compléter un champ non reconnu ; la valeur est revalidée avant l'aperçu.
        a.desk.extractor = AsyncMock(return_value={'arrivalDate': '2027-02-01', 'name': 'ignoré'})
        guessed = await a.desk.turn(ALAN, None, "Nouvelle arrivée de Noa Bernard en début de mois prochain")
        assert 'Noa Bernard' in json.dumps(guessed.cards, ensure_ascii=False) and '1er février 2027' in guessed.text
    run(scenario())


def test_dashboard_lists_open_cases_and_reset_needs_confirmation():
    async def scenario():
        from agent.technician import HOME, RESET, RESET_CONFIRM
        a = instance(StateService())
        home = await a.desk.turn(ALAN, None, 'bonjour')
        body = json.dumps(home.cards, ensure_ascii=False)
        assert 'Tableau de bord' in home.text and 'POC-10' in body and REFERENCE not in body
        declare = action_data(home.cards, ACTION)
        await a.desk.turn(ALAN, declare)
        home = await a.desk.turn(ALAN, {'action': HOME})
        body = json.dumps(home.cards, ensure_ascii=False)
        # Le tableau de bord seul : le dossier actif est indiqué, aucune carte de validation n'est imposée.
        assert REFERENCE in body and '▶ actif' in body and len(home.cards) == 1
        opened = await a.desk.turn(ALAN, action_data(home.cards, DOSSIER))
        assert REFERENCE in opened.text and '0/5' in opened.text
        assert '0/5' in (await a.desk.turn(ALAN, None, 'dossier')).text
        rows = [c['selectAction']['data'] for c in home.cards[0]['body'] if c.get('selectAction')]
        other = next(d for d in rows if d['action'] == DOSSIER and d['ticketId'] != PILOT_TICKET_ID)
        assert 'POC-10' in (await a.desk.turn(ALAN, other)).text
        assert '▶ actif' in json.dumps((await a.desk.turn(ALAN, {'action': HOME})).cards, ensure_ascii=False)
        assert 'POC-10' in (await a.desk.turn(ALAN, None, 'dossier')).text
        a.desk.on_reset = AsyncMock()
        offer = await a.desk.turn(ALAN, None, 'réinitialiser la démo')
        confirm = action_data(offer.cards, RESET_CONFIRM)
        assert a.desk.on_reset.await_count == 0
        stale, confirm = confirm, action_data((await a.desk.turn(ALAN, {'action': RESET})).cards, RESET_CONFIRM)
        assert stale['token'] != confirm['token'] and 'Rien n’a été supprimé' in (await a.desk.turn(ALAN, stale)).text
        confirm = action_data((await a.desk.turn(ALAN, {'action': RESET})).cards, RESET_CONFIRM)
        refused = await a.desk.turn(CAMILLE, confirm)
        assert a.desk.on_reset.await_count == 0 and 'refusé' in refused.text
        done = await a.desk.turn(ALAN, confirm)
        assert a.desk.on_reset.await_count == 1 and 'réinitialisée' in done.text
        replay = await a.desk.turn(ALAN, confirm)
        assert a.desk.on_reset.await_count == 1 and 'Rien n’a été supprimé' in replay.text
    run(scenario())
