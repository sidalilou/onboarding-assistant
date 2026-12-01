"""Recherche Work IQ (SharePoint, fichiers, messages) dans les espaces technicien et RH."""
from __future__ import annotations

import json
from unittest.mock import AsyncMock

import httpx

from agent.hr_desk import HRDesk
from agent.workiq_scheduling import WorkIQConsentRequired, WorkIQScheduler
from agent.workiq_search import answer_card, is_search, sources
from test_hr_pilot import INES, pilot
from test_technician_pilot import ALAN
from testkit import action_data, run

ENDPOINT = 'https://acct.services.ai.azure.com/api/projects/proj/toolboxes/tb/mcp?api-version=v1'
DOC = ('https://tenant.sharepoint.com/sites/kb/_layouts/15/Doc.aspx?sourcedoc=%7BA%7D&file=authentification-mfa.docx'
       '&action=default')
ANSWER = (f'### Procédure MFA\n\n1. **Contactez le support** pour un nouveau téléphone. [1]({DOC}#x)\n'
          f'2. Ne transmettez jamais un code. [1]({DOC}#y)\n\n- [authentification-mfa.docx]({DOC})')


def test_ask_falls_back_to_oauth_toolbox_and_reads_the_structured_answer():
    second = ENDPOINT.replace('/tb/', '/tb2/')
    calls = []

    async def token():
        return 'jeton'

    def respond(request: httpx.Request) -> httpx.Response:
        call = json.loads(request.content)['params']
        calls.append((str(request.url), call['name'], call['arguments']))
        if '/tb/' in str(request.url):
            message = "Connection resolution failed for '/connections/workiq-entra'. Bad request"
            return httpx.Response(200, json={'jsonrpc': '2.0', 'id': 1, 'error': {'code': -32006, 'message': message}})
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': 1, 'result': {
            'content': [{'type': 'text', 'text': ANSWER}], 'structuredContent': {'answer': ANSWER}}})

    scheduler = WorkIQScheduler((ENDPOINT, second), token, transport=httpx.MockTransport(respond))
    assert run(scheduler.ask('procédure MFA ?')) == ANSWER
    assert [c[1] for c in calls] == ['workiq___ask', 'workiq___ask'] and calls[1][2]['timeZone'] == 'Europe/Paris'
    run(scheduler.ask('encore'))
    assert '/tb2/' in calls[-1][0] and len(calls) == 3  # La toolbox qui a répondu est réessayée en premier.


def test_answer_card_lists_each_cited_document_once_with_readable_names():
    assert sources(ANSWER) == [('authentification-mfa.docx', f'{DOC}#x')]
    card = json.dumps(answer_card('procédure MFA ?', ANSWER, 'Espace RH', []), ensure_ascii=False)
    assert '**Procédure MFA**' in card and '###' not in card and '[[1]](' in card and 'avec vos droits' in card


def test_technician_and_hr_questions_go_to_work_iq_with_consent_then_retry():
    async def scenario():
        p = pilot()
        link = 'https://logic-swedencentral-001.consent.azure-apihub.net/login?data=abc'
        for desk, who in ((p.tech, ALAN), (p.hr, INES)):
            desk.scheduler = AsyncMock()
            desk.scheduler.ask = AsyncMock(side_effect=[WorkIQConsentRequired(link), ANSWER])
            desk.progress = AsyncMock()
            question = 'Où trouver la procédure MFA sur SharePoint ?'
            consent = await desk.turn(who, None, question)
            actions = consent.cards[0]['actions']
            assert actions[0] == {'type': 'Action.OpenUrl', 'title': 'Autoriser Work IQ', 'url': link}
            retry = action_data(consent.cards, desk.SEARCH)
            answered = await desk.turn(who, retry)
            body = json.dumps(answered.cards, ensure_ascii=False)
            assert 'Recherche Work IQ' in body and 'authentification-mfa.docx' in body and desk.SPACE in body
            assert desk.scheduler.ask.await_args_list[1].args == (question,) and desk.progress.await_count == 2
        # Les commandes des espaces restent prioritaires : « bonjour » et le suivi de dossier n'appellent pas Work IQ.
        p.hr.scheduler.ask.reset_mock()
        assert 'Espace RH' in json.dumps((await p.hr.turn(INES, None, 'bonjour')).cards, ensure_ascii=False)
        await p.hr.turn(INES, None, 'où en est le dossier de Camille ?')
        p.hr.scheduler.ask.assert_not_awaited()
        assert isinstance(p.hr, HRDesk) and is_search('cherche le modèle de lettre d’accueil')
    run(scenario())


def test_search_without_toolbox_says_so():
    async def scenario():
        p = pilot()
        reply = await p.tech.turn(ALAN, None, 'Quelle est la procédure VPN ?')
        assert 'pas configurée' in reply.text
    run(scenario())
