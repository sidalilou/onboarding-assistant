"""Canal Microsoft 365 Copilot : serveur MCP (MCP app) → pont signé → agent hébergé, mêmes données que Teams."""
from __future__ import annotations

import json
import time

import httpx
import pytest
from starlette.testclient import TestClient

from agent.copilot_bridge import BridgeError, CopilotBridge, sign as agent_sign
from agent.hr_desk import HR_ACTION, HR_DEMO
from mock_api.pilot_case import TICKET_ID
from mock_api.store import Store
from onboarding_mcp.auth import EntraTokenVerifier
from onboarding_mcp.bridge import AgentBridge, sign as mcp_sign
from onboarding_mcp.copilot import WIDGET_MIME, WIDGET_URI
from onboarding_mcp.server import build_server, widget_origin
from test_hr_pilot import ALAN, CAMILLE, INES, PROFILES, URL, pilot, settle
from test_mcp_server import APP, BASE, KEY as RSA_KEY, RESOURCE, TENANT as MCP_TENANT, token
from test_technician_pilot import ticked
from testkit import action_data, run

KEY = bytes(range(32))
INVOKE = 'https://agent.example.test/invocations'
MCP_URL = 'https://onboarding-mcp.example.test/mcp'


def signed(oid, op, args=None, ts=None, key=KEY):
    args, ts = args or {}, ts or int(time.time())
    return {'task': 'copilot_bridge', 'oid': oid, 'op': op, 'args': args, 'ts': ts,
            'sig': agent_sign(key, oid, op, args, ts)}


def bridge_for(p):
    return CopilotBridge(PROFILES, URL, p.transport, p.cards, KEY, technician=p.tech, hr=p.hr, send=p.send)


def test_signature_is_shared_and_only_pilot_accounts_signed_recently_get_through():
    args = {'ticketId': TICKET_ID, 'message': 'é ✓'}
    assert agent_sign(KEY, ALAN.object_id, 'follow', args, 5) == mcp_sign(KEY, ALAN.object_id, 'follow', args, 5)
    bridge = bridge_for(pilot())
    assert bridge.verify(signed(INES.object_id, 'dashboard'))[0] == INES.object_id
    forged = {**signed(INES.object_id, 'dashboard'), 'oid': ALAN.object_id}
    for body, code in ((forged, 'bad_signature'), (signed(ALAN.object_id, 'dashboard', ts=int(time.time()) - 900), 'expired'),
                       (signed(ALAN.object_id, 'dashboard', key=bytes(32)), 'bad_signature'),
                       (signed('bbbbbbbb-0000-4000-8000-000000000009', 'dashboard'), 'not_in_pilot'),
                       (signed(ALAN.object_id, 'reset'), 'invalid_request')):
        with pytest.raises(BridgeError) as caught:
            bridge.verify(body)
        assert caught.value.code == code


