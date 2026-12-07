"""Orchestration agentique RH ↔ technicien : Harness Agent avec un modèle simulé (aucun réseau).

Le modèle simulé joue un script d'appels d'outils ; tout le reste est réel : Agent Framework (boucle d'outils,
approbations, skills), outils filtrés par rôle, cartes d'approbation et bouchon du ticketing.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import date, timedelta

import httpx
import pytest

pytest.importorskip('agent_framework')

from agent_framework import (BaseChatClient, ChatMiddlewareLayer, ChatResponse, Content,  # noqa: E402
                             FunctionInvocationLayer, Message)

from agent.agentic.approvals import CANCEL, CONFIRM  # noqa: E402
from agent.agentic.catalog import DOMAIN, PROFILES, profile_for, stock_check, upn_for  # noqa: E402
from agent.agentic.harness import DeskAgent, history_key  # noqa: E402
from agent.agentic.portfolio import Portfolio  # noqa: E402
from agent.agentic.tools import READ_TOOLS, WRITE_TOOLS  # noqa: E402
from test_hr_pilot import ALAN, INES, URL, pilot, settle  # noqa: E402
from testkit import run  # noqa: E402

TODAY = date.today()
D1, D2 = (TODAY + timedelta(days=20)).isoformat(), (TODAY + timedelta(days=27)).isoformat()


class ScriptedModel(FunctionInvocationLayer, ChatMiddlewareLayer, BaseChatClient):
    """Modèle simulé : chaque appel renvoie l'étape suivante (texte, ou liste d'appels d'outils)."""

    def __init__(self, *steps):
        super().__init__()
        self.steps, self.tools_seen, self.results = list(steps), [], []

    async def _inner_get_response(self, *, messages, stream, options, **kwargs):
        self.tools_seen.append(sorted(getattr(t, 'name', '') for t in options.get('tools') or []))
        self.results += [c.result for m in messages for c in m.contents if c.type == 'function_result']
        step = self.steps.pop(0) if self.steps else 'Terminé.'
        if isinstance(step, str):
            return ChatResponse(messages=[Message(role='assistant', contents=[step])])
        calls = [Content.from_function_call(call_id=f'call-{len(self.results)}-{i}', name=name,
                                            arguments=json.dumps(args)) for i, (name, args) in enumerate(step)]
        return ChatResponse(messages=[Message(role='assistant', contents=calls)])


class FakeScheduler:
    def __init__(self):
        self.mails, self.events = [], []

    async def send_mail(self, *, to, subject, html, draft_only=False):
        self.mails.append({'to': to, 'subject': subject, 'html': html})
        return 'sent'

    async def create_event(self, **kwargs):
        self.events.append(kwargs)
        return {'id': 'evt-1'}

    async def ask(self, question):
        return 'Réponse Work IQ [Procédure RH](https://contoso.example/rh.docx)'


def agentic(model, scheduler=None):
    p = pilot()
    agent = DeskAgent(lambda: model, p.cards)
    p.hr.agent = p.tech.agent = agent
    p.hr.scheduler = p.tech.scheduler = scheduler
    return p


def confirm(desk, identity, reply, **inputs):
    data = next(a['data'] for c in reply.cards for a in c['actions'] if a['data'].get('action') == CONFIRM)
    return run(desk.turn(identity, {**data, **inputs}))


async def onboarding(p):
    async with httpx.AsyncClient(base_url=URL, transport=p.transport, headers={'X-User-Object-Id': ALAN.object_id}) as h:
        # Le dossier figé du premier jalon (POC-10) n'entre jamais dans le portefeuille agentique.
        return await Portfolio(h, True).details()


def batch(*names):
    return {'arrivees': [{'nom': n, 'date_arrivee': d, 'service': s, 'site': 'Saint-Denis'} for n, d, s in names]}


