"""Work IQ direct (sans toolbox) : connexion déléguée, jeton chiffré, appel MCP avec Bearer, function calling."""
from __future__ import annotations

import base64
import json
import time
from urllib.parse import parse_qs, urlsplit
from unittest.mock import AsyncMock

import httpx
import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from agent.copilot_bridge import BridgeError
from agent.storage import MemoryConversationStore
from agent.workiq_auth import (CALENDAR_SCOPE, WORKIQ_SCOPE, DelegatedTokens, StateError, bind_user, current_user,
                               make_state, pkce_challenge, pkce_verifier, read_state, seal, unseal)
from agent.workiq_direct import DirectWorkIQ
from agent.workiq_functions import WorkIQFunctions
from agent.workiq_scheduling import WorkIQConsentRequired, WorkIQUnavailable
from onboarding_mcp import workiq_login
from test_copilot_channel import KEY, bridge_for, signed
from test_hr_pilot import ALAN, INES, TENANT, pilot
from testkit import action_data, run

AUTH = 'https://onboarding-mcp.example.test'
NONCE = 'ab' * 16
TOKEN_URL = f'https://login.microsoftonline.com/{TENANT}/oauth2/v2.0/token'


def jwt(**claims) -> str:
    part = lambda value: base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b'=').decode()  # noqa: E731
    return f"{part({'alg': 'none'})}.{part(claims)}.sig"


def tokens(store=None, handler=None, clock=time.time) -> DelegatedTokens:
    transport = httpx.MockTransport(handler or (lambda request: pytest.fail('appel Entra inattendu')))
    return DelegatedTokens(store or MemoryConversationStore(), KEY, tenant=TENANT, client_id='app-workiq',
                           client_secret=lambda: 'secret-client', auth_base_url=AUTH, transport=transport, clock=clock)


def state_of(url: str) -> str:
    return parse_qs(urlsplit(url).query)['state'][0]


# ----------------------------------------------------------------- state signé

def test_state_is_signed_bound_to_the_user_and_expires():
    state = make_state(KEY, ALAN.object_id, TENANT, NONCE, now=1000)
    assert read_state(KEY, state, now=1001)['oid'] == ALAN.object_id
    body, sig = state.split('.')
    forged = make_state(KEY, INES.object_id, TENANT, NONCE, now=1000).split('.')[0] + '.' + sig
    for bad, now in ((forged, 1001), (state, 1000 + 601), (state + 'x', 1001), ('a.b.c', 1001),
                     (make_state(bytes(32), ALAN.object_id, TENANT, NONCE, now=1000), 1001)):
        with pytest.raises(StateError):
            read_state(KEY, bad, now=now)
    # Le serveur MCP applique exactement les mêmes règles (clé, PKCE, chiffrement).
    assert workiq_login.read_state(KEY, state, now=1001) == read_state(KEY, state, now=1001)
    with pytest.raises(workiq_login.StateError):
        workiq_login.read_state(KEY, state, now=2000)
    assert workiq_login.pkce_verifier(KEY, state) == pkce_verifier(KEY, state)
    assert unseal(KEY, workiq_login.seal(KEY, 'rt', ALAN.object_id), ALAN.object_id) == 'rt'
    with pytest.raises(ValueError):
        unseal(KEY, seal(KEY, 'rt', ALAN.object_id), INES.object_id)


# ----------------------------------------------------------------- jetons délégués

def test_missing_token_asks_for_sign_in_and_the_relay_consumes_the_nonce_once():
    async def scenario():
        vault = tokens()
        with pytest.raises(WorkIQConsentRequired) as consent:
            await vault.access_token(ALAN.object_id, TENANT, WORKIQ_SCOPE)
        url = consent.value.url
        assert url.startswith(f'{AUTH}/workiq/login?state=')
        data = read_state(KEY, state_of(url))
        assert (data['oid'], data['tid']) == (ALAN.object_id, TENANT)
        # Deux refus dans le même tour : même lien, même nonce.
        with pytest.raises(WorkIQConsentRequired) as again:
            await vault.access_token(ALAN.object_id, TENANT, CALENDAR_SCOPE)
        assert again.value.url == url
        sealed = seal(KEY, 'refresh-1', ALAN.object_id)
        for args in ({'nonce': 'cd' * 16, 'tid': TENANT, 'sealed': sealed},
                     {'nonce': data['n'], 'tid': 'aaaaaaaa-0000-4000-8000-000000000099', 'sealed': sealed}):
            with pytest.raises(PermissionError):
                await vault.save(ALAN.object_id, args)
        assert await vault.save(ALAN.object_id, {'nonce': data['n'], 'tid': TENANT, 'sealed': sealed}) == {'stored': True}
        with pytest.raises(PermissionError):  # usage unique
            await vault.save(ALAN.object_id, {'nonce': data['n'], 'tid': TENANT, 'sealed': sealed})
        stored = await vault.store.get(f'workiq-token:{ALAN.object_id}')
        assert stored['sealed'] == sealed and 'refresh-1' not in json.dumps(stored)
    run(scenario())