def test_each_profile_gets_its_own_dashboard_and_actions_notify_teams():
    async def scenario():
        p = pilot()
        bridge = bridge_for(p)
        declare = await p.hr.turn(INES, action_data((await p.hr.turn(INES, None, 'bonjour')).cards, HR_DEMO))
        await p.hr.turn(INES, action_data(declare.cards, HR_ACTION))
        await settle(p)
        p.inbox[ALAN.object_id].clear()
        hr = await bridge.handle(signed(INES.object_id, 'dashboard'))
        assert hr['profile'] == 'hr' and hr['requests'] == [] and hr['can'] == {'follow': True, 'delay': False,
                                                                               'request': False}
        camille = next(a for a in hr['arrivals'] if a['id'] == TICKET_ID)
        assert camille['name'] == 'Camille' and [m['key'] for m in camille['milestones']][:2] == ['declared', 'account']
        support = await bridge.handle(signed(ALAN.object_id, 'dashboard'))
        assert support['profile'] == 'support' and support['delayReasons'] and support['requests']
        mine = await bridge.handle(signed(CAMILLE.object_id, 'dashboard'))
        assert mine['profile'] == 'collaborator' and [a['id'] for a in mine['arrivals']] == [TICKET_ID]
        assert {c['code'] for c in mine['categories']} == {'WORKSTATION', 'HARDWARE', 'QUESTION'}
        # RH → relance : tracée, technicien notifié dans Teams, rejouée sans doublon.
        follow = {'ticketId': TICKET_ID, 'message': 'Point sur le compte ?', 'key': 'relance-0001'}
        assert (await bridge.handle(signed(INES.object_id, 'follow', follow)))['technicianNotified']
        assert (await bridge.handle(signed(INES.object_id, 'follow', follow)))['status'] == 'deja_envoyee'
        assert len(p.inbox[ALAN.object_id]) == 1 and 'Relance RH' in p.inbox[ALAN.object_id][0].text
        with pytest.raises(BridgeError):
            await bridge.handle(signed(CAMILLE.object_id, 'follow', {**follow, 'key': 'relance-0002'}))
        # Support → retard : les RH sont alertées avec la frise.
        delay = {'ticketId': TICKET_ID, 'reason': 'stock', 'note': 'livraison jeudi', 'key': 'retard-0001'}
        with pytest.raises(BridgeError):
            await bridge.handle(signed(INES.object_id, 'delay', delay))
        result = await bridge.handle(signed(ALAN.object_id, 'delay', delay))
        assert result['step'] == 'Création du compte' and result['hrNotified']
        assert 'Retard signalé par le technicien' in p.inbox[INES.object_id][-1].text
        board = await bridge.handle(signed(INES.object_id, 'dashboard'))
        assert next(a for a in board['arrivals'] if a['id'] == TICKET_ID)['late']
        # Nouvel arrivant → demande : référence après création, technicien prévenu, double clic sans doublon.
        req = {'category': 'WORKSTATION', 'title': 'Outlook ne s’ouvre pas', 'description': 'Erreur au démarrage.',
               'key': 'demande-0001'}
        created = await bridge.handle(signed(CAMILLE.object_id, 'create_request', req))
        again = await bridge.handle(signed(CAMILLE.object_id, 'create_request', req))
        assert created['status'] == 'creee' and again == {**created, 'status': 'deja_creee'}
        assert 'Nouvelle demande ' + created['reference'] + ' de Camille' in p.inbox[ALAN.object_id][-1].text
        # Le même dossier, modifié côté Teams, est vu tel quel depuis Copilot.
        screen = await p.tech.turn(ALAN, {'action': 'pilot_technician_dossier', 'ticketId': TICKET_ID})
        await p.tech.turn(ALAN, ticked(screen.cards))
        await settle(p)
        assert (await bridge.handle(signed(CAMILLE.object_id, 'dashboard')))['arrivals'][0]['done'] == 1
    run(scenario())


