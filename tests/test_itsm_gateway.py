"""Passerelle ITSM : l'agent hébergé et Copilot partagent le ticketing du microservice MCP."""
from __future__ import annotations

import json
import time
from types import SimpleNamespace as NS

import httpx
import jwt
import pytest

from agent.app import build_assistant
from agent.config import Settings
from agent.copilot_bridge import BridgeError, CopilotBridge
from agent.hosting.server import itsm_e2e
from agent.hr_desk import HR_ACTION, HR_DEMO, HRDesk
from agent.itsm_mcp import (McpItsmClient, McpItsmTransport, McpPilot, derive_key as agent_derive_key,
                            user_header)
from agent.storage import MemoryConversationStore
from agent.technician import TechnicianDesk
from mock_api.pilot_case import REQUESTS_KEY, TICKET_ID, CaseConflict
from mock_api.store import COLLABORATOR_ID, Store
from onboarding_mcp.agent_auth import SignedUserMiddleware, UserHeaderVerifier, derive_key
from onboarding_mcp.auth import EntraTokenVerifier
from onboarding_mcp.bridge import AgentBridge
from onboarding_mcp.case_store import BlobCaseBackend, MemoryCaseBackend
from onboarding_mcp.gateway import sanitize
from onboarding_mcp.itsm import ItsmResult, MockItsmAdapter
from onboarding_mcp.server import build_server
from test_hr_pilot import ALAN, ALIASES, CAMILLE, INES, LEGACY, PROFILES, URL
from test_mcp_server import APP, BASE, KEY as RSA_KEY, RESOURCE, TENANT, token
from test_technician_pilot import ticked
from testkit import action_data, run

AGENT_APP = '00000000-0000-4000-8000-0000000000a1'
AGENT_OID = '00000000-0000-4000-8000-0000000000a2'
STRANGER = 'bbbbbbbb-0000-4000-8000-000000000099'
MASTER = bytes(range(32))
INVOKE = 'https://agent.example.test/invocations'


def agent_token(app: str = AGENT_APP, oid: str = AGENT_OID) -> str:
    now = int(time.time())
    return jwt.encode({'iss': f'https://login.microsoftonline.com/{TENANT}/v2.0', 'aud': f'api://{APP}', 'tid': TENANT,
                       'oid': oid, 'azp': app, 'idtyp': 'app', 'iat': now, 'exp': now + 600}, RSA_KEY, algorithm='RS256')


def gateway(backend=None, bridge=None, itsm=None):
    itsm = itsm or MockItsmAdapter(backend or MemoryCaseBackend(), ALIASES, seed=Store.seeded(rate_limit_per_minute=None))
    verifier = EntraTokenVerifier(TENANT, APP, key_resolver=lambda _: RSA_KEY.public_key(),
                                  agent_app_ids=[AGENT_APP], agent_object_ids=[AGENT_OID])
    server = build_server(Store.seeded(), verifier, tenant_id=TENANT, app_id=APP, resource_url=RESOURCE,
                          bridge=bridge, itsm=itsm)
    app = SignedUserMiddleware(server.streamable_http_app(), UserHeaderVerifier(derive_key(MASTER)))
    return server, app, itsm


def body_of(method: str, params: dict) -> bytes:
    return json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}).encode()


async def post(app, body: bytes, *, bearer: str | None, user: str | None = None) -> httpx.Response:
    headers = {'Accept': 'application/json, text/event-stream', 'Content-Type': 'application/json'}
    if bearer:
        headers['Authorization'] = f'Bearer {bearer}'
    if user:
        headers['X-Onboarding-User'] = user
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as http:
        return await http.post('/mcp', content=body, headers=headers)


def signed(oid: str, body: bytes, **kw) -> str:
    return user_header(agent_derive_key(MASTER), oid, 'POST', '/mcp', body, **kw)


