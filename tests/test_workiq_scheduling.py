"""Réunion de remise du PC avec Work IQ : créneaux, proposition, invitation unique après accord, politique refusée."""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from unittest.mock import AsyncMock

import httpx
import pytest

from agent.technician import ACTION, DOSSIER, INVITE, PLAN, PLAN_PICK, PLAN_SEND
from agent.calendar_flow import CalendarConsentRequired
from agent.workiq_scheduling import personal_calendar_writer
from agent.workiq_scheduling import (Availability, WorkIQConsentRequired, WorkIQPolicyDenied, WorkIQScheduler, WorkIQUnavailable,
                                     find_slots)
from agent.timeline import PARIS
from test_technician_pilot import ALAN, CAMILLE, CASE_PATH, StateService, answer_slot, instance, ticked
from testkit import action_data, run

ENDPOINT = 'https://acct.services.ai.azure.com/api/projects/proj/toolboxes/tb/mcp?api-version=v1'
UTC = timezone.utc


def test_find_slots_skips_busy_lunch_and_spreads_choices():
    busy = [(datetime(2026, 12, 1, 8, 0, tzinfo=UTC), datetime(2026, 12, 1, 9, 0, tzinfo=UTC))]  # 9h-10h Paris
    slots = find_slots([date(2026, 12, 1)], busy, count=3)
    starts = [s.astimezone(UTC).strftime('%H:%M') for s, _ in slots]
    assert starts[0] == '09:00'  # 10h00 Paris, juste après l'occupation
    assert all(not ('11:00' <= h < '12:30') for h in starts)  # pause 12h00-13h30 Paris exclue
    assert len(slots) == 3 and len(set(starts)) == 3


def mcp(handler):
    async def token():
        return 'jeton'

    def respond(request: httpx.Request) -> httpx.Response:
        call = json.loads(request.content)['params']
        assert request.headers['Authorization'] == 'Bearer jeton'
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': 1,
                                         'result': {'structuredContent': handler(call['name'], call['arguments'])}})

    return WorkIQScheduler(ENDPOINT, token, transport=httpx.MockTransport(respond))


def test_scheduler_reads_delegated_calendars_and_refuses_foreign_identity():
    def handler(name, args):
        assert name == 'workiq___fetch'
        me = {'id': ALAN.object_id, 'displayName': 'Alan', 'mail': 'alan@test'}
        event = {'start': {'dateTime': '2026-12-01T09:00:00.0000000', 'timeZone': 'UTC'},
                 'end': {'dateTime': '2026-12-01T10:00:00.0000000', 'timeZone': 'UTC'}, 'showAs': 'busy'}
        return {'results': [{'statusCode': 200, 'data': me}, {'statusCode': 200, 'data': {'value': [event]}},
                            {'statusCode': 200, 'data': {'id': CAMILLE.object_id, 'mail': 'camille@test'}},
                            {'statusCode': 403, 'data': None}]}

    start, end = datetime(2026, 12, 1, tzinfo=UTC), datetime(2026, 12, 2, tzinfo=UTC)
    found = run(mcp(handler).availability(ALAN.object_id, CAMILLE.object_id, start, end))
    assert found.guest_mail == 'camille@test' and len(found.busy) == 1 and not found.guest_calendar_read
    with pytest.raises(WorkIQUnavailable):
        run(mcp(handler).availability(CAMILLE.object_id, CAMILLE.object_id, start, end))


def test_scheduler_surfaces_tenant_policy_denial():
    scheduler = mcp(lambda name, args: {'statusCode': 400, 'data': None,
                                        'error': 'Access denied for POST /me/events. Path is not in the policy allowlist.'})
    start = datetime(2026, 12, 1, 9, tzinfo=UTC)
    with pytest.raises(WorkIQPolicyDenied):
        run(scheduler.invite(subject='s', html='h', start=start, end=start, attendee=('C', 'c@test'),
                             location='l', transaction_id='t'))


def test_scheduler_falls_back_to_oauth_toolbox_and_surfaces_consent_link():
    second = ENDPOINT.replace('/tb/', '/tb2/')
    link = 'https://logic-swedencentral-001.consent.azure-apihub.net/login?data=abc'
    seen = []

    async def token():
        return 'jeton'

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if '/tb/' in str(request.url):
            return httpx.Response(200, json={'jsonrpc': '2.0', 'id': 1, 'error': {'code': -32006, 'message': 'tool_user_error'}})
        message = 'tools/call failed {"errors":[{"error":{"code":"CONSENT_REQUIRED","message":"' + link + '"}}]}'
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': 1, 'error': {'code': -32006, 'message': message}})

    scheduler = WorkIQScheduler((ENDPOINT, second), token, transport=httpx.MockTransport(respond))
    with pytest.raises(WorkIQConsentRequired) as caught:
        run(scheduler.availability(ALAN.object_id, CAMILLE.object_id, datetime(2026, 12, 1, tzinfo=UTC),
                                   datetime(2026, 12, 2, tzinfo=UTC)))
    assert caught.value.url == link and len(seen) == 2