def test_hr_declares_a_batch_after_one_approval_and_technician_is_notified_in_text():
    model = ScriptedModel([('portefeuille_arrivees', {})],
                          [('declarer_arrivees', batch(('Jordan Martin', D1, 'Comptabilité'),
                                                       ('Inès Diallo', D2, 'Support')))])
    p = agentic(model)
    reply = run(p.hr.turn(INES, None, 'Déclare Jordan Martin et Inès Diallo'))
    assert len(reply.cards) == 1 and 'rien n’est écrit' in reply.text.lower()
    assert run(onboarding(p)) == []  # aucune écriture avant le clic
    assert 'declarer_arrivees' in model.tools_seen[0] and 'valider_etape' not in model.tools_seen[0]
    done = confirm(p.hr, INES, reply)
    run(settle(p))
    names = sorted(d['onboarding']['name'] for d in run(onboarding(p)))
    assert names == ['Inès Diallo', 'Jordan Martin'] and 'POC-' in done.text
    alerts = p.inbox[ALAN.object_id]
    assert len(alerts) == 2 and all(not a.cards for a in alerts)
    assert not any('Demandez-moi' in a.text for a in alerts)  # aucune phrase suggérée à l'utilisateur
    # Les notifications entrent dans le fil du technicien : « prépare son dossier » vise la dernière arrivée annoncée.
    turns = run(p.cards.get(history_key(ALAN.object_id)))['turns']
    assert [r for r, _ in turns] == ['assistant', 'assistant'] and 'Inès Diallo' in turns[-1][1]
    # Double clic : aucun doublon, même réponse.
    assert confirm(p.hr, INES, reply).text == done.text and len(run(onboarding(p))) == 2


def test_role_guard_refuses_tools_of_another_profile():
    hr_model = ScriptedModel([('valider_etape', {'personne': 'Jordan'})], 'Je ne peux pas.')
    p = agentic(hr_model)
    reply = run(p.hr.turn(INES, None, 'Valide le matériel de Jordan'))
    # L'outil n'est même pas enregistré pour les RH : Agent Framework refuse l'appel inventé par le modèle.
    assert reply.cards == [] and 'not found' in ' '.join(str(r) for r in hr_model.results)
    tech_model = ScriptedModel([('declarer_arrivees', batch(('Léo Petit', D1, 'RH')))], 'Non autorisé.')
    p.tech.agent = DeskAgent(lambda: tech_model, p.cards)
    assert run(p.tech.turn(ALAN, None, 'Déclare Léo Petit')).cards == [] and run(onboarding(p)) == []
    assert set(READ_TOOLS['hr']).isdisjoint({'file_support', 'consulter_demande'})
    assert 'valider_etape' not in WRITE_TOOLS['hr'] and 'declarer_arrivees' not in WRITE_TOOLS['technician']


def test_account_simulation_gives_upn_with_homonyms_then_credentials_never_leak(caplog):
    caplog.set_level(logging.DEBUG)
    scheduler = FakeScheduler()
    model = ScriptedModel([('declarer_arrivees', batch(('Jordan Martin', D1, 'Comptabilité'),
                                                       ('Jordan Martin', D2, 'Support')))],
                          [('simuler_creation_compte', {'personne': 'Jordan Martin'})],
                          [('simuler_creation_compte', {'personne': 'POC'})],
                          [('envoyer_identifiants', {'personne': 'Jordan Martin', 'email_destinataire':
                                                     'manager@contoso.example'})])
    p = agentic(model, scheduler)
    confirm(p.hr, INES, run(p.hr.turn(INES, None, 'Déclare deux Jordan Martin')))
    refs = sorted(d['ticket']['reference'] for d in run(onboarding(p)))
    # Deux homonymes : le nom est ambigu, la référence tranche.
    ambiguous = run(p.hr.turn(INES, None, 'Simule le compte de Jordan Martin'))
    assert ambiguous.cards == []
    model.steps[0:1] = [[('simuler_creation_compte', {'personne': refs[0]})]]
    first = confirm(p.hr, INES, run(p.hr.turn(INES, None, f'Simule le compte de {refs[0]}')))
    assert f'jordan.martin@{DOMAIN}' in first.text
    model.steps[0:1] = [[('simuler_creation_compte', {'personne': refs[1]})]]
    second = confirm(p.hr, INES, run(p.hr.turn(INES, None, f'Simule le compte de {refs[1]}')))
    assert f'jordan.martin2@{DOMAIN}' in second.text
    model.steps[0:1] = [[('envoyer_identifiants', {'personne': refs[0], 'email_destinataire': 'manager@contoso.example'})]]
    card = run(p.hr.turn(INES, None, 'Envoie ses identifiants au manager'))
    sent = confirm(p.hr, INES, card)
    tap = re.search(r'usage unique\) : <b>([A-Za-z0-9]{12})</b>', scheduler.mails[0]['html']).group(1)
    stored = json.dumps(p.cards._data, ensure_ascii=False)
    comments = json.dumps([d.get('comments') for d in run(onboarding(p))], ensure_ascii=False)
    for place in (card.text, json.dumps(card.cards, ensure_ascii=False), sent.text, stored, comments, caplog.text):
        assert tap not in place
    assert 'Identifiants transmis (simulation)' in comments and 'code non conservé' in comments