async def call(app, name: str, oid: str | None, bearer: str | None = None, **arguments):
    body = body_of('tools/call', {'name': name, 'arguments': arguments})
    response = await post(app, body, bearer=bearer or agent_token(), user=signed(oid, body) if oid else None)
    assert response.status_code == 200, response.text
    result = response.json()['result']
    if result.get('isError'):
        return None, result['content'][0]['text'].split(': ', 1)[-1]
    return result['structuredContent'], None


def test_signing_is_shared_between_agent_and_gateway():
    assert agent_derive_key(MASTER) == derive_key(MASTER)
    verifier = UserHeaderVerifier(derive_key(MASTER))
    assert verifier.verify(signed(ALAN.object_id, b'{}'), 'POST', '/mcp', b'{}') == ALAN.object_id


def test_agent_token_and_fresh_signed_user_header_are_both_required():
    async def scenario():
        server, app, _ = gateway()
        async with server.session_manager.run():
            listing = body_of('tools/list', {})
            assert (await post(app, listing, bearer=None)).status_code == 401
            for bad in (agent_token(app='00000000-0000-4000-8000-0000000000f1'),
                        agent_token(oid='00000000-0000-4000-8000-0000000000f2')):
                assert (await post(app, listing, bearer=bad)).status_code == 401
            # Jeton d'agent valide mais aucune identité utilisateur signée : aucun outil n'agit.
            assert (await call(app, 'itsm_session', None))[1] == 'Identité utilisateur signée absente.'
            # Jeton délégué (Copilot) : les outils de la passerelle restent réservés à l'agent.
            assert 'réservé' in (await call(app, 'itsm_session', ALAN.object_id, bearer=token(ALAN.object_id)))[1]
            body = body_of('tools/call', {'name': 'itsm_session', 'arguments': {}})
            other = body_of('tools/call', {'name': 'itsm_people', 'arguments': {}})
            good = signed(ALAN.object_id, body)
            refused = (
                user_header(bytes(32), ALAN.object_id, 'POST', '/mcp', body),             # mauvaise clé
                signed(ALAN.object_id, body, ts=int(time.time()) - 600),                  # horodatage expiré
                signed(ALAN.object_id, other),                                             # autre appel d'outil
                good.replace(ALAN.object_id, CAMILLE.object_id),                           # OID substitué
                'v1;oid=' + ALAN.object_id,                                                # mal formé
            )
            for header in refused:
                assert (await post(app, body, bearer=agent_token(), user=header)).status_code == 401
            assert (await post(app, body, bearer=agent_token(), user=good)).status_code == 200
            assert (await post(app, body, bearer=agent_token(), user=good)).status_code == 401  # rejeu
    run(scenario())


def test_agent_and_copilot_each_see_only_their_tools_and_copilot_keeps_the_token_oid():
    async def scenario():
        server, app, _ = gateway()
        async with server.session_manager.run():
            agent = (await post(app, body_of('tools/list', {}), bearer=agent_token())).json()['result']['tools']
            assert agent and all(t['name'].startswith('itsm_') for t in agent)
            copilot = (await post(app, body_of('tools/list', {}), bearer=token(INES.object_id))).json()['result']['tools']
            assert {t['name'] for t in copilot} == {'tableau_onboarding', 'relancer_support', 'signaler_retard',
                                                    'creer_demande'}
            # Un en-tête signé pour un autre utilisateur n'a aucun effet sur un outil Copilot : l'OID du jeton fait foi.
            body = body_of('tools/call', {'name': 'tableau_onboarding', 'arguments': {}})
            response = await post(app, body, bearer=token(INES.object_id), user=signed(ALAN.object_id, body))
            assert response.json()['result']['structuredContent']['profile'] == 'hr'
            # Un jeton d'agent n'identifie aucun utilisateur pour Copilot.
            body = body_of('tools/call', {'name': 'tableau_onboarding', 'arguments': {}})
            denied = (await post(app, body, bearer=agent_token(), user=signed(ALAN.object_id, body))).json()['result']
            assert denied['isError'] and 'Identité absente' in denied['content'][0]['text']
    run(scenario())


