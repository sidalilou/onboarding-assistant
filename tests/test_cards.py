"""Contrat des cartes (actions, libellés) et règle « créneau toujours proposé »."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent.cards import CARD_NAMES, CardRenderer, card_text
from agent.labels import SLOT_STATUS_LABEL, slot_labels, slot_sentence
from testkit import CONFIRMED_WORD, action_data, all_text, find_actions, make_harness, run

FALLBACK_DIR = Path(__file__).resolve().parents[1] / "src" / "agent" / "cards_fallback"
TEAMS_DIR = Path(__file__).resolve().parents[1] / "m365" / "cards"

SAMPLE = {
    "userName": "Collaborateur POC",
    "draftId": "d-1",
    "categoryId": "c-1",
    "categoryName": "Matériel",
    "categories": [{"title": "Matériel", "value": "c-1"}],
    "title": "Écran supplémentaire",
    "description": "Besoin d'un second écran.",
    "body": "Merci",
    "ticketReference": "POC-11",
    "ticketTitle": "Écran supplémentaire",
    "createdAtLabel": "1er décembre 2026 à 10:00",
    "statusLabel": "Nouvelle",
    "reference": "POC-10",
    "progressLabel": "2/5 étapes terminées",
    "nextStepLabel": "Installation des logiciels",
    "arrivalDateLabel": "1er décembre 2026",
    "updatedAtLabel": "1er décembre 2026 à 10:00",
    "locationLabel": "Site fictif - bâtiment A",
    "tasks": [{"label": "Compte", "state": "done", "stateLabel": "Terminé"}],
    "slotStatusLabel": SLOT_STATUS_LABEL,
    "slotDateLabel": "1er décembre 2026",
    "slotStartLabel": "10:30",
    "slotEndLabel": "11:00",
    "slotStart": "2026-12-01T09:30:00Z",
    "slotState": "proposed",
    "slotProposed": True,
}

EXPECTED_ACTIONS = {
    "ticket-draft": {"confirm_ticket", "cancel_ticket"},
    "comment-draft": {"confirm_comment", "cancel_comment"},
    "handover-slot": {"accept_handover_slot", "request_other_slot"},
}


@pytest.mark.parametrize("name", CARD_NAMES)
def test_every_fallback_card_renders_without_placeholders(name):
    card = CardRenderer([FALLBACK_DIR]).render(name, SAMPLE)
    assert card["type"] == "AdaptiveCard"
    assert "${" not in json.dumps(card, ensure_ascii=False)


@pytest.mark.parametrize("name, expected", sorted(EXPECTED_ACTIONS.items()))
def test_fallback_card_actions_follow_contract(name, expected):
    card = CardRenderer([FALLBACK_DIR]).render(name, SAMPLE)
    actions = find_actions(card)
    assert expected <= {a["action"] for a in actions}
    for data in actions:
        if data["action"] in {"confirm_ticket", "cancel_ticket", "confirm_comment", "cancel_comment"}:
            assert data["draftId"] == "d-1"


@pytest.mark.parametrize("folder", [FALLBACK_DIR, TEAMS_DIR])
def test_draft_category_choices_show_labels(folder):
    """Teams affiche l'index (0, 1, 2) quand le titre d'un choix est vide."""
    card = CardRenderer([folder]).render("ticket-draft", SAMPLE)
    choice_sets = [n for n in _walk(card) if n.get("type") == "Input.ChoiceSet"]
    assert choice_sets and choice_sets[0]["choices"] == [{"title": "Matériel", "value": "c-1"}]


def _walk(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value)


def test_slot_is_only_shown_when_proposed_or_accepted():
    assert slot_labels({"handoverStatus": "none"}, "Europe/Paris") is None
    assert slot_labels({}, "Europe/Paris") is None
    slot = {"handoverStartAt": "2026-12-01T09:30:00Z", "handoverEndAt": "2026-12-01T10:00:00Z"}
    assert slot_labels({**slot, "handoverStatus": "declined"}, "Europe/Paris") is None
    accepted = slot_labels({**slot, "handoverStatus": "accepted", "handoverAnsweredBy": "newcomer"}, "Europe/Paris")
    assert accepted["slotState"] == "accepted" and not accepted["slotProposed"]
    assert CONFIRMED_WORD.search(slot_sentence(accepted)) and "accepté" in slot_sentence(accepted)
    by_hr = slot_labels({**slot, "handoverStatus": "accepted", "handoverAnsweredBy": "hr"}, "Europe/Paris")
    assert "RH" in by_hr["slotStatusLabel"]


@pytest.mark.parametrize("folder", [FALLBACK_DIR, TEAMS_DIR])
def test_accepted_slot_card_drops_the_answer_buttons_and_offers_the_calendar(folder):
    data = {**SAMPLE, "slotState": "accepted", "slotProposed": False, "calendarCardId": "c" * 40,
            "slotStatusLabel": "Rendez-vous confirmé — vous avez accepté ce créneau"}
    actions = {a["action"] for a in find_actions(CardRenderer([folder]).render("handover-slot", data))}
    assert actions == {"preview_calendar_slot"}
    proposed = CardRenderer([folder]).render("handover-slot", SAMPLE)
    assert not CONFIRMED_WORD.search(card_text(proposed))
    assert "preview_calendar_slot" not in {a["action"] for a in find_actions(proposed)}


def test_slot_labels_use_display_timezone():
    onboarding = {
        "handoverStatus": "proposed",
        "handoverStartAt": "2026-12-01T09:30:00Z",
        "handoverEndAt": "2026-12-01T10:00:00Z",
        "location": "Site fictif - bâtiment A",
    }
    labels = slot_labels(onboarding, "Europe/Paris")
    assert labels is not None
    assert (labels["slotStartLabel"], labels["slotEndLabel"]) == ("10:30", "11:00")
    assert "proposé" in slot_sentence(labels)


def test_slot_is_never_called_confirmed_anywhere():
    """Tant que le nouvel arrivant n'a pas accepté, le créneau n'est jamais présenté comme confirmé."""
    h = make_harness()
    assert not CONFIRMED_WORD.search(SLOT_STATUS_LABEL)
    reply, sink = run(h.say("Quand a lieu la remise de mon PC ?", streaming=True))
    slot_cards = [c for c in sink.replies[0].cards if "request_other_slot" in json.dumps(c)]
    assert slot_cards, "la carte de créneau doit être affichée pour POC-10"
    text = all_text(reply, sink)
    assert "proposé" in text and "non réservé dans votre agenda" in text
    assert not CONFIRMED_WORD.search(text)
    other, _ = run(h.click(action_data(slot_cards, "request_other_slot")))
    assert "proposé" in other.text
    assert not CONFIRMED_WORD.search(other.text)
    progress, _ = run(h.click({"action": "show_progress"}))
    assert not CONFIRMED_WORD.search(all_text(progress))


def test_confirmed_word_regex_does_not_flag_the_confirm_verb():
    assert CONFIRMED_WORD.search("Créneau confirmé")
    assert CONFIRMED_WORD.search("créneaux confirmés")
    assert not CONFIRMED_WORD.search("je préparerai un commentaire à confirmer")
    assert card_text({"type": "TextBlock", "text": "abc"}) == "abc"
