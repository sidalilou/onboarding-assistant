"""Stabilité : reprise bornée des appels ITSM, toolbox passthrough écartée sans bruit, attributs de journal sûrs."""
from __future__ import annotations

import json
import logging

import httpx
import pytest

from agent import itsm_mcp, workiq_scheduling
from agent.itsm_mcp import ItsmUnavailable, McpItsmClient
from agent.telemetry import SafeAttributes
from agent.workiq_scheduling import WorkIQScheduler
from testkit import run

OID = 'bbbbbbbb-0000-4000-8000-000000000001'
OK = {'jsonrpc': '2.0', 'id': 1, 'result': {'structuredContent': {'status': 200, 'body': {'ok': True}}}}


def client(handler):
    async def token():
        return 'jeton'
    return McpItsmClient('https://mcp.example/mcp', b'k' * 32, token, transport=httpx.MockTransport(handler))


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(itsm_mcp, 'BACKOFF', (0, 0))


def test_reads_are_retried_after_a_connection_error_with_a_fresh_signature():
    headers = []

    def handler(request):
        headers.append(request.headers[itsm_mcp.HEADER])
        if len(headers) == 1:
            raise httpx.ConnectTimeout('lent')
        return httpx.Response(200, json=OK)

    assert run(client(handler).call(OID, 'itsm_list_tickets', {}))['status'] == 200
    assert len(headers) == 2 and headers[0] != headers[1]


def test_writes_are_not_retried_once_sent_but_bounded_reads_give_up():
    calls = []

    def timeout(request):
        calls.append(json.loads(request.content)['params']['name'])
        raise httpx.ReadTimeout('aucune réponse')

    with pytest.raises(ItsmUnavailable):
        run(client(timeout).call(OID, 'itsm_create_onboarding', {}))
    assert calls == ['itsm_create_onboarding']
    calls.clear()
    with pytest.raises(ItsmUnavailable):
        run(client(timeout).call(OID, 'itsm_ticket', {}))
    assert len(calls) == itsm_mcp.RETRIES


def test_passthrough_toolbox_failure_is_skipped_quietly(caplog, monkeypatch):
    monkeypatch.setattr(workiq_scheduling, '_SKIPPED', {})
    entra = 'https://a.services.ai.azure.com/api/projects/p/toolboxes/entra/mcp?api-version=v1'
    oauth = 'https://a.services.ai.azure.com/api/projects/p/toolboxes/oauth/mcp?api-version=v1'
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if 'entra' in str(request.url):
            return httpx.Response(200, json={'error': {'message': "Connection resolution failed for '/x'. Request: "
                                                                 'POST obotoken/v1.0/getuseraccesstoken 400'}})
        return httpx.Response(200, json={'result': {'structuredContent': {'answer': 'Réponse'}}})

    async def token():
        return 't'

    scheduler = WorkIQScheduler((entra, oauth), token, transport=httpx.MockTransport(handler))
    caplog.set_level(logging.INFO)
    assert run(scheduler.ask('Procédure ?')) == 'Réponse'
    assert 'toolbox_error' not in caplog.text
    seen.clear()
    fresh = WorkIQScheduler((entra, oauth), token, transport=httpx.MockTransport(handler))
    assert run(fresh.ask('Encore ?')) == 'Réponse' and seen == [oauth]


def test_log_records_never_carry_a_class_as_attribute():
    record = logging.LogRecord('x', logging.INFO, __file__, 1, 'm', (), None)
    record.category = DeprecationWarning
    SafeAttributes().filter(record)
    assert record.category == 'DeprecationWarning'