def test_roles_come_from_the_ticketing_and_unknown_accounts_get_nothing():
    async def scenario():
        server, app, _ = gateway()
        async with server.session_manager.run():
            assert 'pilote' in (await call(app, 'itsm_session', STRANGER))[1]
            assert (await call(app, 'itsm_list_tickets', CAMILLE.object_id, support=True))[1].startswith('Opération')
            assert (await call(app, 'itsm_people', CAMILLE.object_id))[1].startswith('Opération')
            assert (await call(app, 'itsm_demo_reset', INES.object_id))[1].startswith('Opération')
            assert (await call(app, 'itsm_people', INES.object_id))[0]['status'] == 200
            assert (await call(app, 'itsm_list_tickets', ALAN.object_id, support=True))[0]['status'] == 200
            mine = (await call(app, 'itsm_list_tickets', LEGACY.object_id))[0]['body']
            assert mine and (await call(app, 'itsm_comment', LEGACY.object_id, ticket_id=mine[0]['id'], body='x',
                                        internal=True))[1].startswith('Opération')
    run(scenario())


def test_collaborators_never_receive_internal_notes():
    async def scenario():
        server, app, itsm = gateway()
        async with server.session_manager.run():
            rows = (await call(app, 'itsm_list_tickets', LEGACY.object_id))[0]['body']
            seen = [(await call(app, 'itsm_ticket', LEGACY.object_id, ticket_id=r['id']))[0]['body'] for r in rows]
            assert seen and all(c['visibility'] == 'public' for d in seen for c in d['comments'])
            support = (await call(app, 'itsm_ticket', ALAN.object_id, ticket_id=rows[0]['id'], support=True))[0]
            assert any(c['visibility'] == 'internal' for c in support['body']['comments'])

        # Même si l'ITSM en renvoyait, la passerelle les retire hors rôle support.
        class Leaky:
            backend, base_url, transport = itsm.backend, itsm.base_url, itsm.transport

            def role(self, oid):
                return itsm.role(oid)

            async def call(self, oid, op, **_):
                return ItsmResult(200, {'ticket': {}, 'assistantSummary': 'interne',
                                        'comments': [{'visibility': 'internal', 'body': 'secret'}],
                                        'events': [{'visibility': 'internal'}]})

        server, app, _ = gateway(itsm=Leaky())
        async with server.session_manager.run():
            leaked = (await call(app, 'itsm_ticket', LEGACY.object_id, ticket_id=TICKET_ID))[0]['body']
            assert leaked == sanitize(leaked) and leaked['comments'] == [] and leaked['assistantSummary'] is None
    run(scenario())


def test_request_creation_is_idempotent_and_persisted_in_the_gateway_storage():
    async def scenario():
        backend = MemoryCaseBackend()
        server, app, _ = gateway(backend)
        async with server.session_manager.run():
            categories = (await call(app, 'itsm_categories', CAMILLE.object_id))[0]['body']
            category = next(c for c in categories if c['kind'] == 'request')
            args = {'category_id': category['id'], 'title': 'Écran noir', 'description': 'Depuis ce matin.',
                    'idempotency_key': 'c2a0d2a5-1f7e-4c55-9d0d-6a8a35c0a001'}
            first = (await call(app, 'itsm_create_request', CAMILLE.object_id, **args))[0]
            again = (await call(app, 'itsm_create_request', CAMILLE.object_id, **args))[0]
            assert (first['status'], again['status']) == (201, 200)
            assert first['body']['reference'] == again['body']['reference']
            assert REQUESTS_KEY in backend.items
        # Redémarrage du conteneur : même stockage, la demande est toujours là.
        server, app, _ = gateway(backend)
        async with server.session_manager.run():
            queue = (await call(app, 'itsm_list_tickets', ALAN.object_id, support=True))[0]['body']
            assert first['body']['reference'] in {r['reference'] for r in queue}
    run(scenario())