def test_calendar_server_finds_common_slots_and_creates_the_invitation():
    calendar = ENDPOINT.replace('/tb/', '/cal/')
    calls = []

    async def token():
        return 'jeton'

    def suggestion(hour, who='free'):
        return {'organizerAvailability': 'free', 'attendeeAvailability': [{'availability': who}],
                'meetingTimeSlot': {'start': {'dateTime': f'2026-12-01T{hour:02d}:00:00.0000000', 'timeZone': 'UTC'},
                                    'end': {'dateTime': f'2026-12-01T{hour:02d}:30:00.0000000', 'timeZone': 'UTC'}}}

    def respond(request: httpx.Request) -> httpx.Response:
        params = json.loads(request.content)['params']
        calls.append((params['name'], params['arguments']))
        text = lambda value: {'content': [{'type': 'text', 'text': value}, {'type': 'text', 'text': 'CorrelationId: x'}]}
        if params['name'] == 'workiq___fetch':
            result = {'structuredContent': {'results': [
                {'statusCode': 200, 'data': {'id': ALAN.object_id, 'mail': 'alan@test'}},
                {'statusCode': 200, 'data': {'value': []}},
                {'statusCode': 200, 'data': {'id': CAMILLE.object_id, 'mail': 'camille@test'}},
                {'statusCode': 403, 'data': None}]}}
        elif params['name'] == 'calendar___FindMeetingTimes':
            result = text('Meeting times found successfully.\n' + json.dumps({'meetingTimeSuggestions': [
                suggestion(8), suggestion(9, 'busy'), suggestion(13), suggestion(15)]}))
        else:
            result = text('Event created successfully.\n' + json.dumps({'id': 'evt', 'webLink': 'https://x'}))
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': 1, 'result': result})

    scheduler = WorkIQScheduler(ENDPOINT, token, transport=httpx.MockTransport(respond), calendar_endpoint=calendar)
    found = run(scheduler.availability(ALAN.object_id, CAMILLE.object_id, datetime(2026, 12, 1, tzinfo=UTC),
                                       datetime(2026, 12, 1, 23, tzinfo=UTC)))
    assert [s.hour for s, _ in found.suggested] == [8, 13, 15] and found.guest_calendar_read
    find = next(a for n, a in calls if n == 'calendar___FindMeetingTimes')
    assert find['attendeeEmails'] == ['camille@test'] and find['meetingDuration'] == 'PT30M'
    start = datetime(2026, 12, 1, 8, tzinfo=UTC)
    event = run(scheduler.invite(subject='Remise', html='<p>MFA</p>', start=start, end=start, attendee=('C', 'camille@test'),
                                 location='Accueil', transaction_id='t'))
    create = calls[-1][1]
    assert event['id'] == 'evt' and calls[-1][0] == 'calendar___CreateEvent'
    assert create['attendeeEmails'] == ['camille@test'] and create['isOnlineMeeting'] is False


def test_teams_path_falls_back_to_oauth_calendar_and_detects_bare_consent_url():
    """Dans Teams, le passthrough Entra échoue ; l'OAuth renvoie parfois le lien de consentement seul."""
    entra, oauth = ENDPOINT.replace('/tb/', '/cal/'), ENDPOINT.replace('/tb/', '/cal2/')
    link = 'https://logic-swedencentral-001.consent.azure-apihub.net/login?data=xyz'
    state = {'consented': False, 'creates': 0}

    async def token():
        return 'jeton'

    def respond(request: httpx.Request) -> httpx.Response:
        params = json.loads(request.content)['params']
        if '/cal/' in str(request.url):
            error = {'code': -32006, 'message': "Connection resolution failed for 'workiq-entra'. Bad request"}
        elif not state['consented']:
            error = {'code': -32006, 'message': link}
        else:
            state['creates'] += params['name'] == 'calendar___CreateEvent'
            return httpx.Response(200, json={'jsonrpc': '2.0', 'id': 1, 'result': {'content': [
                {'type': 'text', 'text': 'Event created successfully.\n{"id": "evt-9"}'}]}})
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': 1, 'error': error})

    scheduler = WorkIQScheduler(ENDPOINT, token, transport=httpx.MockTransport(respond),
                                calendar_endpoint=f'{entra},{oauth}')
    writer = personal_calendar_writer(scheduler, 'Remise du PC')
    with pytest.raises(CalendarConsentRequired) as caught:
        run(writer(start='2026-12-01T09:00:00+01:00', end='2026-12-01T09:30:00+01:00', transaction_id='t'))
    assert caught.value.url == link and state['creates'] == 0
    state['consented'] = True
    assert run(writer(start='2026-12-01T09:00:00+01:00', end='2026-12-01T09:30:00+01:00', transaction_id='t')) == 'evt-9'
    assert state['creates'] == 1 and scheduler.calendar_endpoint == oauth