def test_expired_sign_in_link_is_refused():
    async def scenario():
        now = [1000.0]
        vault = tokens(clock=lambda: now[0])
        nonce = read_state(KEY, state_of(await vault.login_url(ALAN.object_id, TENANT)), now=now[0])['n']
        now[0] += 601
        with pytest.raises(PermissionError):
            await vault.save(ALAN.object_id, {'nonce': nonce, 'tid': TENANT, 'sealed': seal(KEY, 'rt', ALAN.object_id)})
    run(scenario())


def test_refresh_uses_the_confidential_client_rotates_and_caches_the_token():
    calls = []

    def entra(request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode())
        calls.append(form)
        assert str(request.url) == TOKEN_URL
        return httpx.Response(200, json={'access_token': jwt(oid=ALAN.object_id, tid=TENANT), 'expires_in': 3600,
                                         'refresh_token': 'refresh-2'})

    async def scenario():
        store = MemoryConversationStore()
        await store.set(f'workiq-token:{ALAN.object_id}', {'sealed': seal(KEY, 'refresh-1', ALAN.object_id)})
        vault = tokens(store, entra)
        first = await vault.access_token(ALAN.object_id, TENANT, WORKIQ_SCOPE)
        assert await vault.access_token(ALAN.object_id, TENANT, WORKIQ_SCOPE) == first and len(calls) == 1
        assert calls[0]['grant_type'] == ['refresh_token'] and calls[0]['refresh_token'] == ['refresh-1']
        assert calls[0]['client_secret'] == ['secret-client'] and calls[0]['scope'] == [f'{WORKIQ_SCOPE} offline_access']
        rotated = (await store.get(f'workiq-token:{ALAN.object_id}'))['sealed']
        assert unseal(KEY, rotated, ALAN.object_id) == 'refresh-2'
        await vault.access_token(ALAN.object_id, TENANT, CALENDAR_SCOPE)
        assert calls[1]['refresh_token'] == ['refresh-2'] and calls[1]['scope'][0].startswith(CALENDAR_SCOPE)
    run(scenario())


@pytest.mark.parametrize('response,expected', [
    (httpx.Response(400, json={'error': 'invalid_grant'}), WorkIQConsentRequired),
    (httpx.Response(200, json={'access_token': jwt(oid=INES.object_id, tid=TENANT), 'expires_in': 3600}),
     WorkIQUnavailable)])
def test_revoked_or_foreign_refresh_token_is_dropped(response, expected):
    async def scenario():
        store = MemoryConversationStore()
        await store.set(f'workiq-token:{ALAN.object_id}', {'sealed': seal(KEY, 'refresh-1', ALAN.object_id)})
        with pytest.raises(expected):
            await tokens(store, lambda request: response).access_token(ALAN.object_id, TENANT, WORKIQ_SCOPE)
        assert await store.get(f'workiq-token:{ALAN.object_id}') is None
    run(scenario())


# ----------------------------------------------------------------- appel MCP direct

class FakeVault:
    tenant = TENANT

    def __init__(self):
        self.invalidated = []

    async def access_token(self, oid, tid, scope):
        return f'jeton-{oid[-1]}-{"agenda" if scope == CALENDAR_SCOPE else "workiq"}'

    def invalidate(self, oid, scope):
        self.invalidated.append((oid, scope))