def teams_agent(app):
    """Agent hébergé en mode `ITSM_MODE=mcp` : espaces RH et technicien sur la passerelle."""
    async def mi():
        return agent_token()

    client = McpItsmClient(RESOURCE, MASTER, mi, transport=httpx.ASGITransport(app=app))
    transport = McpItsmTransport(client)
    cards = MemoryConversationStore()
    assistant = build_assistant(Settings(ticketing_api_base_url=URL), transport=transport, conversations=cards)
    assistant.employee_profiles = PROFILES
    tech = TechnicianDesk(PROFILES, URL, cards, transport=transport)
    hr = HRDesk(PROFILES, URL, cards, transport=transport)
    inbox: dict[str, list] = {ALAN.object_id: [], INES.object_id: [], CAMILLE.object_id: []}

    async def send(oid, reply):
        inbox[oid].append(reply)
        return True

    tech.on_event = lambda event: hr.notify_event(event, send)
    hr.on_event = lambda event: tech.alert(event, send)
    assistant.on_ticket_created = lambda event: tech.alert(event, send)
    bridge = CopilotBridge(PROFILES, URL, transport, cards, MASTER, technician=tech, hr=hr, send=send)
    return NS(tech=tech, hr=hr, assistant=assistant, inbox=inbox, send=send, cards=cards, transport=transport,
              bridge=bridge, client=client)


async def settle(p):
    await p.tech.drain()
    await p.hr.drain()
    await p.assistant.drain()