class FakeScheduler:
    def __init__(self, denied=False):
        self.denied, self.invite_calls = denied, []

    async def availability(self, me, guest, start, end):
        assert (me, guest) == (ALAN.object_id, CAMILLE.object_id)
        return Availability('Alan', 'alan@test', 'Camille', 'camille@test',
                            sources=['votre agenda Outlook'])

    async def invite(self, **kwargs):
        self.invite_calls.append(kwargs)
        if self.denied:
            raise WorkIQPolicyDenied('policy')
        return {'id': 'evt-1', 'webLink': 'https://outlook.office.com/calendar/item/evt-1'}


async def pc_ready(a):
    """Dossier déclaré (repli sans RH), compte automatique, matériel et logiciels préparés."""
    screen = await a.desk.turn(ALAN, {'action': DOSSIER})
    if '0/5' not in screen.text:
        screen = await a.desk.turn(ALAN, action_data(screen.cards, ACTION))  # Déclaration (repli sans RH).
    screen = await a.desk.turn(ALAN, action_data(screen.cards, ACTION))  # Automatisation du compte (J-7).
    for _ in range(2):
        screen = await a.desk.turn(ALAN, ticked(screen.cards))
    return screen


def test_handover_is_proposed_then_invited_only_after_the_newcomer_accepts():
    async def scenario():
        a = instance(StateService())
        await a.desk.turn(ALAN, action_data((await a.desk.turn(ALAN)).cards, ACTION))
        a.desk.scheduler, a.desk.on_change = FakeScheduler(), AsyncMock()
        early = await a.desk.turn(ALAN, {'action': PLAN})
        assert 'pas encore prêt' in early.text and not a.desk.scheduler.invite_calls
        await pc_ready(a)
        await a.desk.drain()
        a.desk.on_change.reset_mock()
        offer = await a.desk.turn(ALAN, None, 'planifie la remise du PC de Camille')
        assert 'Work IQ' in json.dumps(offer.cards, ensure_ascii=False)
        preview = await a.desk.turn(ALAN, action_data(offer.cards, PLAN_PICK))
        body = json.dumps(preview.cards, ensure_ascii=False)
        assert 'Pièce d’identité' in body and 'camille@test' in body and 'Envoyer la proposition' in body
        send = action_data(preview.cards, PLAN_SEND)
        proposed = await a.desk.turn(ALAN, send)
        await a.desk.drain()
        # Proposition seulement : aucun événement d'agenda, Camille est prévenue dans Teams (on_change).
        assert 'Proposition envoyée' in proposed.text and not a.desk.scheduler.invite_calls
        assert a.desk.on_change.await_count == 1
        async with httpx.AsyncClient(base_url='http://127.0.0.1:8080', transport=a.transport,
                                     headers={'X-User-Object-Id': ALAN.object_id}) as http:
            onboarding = (await http.get(CASE_PATH)).json()['onboarding']
        assert onboarding['handoverStatus'] == 'proposed'
        start = datetime.fromisoformat(onboarding['handoverStartAt'].replace('Z', '+00:00'))
        invite = {'action': INVITE, 'start': start.astimezone(PARIS).isoformat()}
        refused = await a.desk.turn(ALAN, invite)
        assert 'aucune invitation' in refused.text and not a.desk.scheduler.invite_calls
        replay = await a.desk.turn(ALAN, send)
        assert 'Rien n’a été envoyé' in replay.text
        await answer_slot(a)
        screen = await a.desk.turn(ALAN, {'action': DOSSIER})
        done = await a.desk.turn(ALAN, action_data(screen.cards, INVITE))
        call, = a.desk.scheduler.invite_calls
        assert 'Invitation envoyée' in done.text and call['attendee'] == ('Camille', 'camille@test')
        assert 'POC-' in call['subject'] and 'MFA' in call['html'] and 'accepté' in call['html']
        assert call['start'] == start
        again = await a.desk.turn(ALAN, action_data(screen.cards, INVITE))
        assert 'déjà été envoyée' in again.text and len(a.desk.scheduler.invite_calls) == 1
        assert 'refusé' in (await a.desk.turn(CAMILLE, {'action': PLAN})).text
    run(scenario())


def test_policy_denial_falls_back_to_prefilled_outlook_invitation():
    async def scenario():
        a = instance(StateService())
        a.desk.scheduler = FakeScheduler(denied=True)
        await pc_ready(a)
        offer = await a.desk.turn(ALAN, {'action': PLAN})
        preview = await a.desk.turn(ALAN, action_data(offer.cards, PLAN_PICK))
        await a.desk.turn(ALAN, action_data(preview.cards, PLAN_SEND))
        await answer_slot(a)
        screen = await a.desk.turn(ALAN, {'action': DOSSIER})
        done = await a.desk.turn(ALAN, action_data(screen.cards, INVITE))
        links = [x['url'] for c in done.cards for x in c['actions'] if x['type'] == 'Action.OpenUrl']
        assert 'politique Work IQ' in json.dumps(done.cards, ensure_ascii=False)
        assert links and links[0].startswith('https://outlook.office.com/calendar/deeplink/compose?')
        assert 'camille%40test' in links[0]
    run(scenario())