def test_direct_client_calls_work_iq_with_the_delegated_bearer_token():
    seen = []

    def server(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append((request.url.host, request.headers['Authorization'], body.get('method'),
                     request.headers.get('Mcp-Session-Id')))
        if body['method'] == 'initialize':
            return httpx.Response(200, headers={'mcp-session-id': 's-1'},
                                  json={'jsonrpc': '2.0', 'id': 1, 'result': {'protocolVersion': '2025-06-18'}})
        if body['method'] == 'notifications/initialized':
            return httpx.Response(202)
        name, args = body['params']['name'], body['params']['arguments']
        if name == 'ask':
            message = {'jsonrpc': '2.0', 'id': 2, 'result': {'structuredContent': {'answer': f"Réponse : {args['question']}"}}}
            return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                                  text=f'event: message\ndata: {json.dumps(message)}\n\n')
        assert name == 'CreateEvent' and args['attendeeEmails'] == ['camille@exemple.test']
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': 2, 'result': {
            'content': [{'type': 'text', 'text': 'Créé.\n{"id": "evt-1"}'}]}})

    async def scenario():
        client = DirectWorkIQ(FakeVault(), transport=httpx.MockTransport(server))
        with pytest.raises(WorkIQUnavailable):  # aucun tour Teams vérifié : aucun jeton utilisé
            await client.ask('procédure MFA ?')
        bind_user(ALAN.object_id, TENANT)
        assert await client.ask('procédure MFA ?') == 'Réponse : procédure MFA ?'
        assert await client.ask('VPN ?') == 'Réponse : VPN ?'
        from datetime import datetime, timezone
        start = datetime(2026, 12, 15, 9, tzinfo=timezone.utc)
        event = await client.create_event(subject='Point', start=start, end=start.replace(hour=10),
                                          attendees=['camille@exemple.test'])
        assert event['id'] == 'evt-1'
        return seen

    seen = run(scenario())
    assert [s[2] for s in seen if s[0] == 'workiq.svc.cloud.microsoft'] == [
        'initialize', 'notifications/initialized', 'tools/call', 'tools/call']  # session MCP réutilisée
    assert all(s[1] == 'Bearer jeton-1-workiq' for s in seen if s[0] == 'workiq.svc.cloud.microsoft')
    assert {s[1] for s in seen if s[0] == 'agent365.svc.cloud.microsoft'} == {'Bearer jeton-1-agenda'}
    assert seen[2][3] == 's-1'
    assert current_user.get() is None  # le contexte du tour ne fuit pas hors de la coroutine


def test_direct_client_drops_a_rejected_token():
    vault = FakeVault()

    async def scenario():
        bind_user(ALAN.object_id, TENANT)
        client = DirectWorkIQ(vault, transport=httpx.MockTransport(lambda request: httpx.Response(401)))
        with pytest.raises(WorkIQUnavailable):
            await client.ask('procédure ?')
    run(scenario())
    assert vault.invalidated == [(ALAN.object_id, WORKIQ_SCOPE)]


# ----------------------------------------------------------------- sélection du mode

def test_mode_selection_keeps_toolbox_by_default(monkeypatch):
    from agent.hosting import server

    for name in ('WORKIQ_MODE', 'WORKIQ_FUNCTIONS', 'WORKIQ_TOOLBOX_ENDPOINT'):
        monkeypatch.delenv(name, raising=False)
    assert server.workiq_mode() == 'toolbox' and not server.workiq_functions_enabled()
    assert server.workiq_factory(MemoryConversationStore(), KEY.hex()) == (None, None)
    monkeypatch.setenv('WORKIQ_MODE', 'graph')
    with pytest.raises(ValueError):
        server.workiq_mode()
    monkeypatch.setenv('WORKIQ_MODE', 'direct')
    assert server.workiq_functions_enabled()
    monkeypatch.setenv('WORKIQ_FUNCTIONS', '0')
    assert not server.workiq_functions_enabled()
    # Configuration incomplète : Work IQ désactivé, l'agent démarre quand même.
    assert server.workiq_factory(MemoryConversationStore(), KEY.hex()) == (None, None)
    assert server.workiq_factory(MemoryConversationStore(), '') == (None, None)
    for name, value in (('EXPECTED_TENANT_ID', TENANT), ('WORKIQ_CLIENT_ID', 'app-workiq'),
                        ('WORKIQ_CLIENT_SECRET', 'secret-client'), ('WORKIQ_AUTH_BASE_URL', AUTH)):
        monkeypatch.setenv(name, value)
    make, vault = server.workiq_factory(MemoryConversationStore(), KEY.hex())
    scheduler = make(())
    assert isinstance(scheduler, DirectWorkIQ) and scheduler.tokens is vault
    assert scheduler.calendar_endpoint.endswith(f'/tenants/{TENANT}/servers/mcp_CalendarTools')