def test_teams_flows_run_on_the_gateway_and_copilot_actions_notify_teams_through_the_bridge():
    async def scenario():
        calls = []
        holder = {}

        async def invoke(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            calls.append(body['op'])
            try:
                return httpx.Response(200, json={'result': await holder['p'].bridge.handle(body)})
            except BridgeError as exc:
                return httpx.Response(exc.status, json={'error': exc.code, 'message': exc.message})

        async def mi():
            return 'jeton-mi'

        backend = MemoryCaseBackend()
        server, app, _ = gateway(backend, bridge=AgentBridge(INVOKE, MASTER, mi, transport=httpx.MockTransport(invoke)))
        p = holder['p'] = teams_agent(app)
        async with server.session_manager.run():
            # RH (Teams) déclare l'arrivée : écrite dans le stockage de la passerelle, technicien prévenu.
            declare = await p.hr.turn(INES, action_data((await p.hr.turn(INES, None, 'bonjour')).cards, HR_DEMO))
            await p.hr.turn(INES, action_data(declare.cards, HR_ACTION))
            await settle(p)
            assert TICKET_ID in backend.items and p.inbox[ALAN.object_id]
            # Technicien (Teams) valide une étape.
            screen = await p.tech.turn(ALAN, {'action': 'pilot_technician_dossier', 'ticketId': TICKET_ID})
            await p.tech.turn(ALAN, ticked(screen.cards))
            await settle(p)
            # Nouvel arrivant (Copilot) voit l'avancement : même ticketing, jeton délégué.
            board = await call(app, 'tableau_onboarding', None, bearer=token(CAMILLE.object_id))
            assert board[0]['arrivals'][0]['done'] == 1
            # RH (Copilot) relance : écriture dans la passerelle, notification Teams par le pont (op notify).
            before = len(p.inbox[ALAN.object_id])
            sent = (await call(app, 'relancer_support', None, bearer=token(INES.object_id), dossier='POC-0001',
                               message='Où en est le compte ?', confirme=True))[0]
            await settle(p)
            assert sent['status'] == 'envoyee' and sent['technicianNotified'] and calls == ['notify']
            assert 'Relance RH' in p.inbox[ALAN.object_id][before].text
            # Nouvel arrivant (Copilot) crée une demande : le technicien la voit dans Teams et dans sa file.
            created = (await call(app, 'creer_demande', None, bearer=token(CAMILLE.object_id),
                                  categorie_code='WORKSTATION', titre='Outlook ne s’ouvre pas',
                                  description='Erreur au démarrage.', confirme=True))[0]
            await settle(p)
            assert 'Nouvelle demande ' + created['reference'] in p.inbox[ALAN.object_id][-1].text
            async with httpx.AsyncClient(base_url=URL, transport=p.transport,
                                         headers={'X-User-Object-Id': ALAN.object_id}) as http:
                queue = (await http.get('/api/tickets', params={'support': 'true'})).json()
            assert created['reference'] in {r['reference'] for r in queue}
    run(scenario())


def test_itsm_e2e_probe_runs_the_three_profiles_through_the_gateway():
    async def scenario():
        server, app, _ = gateway()
        p = teams_agent(app)
        holder = {'profiles': PROFILES, 'transport': p.transport, 'conversations': p.cards, 'itsm_mode': 'mcp',
                  'pilot': McpPilot(p.client, PROFILES.technician)}
        async with server.session_manager.run():
            result = await itsm_e2e(holder, URL)
        assert result['ok'], result['steps']
        # Parcours métier par la passerelle : chaque profil ne fait que ce qui lui revient.
        assert {s['step'] for s in result['steps']} >= {
            'hr_declares_arrival', 'hr_cannot_tick_technical_step', 'account_done', 'hardware_done', 'software_done',
            'newcomer_sees_progress', 'newcomer_cannot_propose_slot', 'hr_proposes_handover',
            'slot_proposed_not_confirmed', 'newcomer_accepts_slot', 'slot_accepted_by_newcomer',
            'request_idempotent', 'newcomer_internal_note_denied', 'demo_reset'}
    run(scenario())


def test_unreachable_gateway_is_a_clean_503_for_the_desks():
    async def down(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError('down')

    async def mi():
        return 'jeton'

    transport = McpItsmTransport(McpItsmClient(RESOURCE, MASTER, mi, transport=httpx.MockTransport(down)))

    async def scenario():
        async with httpx.AsyncClient(base_url=URL, transport=transport) as http:
            assert (await http.get('/api/me', headers={'X-User-Object-Id': ALAN.object_id})).status_code == 503
            assert (await http.get('/api/me')).status_code == 401
            assert (await http.delete('/api/tickets', headers={'X-User-Object-Id': ALAN.object_id})).status_code == 404
    run(scenario())


class FakeBlob:
    """Service Blob minimal : ETag, If-Match, If-None-Match, jeton Bearer obligatoire."""

    def __init__(self):
        self.blobs: dict[str, tuple[str, bytes]] = {}
        self.seq = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers['Authorization'] == 'Bearer jeton-stockage' and request.headers['x-ms-version']
        name = request.url.path
        current = self.blobs.get(name)
        if request.method in ('GET', 'HEAD'):
            return httpx.Response(404) if current is None else httpx.Response(200, content=current[1],
                                                                             headers={'ETag': current[0]})
        if request.method == 'DELETE':
            return httpx.Response(404) if self.blobs.pop(name, None) is None else httpx.Response(202)
        if request.headers.get('If-None-Match') == '*' and current is not None:
            return httpx.Response(409)
        if 'If-Match' in request.headers and (current is None or current[0] != request.headers['If-Match']):
            return httpx.Response(412)
        self.seq += 1
        self.blobs[name] = (f'"0x{self.seq}"', request.content)
        return httpx.Response(201)


def test_blob_backend_uses_etags_and_managed_identity_tokens():
    async def storage_token():
        return 'jeton-stockage'

    service = FakeBlob()
    backend = BlobCaseBackend('https://compte.blob.core.windows.net', 'itsm-mock', storage_token,
                              transport=httpx.MockTransport(service))

    async def scenario():
        async with backend.transaction() as (value, save):
            assert value is None
            await save({'record': 1})
        async with backend.transaction() as (value, save):
            async with backend.transaction() as (_, concurrent):
                await concurrent({'record': 2})
            with pytest.raises(CaseConflict):
                await save({'record': 3})
        async with backend.transaction() as (value, _):
            assert value == {'record': 2}
        assert await backend.set_if_absent('bridge-once:x:follow:k', {'at': 1})
        assert not await backend.set_if_absent('bridge-once:x:follow:k', {'at': 2})
        assert await backend.ping()
        assert await backend.reset() and not await backend.reset()
    run(scenario())
    with pytest.raises(ValueError):
        BlobCaseBackend('http://compte.blob.core.windows.net', 'itsm-mock', storage_token)


def test_unknown_collaborator_alias_is_not_a_role():
    itsm = MockItsmAdapter(MemoryCaseBackend(), ALIASES)
    assert itsm.role(ALAN.object_id) == 'support' and itsm.role(INES.object_id) == 'hr'
    assert itsm.role(CAMILLE.object_id) == 'collaborator' and itsm.role(STRANGER) is None
    assert itsm.role(COLLABORATOR_ID) is None  # Compte fictif sans alias : jamais un appelant.


def test_host_selects_the_gateway_transport_from_the_environment(monkeypatch):
    from agent.hosting.server import itsm_transport, pilot_profiles
    from agent.itsm_mcp import itsm_mode

    monkeypatch.delenv('EMBEDDED_MOCK_API', raising=False)
    monkeypatch.setenv('ITSM_MCP_URL', RESOURCE)
    monkeypatch.setenv('ITSM_MCP_SCOPE', f'api://{APP}/.default')
    monkeypatch.setenv('MOCK_USER_ALIASES', ALIASES)
    assert itsm_mode() == 'mcp'
    assert pilot_profiles(Settings(expected_tenant_id=PROFILES.tenant)) == PROFILES
    transport, pilot = itsm_transport(PROFILES, MASTER.hex())
    assert isinstance(transport, McpItsmTransport) and isinstance(pilot, McpPilot)
    with pytest.raises(ValueError):
        itsm_transport(PROFILES, '')
    monkeypatch.setenv('ITSM_MODE', 'embedded')
    with pytest.raises(ValueError):
        pilot_profiles(Settings(expected_tenant_id=PROFILES.tenant))
    monkeypatch.setenv('ITSM_MODE', 'autre')
    with pytest.raises(ValueError):
        itsm_mode()


class FakeCosmos:
    """API NoSQL minimale : création (409 si présent), remplacement conditionnel (412), jeton Entra obligatoire."""

    def __init__(self):
        self.docs: dict[str, dict] = {}
        self.seq = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers['Authorization'].startswith('type%3Daad%26ver%3D1.0%26sig%3Djeton')
        key = json.loads(request.headers['x-ms-documentdb-partitionkey'])[0]
        current = self.docs.get(key)
        if request.method == 'GET':
            return httpx.Response(404) if current is None else httpx.Response(200, json=current)
        if request.method == 'DELETE':
            return httpx.Response(404) if self.docs.pop(key, None) is None else httpx.Response(204)
        body = json.loads(request.content)
        assert body['id'] == body['pk'] == key
        if request.method == 'POST' and current is not None:
            return httpx.Response(409)
        if request.method == 'PUT' and (current is None or current['_etag'] != request.headers.get('If-Match')):
            return httpx.Response(412)
        self.seq += 1
        self.docs[key] = {**body, '_etag': f'"{self.seq}"'}
        return httpx.Response(201 if request.method == 'POST' else 200, json=self.docs[key])


def test_cosmos_backend_uses_etags_and_entra_tokens():
    from onboarding_mcp.case_store import CosmosCaseBackend

    async def cosmos_token():
        return 'jeton-cosmos'

    backend = CosmosCaseBackend('https://compte.documents.azure.com:443/', 'onboarding', 'itsm-mock', cosmos_token,
                                transport=httpx.MockTransport(FakeCosmos()))

    async def scenario():
        async with backend.transaction() as (value, save):
            assert value is None
            await save({'record': 1})
        async with backend.transaction() as (value, save):
            async with backend.transaction() as (_, concurrent):
                await concurrent({'record': 2})
            with pytest.raises(CaseConflict):
                await save({'record': 3})
        async with backend.transaction() as (value, _):
            assert value == {'record': 2}
        assert await backend.set_if_absent('bridge-once:x:follow:k', {'at': 1})
        assert not await backend.set_if_absent('bridge-once:x:follow:k', {'at': 2})
        assert await backend.ping()
        assert await backend.reset() and not await backend.reset()
    run(scenario())
