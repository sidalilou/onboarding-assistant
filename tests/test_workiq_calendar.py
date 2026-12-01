"""Contrat hors ligne du transport optionnel ; aucun appel à un agenda."""

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from agent.calendar_flow import CalendarUnavailableBeforeWrite, SUBJECT
from agent.hosting.workiq_calendar import workiq_writer
from agent.identity import UserIdentity
from testkit import run


USER = UserIdentity('11111111-1111-4111-8111-111111111111', tenant_id='aaaaaaaa-0000-4000-8000-000000000001')
ARGS = dict(start='2030-12-01T10:30:00+01:00', end='2030-12-01T11:00:00+01:00', transaction_id='test-tx')


def response(data):
    return NS(structuredContent=data, isError=False)


def fake(oid=USER.object_id, approval='never', created=None):
    tools = [NS(name='workiq___fetch', meta={'tool_configuration': {'require_approval': approval}}),
             NS(name='workiq___create_entity')]
    profile = response({'results': [{'statusCode': 200, 'data': {'id': oid}}]})
    session = NS(list_tools=AsyncMock(return_value=NS(tools=tools)), call_tool=AsyncMock(side_effect=[profile, created]))

    @asynccontextmanager
    async def opened():
        yield session

    return workiq_writer(USER, opened), session


def test_writes_only_own_calendar_with_fixed_subject_and_verified_id():
    writer, session = fake(created=response({'statusCode': 201, 'data': {'id': 'event-1'}}))
    assert run(writer(**ARGS)) == 'event-1'
    read, write = session.call_tool.await_args_list
    assert read.args == ('workiq___fetch', {'entityUrls': ['/me?$select=id']})
    name, args = write.args
    assert name == 'workiq___create_entity' and args['parentUrl'] == '/me/events'
    body = json.loads(args['jsonBody'])
    assert body == {'subject': SUBJECT, 'attendees': [], 'showAs': 'busy', 'transactionId': 'test-tx',
                    'start': {'dateTime': '2030-12-01T09:30:00', 'timeZone': 'UTC'},
                    'end': {'dateTime': '2030-12-01T10:00:00', 'timeZone': 'UTC'}}


@pytest.mark.parametrize('oid,approval,calls', [('another-id', 'never', 1), (USER.object_id, 'always', 0)])
def test_mismatched_profile_or_unapproved_read_aborts_before_write(oid, approval, calls):
    writer, session = fake(oid, approval)
    with pytest.raises(CalendarUnavailableBeforeWrite):
        run(writer(**ARGS))
    assert session.call_tool.await_count == calls


@pytest.mark.parametrize('created', [TimeoutError(), response({'statusCode': 201, 'data': {}}),
                                     response({'statusCode': 403, 'data': {'id': 'error'}})])
def test_unverified_mutation_is_not_safe_to_retry(created):
    writer, session = fake(created=created)
    with pytest.raises(RuntimeError):
        run(writer(**ARGS))
    assert session.call_tool.await_count == 2