# ----------------------------------------------------------------- relais signé et pages de connexion

def test_bridge_relays_the_token_only_when_direct_mode_is_enabled():
    async def scenario():
        p = pilot()
        bridge = bridge_for(p)
        args = {'nonce': NONCE, 'tid': TENANT, 'sealed': 'v1.x'}
        with pytest.raises(BridgeError) as disabled:
            await bridge.handle(signed(ALAN.object_id, 'workiq_token', args))
        assert disabled.value.code == 'workiq_direct_disabled'
        bridge.workiq_tokens = tokens(p.cards)
        with pytest.raises(BridgeError) as refused:  # aucun lien émis : nonce inconnu
            await bridge.handle(signed(ALAN.object_id, 'workiq_token', args))
        assert refused.value.code == 'workiq_state_rejected'
        state = state_of(await bridge.workiq_tokens.login_url(ALAN.object_id, TENANT))
        args['nonce'] = read_state(KEY, state)['n']
        args['sealed'] = seal(KEY, 'refresh-1', ALAN.object_id)
        assert await bridge.handle(signed(ALAN.object_id, 'workiq_token', args)) == {'stored': True}
    run(scenario())


class Routes:
    def __init__(self):
        self.routes = []

    def custom_route(self, path, methods):
        def register(handler):
            self.routes.append(Route(path, handler, methods=methods))
            return handler
        return register


verifiers: list[str] = []


def login_app(id_token_oid: str, bridge):
    def entra(request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode())
        assert form['grant_type'] == ['authorization_code'] and form['client_secret'] == ['secret-client']
        assert form['code'] == ['c0de'] and form['redirect_uri'] == [f'{AUTH}/workiq/callback']
        verifiers.append(form['code_verifier'][0])
        return httpx.Response(200, json={'refresh_token': 'refresh-1', 'access_token': 'x',
                                         'id_token': jwt(oid=id_token_oid, tid=TENANT)})

    routes = Routes()
    workiq_login.register_workiq_login(routes, bridge=bridge, master=KEY, tenant_id=TENANT, client_id='app-workiq',
                                       client_secret='secret-client', base_url=AUTH,
                                       transport=httpx.MockTransport(entra))
    return TestClient(Starlette(routes=routes.routes))


def test_login_page_redirects_to_entra_with_pkce_and_refuses_bad_state():
    client = login_app(ALAN.object_id, AsyncMock())
    state = make_state(KEY, ALAN.object_id, TENANT, NONCE)
    response = client.get('/workiq/login', params={'state': state}, follow_redirects=False)
    target = urlsplit(response.headers['location'])
    query = parse_qs(target.query)
    assert response.status_code == 302 and target.netloc == 'login.microsoftonline.com'
    assert query['code_challenge'] == [pkce_challenge(pkce_verifier(KEY, state))]
    assert query['code_challenge_method'] == ['S256'] and query['redirect_uri'] == [f'{AUTH}/workiq/callback']
    assert response.headers['cache-control'] == 'no-store'
    for bad in (state[:-2] + 'xx', make_state(KEY, ALAN.object_id, TENANT, NONCE, now=time.time() - 700),
                make_state(KEY, ALAN.object_id, 'aaaaaaaa-0000-4000-8000-000000000099', NONCE)):
        assert client.get('/workiq/login', params={'state': bad}, follow_redirects=False).status_code == 400