def test_technician_validation_requires_every_check_and_notifies_hr():
    model = ScriptedModel([('declarer_arrivees', batch(('Jordan Martin', D1, 'Comptabilité')))],
                          [('file_preparations', {}), ('valider_etape', {'personne': 'Jordan', 'etape': 'hardware'})])
    p = agentic(model)
    confirm(p.hr, INES, run(p.hr.turn(INES, None, 'Déclare Jordan')))
    run(settle(p))
    card = run(p.tech.turn(ALAN, None, 'Je valide le matériel de Jordan'))
    assert 'file_preparations' in json.dumps(model.tools_seen) and len(card.cards) == 1
    refused = confirm(p.tech, ALAN, card, chk_hardware_1='true')
    assert 'refusée' in refused.text
    hardware = next(t for t in run(onboarding(p))[0]['tasks'] if t['key'] == 'hardware')
    assert hardware['status'] == 'todo'
    model.steps[0:0] = [[('valider_etape', {'personne': 'Jordan', 'etape': 'hardware'})]]
    card = run(p.tech.turn(ALAN, None, 'Je valide le matériel de Jordan'))
    checks = {f'chk_hardware_{i}': 'true' for i in range(1, 5)}
    assert 'validée' in confirm(p.tech, ALAN, card, **checks).text
    run(settle(p))
    assert any('Préparation du matériel' in r.text for r in p.inbox[INES.object_id])


def test_skills_are_loaded_on_demand_and_cancel_writes_nothing():
    model = ScriptedModel([('load_skill', {'skill_name': 'regles-rh'})],
                          [('declarer_arrivees', batch(('Jordan Martin', D1, 'Comptabilité')))])
    p = agentic(model)
    reply = run(p.hr.turn(INES, None, 'Quelles sont les règles ? Puis déclare Jordan.'))
    assert any('J-7' in str(r) for r in model.results)
    token = next(a['data']['token'] for c in reply.cards for a in c['actions'] if a['data']['action'] == CANCEL)
    assert 'rien' in run(p.hr.turn(INES, {'action': CANCEL, 'token': token})).text
    assert 'expirée' in confirm(p.hr, INES, reply).text and run(onboarding(p)) == []


def test_greeting_shows_starters_without_calling_the_model():
    p = agentic(ScriptedModel())
    reply = run(p.hr.turn(INES, None, 'bonjour'))
    prompts = [a['data']['prompt'] for a in reply.cards[0]['actions']]
    assert len(prompts) == 4 and all(a['data']['msteams']['type'] == 'imBack' for a in reply.cards[0]['actions'])
    assert p.hr.agent._client is None
    assert reply.text == ''  # une seule bulle : la carte porte déjà le message


def test_catalog_upn_profiles_and_stock():
    assert upn_for('Inès Le Gall') == f'ines.le-gall@{DOMAIN}'
    assert upn_for('Inès Le Gall', {f'ines.le-gall@{DOMAIN}'}) == f'ines.le-gall2@{DOMAIN}'
    assert profile_for('Comptabilité fournisseurs') is PROFILES['finance']
    assert profile_for('Inconnu') is PROFILES['standard']
    rows = stock_check(PROFILES['finance'], TODAY + timedelta(days=10), TODAY)
    screen = next(r for r in rows if r['materiel'].startswith('Écran 27'))
    assert screen['disponible'] is False and screen['commander_avant'] < (TODAY + timedelta(days=5)).isoformat()
