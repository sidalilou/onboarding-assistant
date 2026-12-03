"""Répétition hors ligne de la démo en trois actes et trois profils (RH, technicien, nouvel arrivant).

Même câblage que l'hôte (`test_hr_pilot.pilot`) : vrais espaces RH et technicien, vrai assistant du nouvel arrivant,
bouchon du ticketing et notifications Teams capturées. Lancer avec `-s` pour lire le déroulé.
"""
from __future__ import annotations

import json
from dataclasses import replace

from agent.assistant import CollectingSink
from agent.hr_desk import HR_ACTION, HR_DEMO, HR_FOLLOW, HR_INVITE, HR_PLAN, HR_PLAN_PICK, HR_PLAN_SEND
from agent.technician import ACTION, DELAY, DOSSIER, REFERENCE, SIMULATE
from mock_api.pilot_case import TICKET_ID
from test_hr_pilot import ALAN, CAMILLE, INES, pilot, settle
from test_technician_pilot import ticked, toggles
from testkit import CONFIRMED_WORD, action_data, run

ARRIVANT = replace(CAMILLE, name='Camille (pilote fictif)')


def everything(reply) -> str:
    return reply.text + '\n' + json.dumps(reply.cards, ensure_ascii=False)


async def jouer_parcours():
    p = pilot()
    scenes = []

    def scene(acte, qui, appareil, fait, preuve):
        scenes.append(dict(acte=acte, qui=qui, appareil=appareil, fait=fait, preuve=preuve))

    # Camille a installé l'application (compte de test) : rien ne lui parvient avant la création de son compte.
    await p.cards.set('proactive:index', {'oids': {CAMILLE.object_id: {'tenant': CAMILLE.tenant_id}}})
    await p.cards.set('conversation:' + CAMILLE.object_id, {'oid': CAMILLE.object_id})

    # ---------------------------------------------------------------- Acte 1 : les RH déclarent
    home = await p.hr.turn(INES, None, 'bonjour')
    preview = await p.hr.turn(INES, action_data(home.cards, HR_DEMO))
    created = await p.hr.turn(INES, action_data(preview.cards, HR_ACTION))
    await settle(p)
    frise = everything(created)
    assert 'créé dans l’ITSM' in created.text and 'Responsable : Automatisation (annuaire)' in frise
    assert 'Valider' not in frise and not toggles(created.cards)  # Les RH ne valident aucune étape technique.
    assert p.inbox[CAMILLE.object_id] == [] and 'déclarée par les RH' in p.inbox[ALAN.object_id][-1].text
    scene('1', 'RH', 'PC', created.text.split(' Frise')[0],
          'Ticket créé dans l’ITSM ; frise avec un responsable par étape ; technicien prévenu ; rien pour Camille.')

    # ---------------------------------------------------- Acte 2 : automatisation J-7, préparation du PC
    screen = await p.tech.turn(ALAN, {'action': DOSSIER, 'ticketId': TICKET_ID})
    assert 'automatisation' in screen.text and not toggles(screen.cards)
    p.inbox[INES.object_id].clear()
    screen = await p.tech.turn(ALAN, action_data(screen.cards, ACTION))  # « Simuler l'automatisation J-7 (démo) »
    await settle(p)
    welcome, = p.inbox[CAMILLE.object_id]
    assert 'Bienvenue' in welcome.text and 'mobile ou web' in welcome.text
    assert 'start_request' not in json.dumps(welcome.cards)  # Pas de poste : pas de demande mise en avant.
    assert 'automatisation de l’annuaire' in p.inbox[INES.object_id][-1].text
    scene('2', 'Automatisation (simulée)', '—', screen.text.split(' Espace')[0],
          f'Camille reçoit un message court, lisible sur Teams mobile : « {welcome.text[:90]}… »')

    offer = await p.tech.turn(ALAN, action_data(screen.cards, DELAY))
    await p.tech.turn(ALAN, {**action_data(offer.cards, ACTION), 'delay_reason': 'stock', 'note': 'livraison jeudi'})
    await settle(p)
    alert = p.inbox[INES.object_id][-1]
    assert 'Retard signalé par le technicien' in alert.text
    follow = await p.hr.turn(INES, action_data(alert.cards, HR_FOLLOW))
    await p.hr.turn(INES, {**action_data(follow.cards, HR_ACTION), 'note': 'L’arrivée approche, merci !'})
    await settle(p)
    assert 'Relance RH' in p.inbox[ALAN.object_id][-1].text and len(p.inbox[CAMILLE.object_id]) == 1
    scene('2', 'Technicien puis RH', 'PC', 'Retard « matériel en rupture » signalé, relance des RH.',
          'Alerte RH avec la frise en rouge ; relance tracée et notifiée au technicien ; Camille non sollicitée.')

    screen = await p.tech.turn(ALAN, {'action': DOSSIER, 'ticketId': TICKET_ID})
    screen = await p.tech.turn(ALAN, ticked(screen.cards))  # Matériel
    log = await p.tech.turn(ALAN, {**action_data(screen.cards, ACTION), 'simulate': SIMULATE})
    assert 'code retour 0' in log.text
    screen = await p.tech.turn(ALAN, ticked(log.cards))  # Logiciels
    await settle(p)
    ready = p.inbox[INES.object_id][-1]
    assert 'PC est prêt' in ready.text and action_data(ready.cards, HR_PLAN)
    assert len(p.inbox[CAMILLE.object_id]) == 1  # Étapes techniques : aucun message pour Camille.
    assert 'Remise du PC' in screen.text and not toggles(screen.cards)  # Remise : en attente des RH et de Camille.
    scene('2', 'Technicien', 'PC', 'Matériel et logiciels validés avec leurs contrôles (installation simulée).',
          '« Le PC est prêt : proposez la réunion de remise » arrive aux RH avec le bouton de proposition.')

    # ------------------------------------------ Acte 3 : réunion proposée par les RH, validée par Camille
    slots = await p.hr.turn(INES, action_data(ready.cards, HR_PLAN))
    pick = await p.hr.turn(INES, action_data(slots.cards, HR_PLAN_PICK))
    assert 'Envoyer la proposition à Camille' in everything(pick)
    sent = await p.hr.turn(INES, action_data(pick.cards, HR_PLAN_SEND))
    await settle(p)
    proposal = p.inbox[CAMILLE.object_id][-1]
    assert 'Proposition envoyée' in sent.text and 'en attente de la réponse' in everything(sent)
    assert not CONFIRMED_WORD.search(everything(proposal)) and 'accept_handover_slot' in everything(proposal)
    assert 'Les RH proposent la réunion' in p.inbox[ALAN.object_id][-1].text
    scene('3', 'RH', 'PC', sent.text.split(' Frise')[0],
          f'Camille reçoit « {proposal.text[:100]}… » avec « Ce créneau me convient » / « Proposer un autre '
          'créneau ». Rien n’est réservé ; aucune invitation Outlook.')

    sink = CollectingSink()
    accepted = await p.assistant.on_card_action(ARRIVANT, action_data(proposal.cards, 'accept_handover_slot'), sink)
    await settle(p)
    told = p.inbox[INES.object_id][-1]
    assert 'confirmé' in accepted.text and 'a accepté le créneau' in told.text and action_data(told.cards, HR_INVITE)
    assert 'Rendez-vous de remise confirmé' in p.inbox[ALAN.object_id][-1].text
    scene('3', 'Nouvel arrivant', 'Teams mobile', accepted.text,
          'Créneau accepté dans la conversation ; RH et technicien prévenus ; la frise passe à « confirmé ».')

    invite = await p.hr.turn(INES, action_data(told.cards, HR_INVITE))
    assert 'outlook.office.com' in everything(invite)  # Sans Work IQ : invitation Outlook pré-remplie.
    scene('3', 'RH', 'PC', invite.text,
          'Invitation créée seulement après l’accord (Work IQ si configuré, sinon brouillon Outlook pré-rempli).')

    screen = await p.tech.turn(ALAN, {'action': DOSSIER, 'ticketId': TICKET_ID})
    assert toggles(screen.cards)[0] == 'chk_pc_handover_1'
    screen = await p.tech.turn(ALAN, ticked(screen.cards))  # Remise du PC, jour J
    assert toggles(screen.cards)[0] == 'chk_charter_1'
    screen = await p.tech.turn(ALAN, ticked(screen.cards))  # Charte signée par Camille, attestée à la remise
    await settle(p)
    assert 'Dossier complet' in screen.text
    after = await p.assistant.on_card_action(ARRIVANT, {'action': 'show_progress'}, CollectingSink())
    assert 'start_request' in json.dumps(after.cards) and '5/5' in after.text
    scene('3', 'Technicien et nouvel arrivant', 'Poste remis', 'Remise du PC puis charte signée sur le poste remis.',
          'Après la remise seulement, « J’ai besoin d’aide » et « Mes demandes » sont mis en avant pour Camille.')

    draft = await p.assistant.on_message(ARRIVANT, 'Je veux créer un ticket : Outlook ne s’ouvre pas', CollectingSink())
    confirm = action_data(draft.cards, 'confirm_ticket')
    created = await p.assistant.on_card_action(ARRIVANT, confirm, CollectingSink())
    await settle(p)
    assert 'POC-' in created.text and 'Nouvelle demande' in p.inbox[ALAN.object_id][-1].text
    scene('3', 'Nouvel arrivant', 'Poste remis', created.text,
          'Brouillon confirmé avant création ; la référence n’apparaît qu’après ; le technicien est prévenu.')
    return scenes


def test_parcours_trois_profils():
    for n, s in enumerate(run(jouer_parcours()), 1):
        print(f"\n{n}. Acte {s['acte']} · {s['qui']} ({s['appareil']})\n  {s['fait']}\n  Vérification : {s['preuve']}")