def test_callback_relays_a_sealed_token_for_the_signed_in_user_only():
    bridge = AsyncMock()
    state = make_state(KEY, ALAN.object_id, TENANT, NONCE)
    ok = login_app(ALAN.object_id, bridge).get('/workiq/callback', params={'state': state, 'code': 'c0de'})
    assert ok.status_code == 200 and 'connecté' in ok.text and 'refresh-1' not in ok.text
    assert verifiers[-1] == pkce_verifier(KEY, state)  # même vérificateur PKCE qu'au /login
    oid, op, args = bridge.call.await_args.args
    assert (oid, op, args['nonce'], args['tid']) == (ALAN.object_id, 'workiq_token', NONCE, TENANT)
    assert unseal(KEY, args['sealed'], ALAN.object_id) == 'refresh-1'
    other = AsyncMock()
    mismatch = login_app(INES.object_id, other).get('/workiq/callback', params={'state': state, 'code': 'c0de'})
    assert mismatch.status_code == 403 and other.call.await_count == 0
    expired = make_state(KEY, ALAN.object_id, TENANT, NONCE, now=time.time() - 700)
    assert login_app(ALAN.object_id, other).get('/workiq/callback', params={'state': expired, 'code': 'c'}).status_code == 400


# ----------------------------------------------------------------- function calling dans les espaces

def test_model_proposes_an_event_that_is_only_created_after_card_confirmation():
    async def agent(question, functions, space):
        await functions.search_microsoft365(question)
        result = await functions.propose_event('Point d’accueil', '2099-01-05T10:00', '2099-01-05T10:30',
                                               ['camille@exemple.test'], 'Salle A')
        assert result['statut'] == 'proposition'
        return 'Je vous propose un point lundi à 10 h.'

    async def scenario():
        p = pilot()
        for desk, who in ((p.tech, ALAN), (p.hr, INES)):
            desk.scheduler = AsyncMock()
            desk.scheduler.ask = AsyncMock(return_value='Procédure trouvée.')
            desk.scheduler.create_event = AsyncMock(return_value={'id': 'evt-1', 'webLink': 'https://outlook.test/e'})
            desk.workiq_agent = agent
            offer = await desk.turn(who, None, 'Trouve un créneau pour le point d’accueil avec camille@test')
            desk.scheduler.create_event.assert_not_awaited()  # rien n'est écrit sans confirmation
            assert 'Envoyer l’invitation' in json.dumps(offer.cards, ensure_ascii=False)
            confirm = action_data(offer.cards, desk.EVENT_SEND)
            sent = await desk.turn(who, confirm)
            assert 'Invitation envoyée' in json.dumps(sent.cards, ensure_ascii=False)
            kwargs = desk.scheduler.create_event.await_args.kwargs
            assert kwargs['attendees'] == ['camille@exemple.test'] and kwargs['subject'] == 'Point d’accueil'
            again = await desk.turn(who, confirm)  # double clic : aucun second événement
            assert 'déjà utilisée' in again.text and desk.scheduler.create_event.await_count == 1
    run(scenario())


def test_function_consent_shows_the_sign_in_card_and_model_failure_falls_back_to_search():
    link = f'{AUTH}/workiq/login?state=abc'

    async def consenting(question, functions, space):
        await functions.search_microsoft365(question)
        return 'Connectez-vous.'

    async def broken(question, functions, space):
        raise RuntimeError('modèle indisponible')

    async def scenario():
        p = pilot()
        p.tech.scheduler = AsyncMock()
        p.tech.scheduler.ask = AsyncMock(side_effect=WorkIQConsentRequired(link))
        p.tech.workiq_agent = consenting
        reply = await p.tech.turn(ALAN, None, 'Où est la procédure VPN ?')
        assert reply.cards[0]['actions'][0]['url'] == link
        p.tech.scheduler.ask = AsyncMock(return_value='Procédure VPN [doc](https://tenant.sharepoint.com/vpn.docx)')
        p.tech.workiq_agent = broken
        fallback = await p.tech.turn(ALAN, None, 'Où est la procédure VPN ?')
        assert 'vpn.docx' in json.dumps(fallback.cards) and p.tech.scheduler.ask.await_count == 1
    run(scenario())


def test_propose_event_rejects_past_or_oversized_slots_and_bad_attendees():
    async def scenario():
        functions = WorkIQFunctions(AsyncMock())
        for args in (('Point', '2000-01-01T10:00', '2000-01-01T10:30', ['a@test.fr']),
                     ('Point', '2099-01-01T10:00', '2099-01-01T16:00', ['a@test.fr']),
                     ('Point', '2099-01-01T10:00', '2099-01-01T10:30', ['pas-une-adresse'])):
            assert 'erreur' in await functions.propose_event(*args)
        assert functions.proposal is None
    run(scenario())