@pytest.fixture
def copilot():
    """Serveur MCP en mode Copilot, relié au pont réel de l'agent par un transport en mémoire."""
    p = pilot()
    bridge = bridge_for(p)
    calls = []

    async def invoke(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        assert request.headers['Authorization'] == 'Bearer jeton-mi'
        try:
            return httpx.Response(200, json={'result': await bridge.handle(body)})
        except BridgeError as exc:
            return httpx.Response(exc.status, json={'error': exc.code, 'message': exc.message})

    async def mi_token():
        return 'jeton-mi'

    agent = AgentBridge(INVOKE, KEY, mi_token, transport=httpx.MockTransport(invoke))
    verifier = EntraTokenVerifier(MCP_TENANT, APP, key_resolver=lambda _: RSA_KEY.public_key())
    app = build_server(Store.seeded(), verifier, tenant_id=MCP_TENANT, app_id=APP, resource_url=RESOURCE,
                       bridge=agent).streamable_http_app()
    with TestClient(app, base_url=BASE) as client:
        yield client, p, calls


def rpc(client, method, params, oid):
    response = client.post('/mcp', json={'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params},
                           headers={'Accept': 'application/json, text/event-stream', 'Authorization': f'Bearer {token(oid)}'})
    assert response.status_code == 200, response.text
    return response.json()['result']


def test_copilot_mcp_app_renders_the_shared_dashboard_and_confirms_before_writing(copilot):
    client, p, calls = copilot
    tools = {t['name']: t for t in rpc(client, 'tools/list', {}, INES.object_id)['tools']}
    assert set(tools) == {'tableau_onboarding', 'relancer_support', 'signaler_retard', 'creer_demande'}
    assert tools['tableau_onboarding']['_meta']['ui']['resourceUri'] == WIDGET_URI
    widget = rpc(client, 'resources/read', {'uri': WIDGET_URI}, INES.object_id)['contents'][0]
    assert widget['mimeType'] == WIDGET_MIME and 'ui/initialize' in widget['text'] and 'innerHTML' not in widget['text']
    board = rpc(client, 'tools/call', {'name': 'tableau_onboarding', 'arguments': {}}, INES.object_id)
    assert board['structuredContent']['profile'] == 'hr' and 'Espace RH' in board['content'][0]['text']
    assert calls[-1]['oid'] == INES.object_id  # L'OID vient du jeton, jamais d'un argument.
    run(p.hr.turn(INES, action_data(run(p.hr.turn(INES, {'action': HR_DEMO})).cards, HR_ACTION)))
    draft = rpc(client, 'tools/call', {'name': 'relancer_support', 'arguments': {
        'dossier': 'POC-0001', 'message': 'Où en est le compte ?'}}, INES.object_id)
    assert draft['structuredContent']['statut'] == 'brouillon' and not p.inbox[ALAN.object_id][1:]
    before = len(p.inbox[ALAN.object_id])
    sent = rpc(client, 'tools/call', {'name': 'relancer_support', 'arguments': {
        'dossier': 'POC-0001', 'message': 'Où en est le compte ?', 'confirme': True}}, INES.object_id)
    assert sent['structuredContent']['status'] == 'envoyee'
    run(settle(p))
    assert len(p.inbox[ALAN.object_id]) == before + 1
    for name, args, who in (('signaler_retard', {'dossier': 'POC-0001', 'motif': 'stock'}, INES),
                            ('relancer_support', {'dossier': 'POC-0001', 'message': 'Où en est-on ?'}, CAMILLE)):
        refused = rpc(client, 'tools/call', {'name': name, 'arguments': args}, who.object_id)
        assert refused['isError'] and 'réservé' in refused['content'][0]['text']  # Dès le brouillon.


def test_declarative_agent_package_matches_the_served_tools(tmp_path):
    import sys
    import zipfile
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
    from package_copilot_agent import build

    target = tmp_path / 'agent.zip'
    build(target, app_id='00000000-0000-4000-8000-000000000010', oauth_reference_id='ref-123',
          sharepoint_url='https://contoso.sharepoint.com/sites/kb', version='1.0.1', mcp_url=MCP_URL)
    with zipfile.ZipFile(target) as package:
        names = set(package.namelist())
        texts = {n: package.read(n).decode() for n in names if not n.endswith('.png')}
    assert names >= {'manifest.json', 'declarativeAgent.json', 'ai-plugin.json', 'mcp-tools.json', 'instruction.txt'}
    assert not any('${{' in t for t in texts.values())
    plugin = json.loads(texts['ai-plugin.json'])
    assert plugin['runtimes'][0]['auth'] == {'type': 'OAuthPluginVault', 'reference_id': 'ref-123'}
    tools = {t['name']: t for t in json.loads(texts['mcp-tools.json'])['tools']}
    assert tools['tableau_onboarding']['_meta']['ui']['resourceUri'] == WIDGET_URI
    assert json.loads(texts['manifest.json'])['version'] == '1.0.1'
    with pytest.raises(ValueError):
        build(target, app_id='00000000-0000-4000-8000-000000000010', oauth_reference_id='ref',
              sharepoint_url='https://evil.example.com/sites/kb', version='1.0.1', mcp_url=MCP_URL)


def test_widget_origin_is_the_copilot_renderer_host():
    origin = widget_origin('https://onboarding-mcp.example.test/mcp')
    assert origin.startswith('https://') and origin.endswith('.widget-renderer.usercontent.microsoft.com')
    assert len(origin.split('//')[1].split('.')[0]) == 64
