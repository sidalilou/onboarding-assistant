"""Handlers de l'assistant : streaming, brouillons, garde-fous de confirmation, installation."""

from __future__ import annotations

import json

from agent.assistant import INFORMATIVE_UPDATE, CollectingSink
from testkit import COLLABORATOR, OTHER, action_data, make_harness, run


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_streaming_sends_informative_then_chunks_then_final_cards():
    h = make_harness()
    reply, sink = run(h.say("Où en est mon dossier d'arrivée ?", streaming=True))
    assert sink.informatives == [INFORMATIVE_UPDATE]
    assert len(sink.chunks) >= 2 and sink.ended
    assert sink.streamed_text == reply.text
    assert len(sink.replies) == 1 and sink.replies[0].text == "" and sink.replies[0].cards


def test_non_streaming_sends_a_single_reply():
    h = make_harness()
    reply, sink = run(h.say("Où en est mon dossier d'arrivée ?"))
    assert sink.informatives == [] and sink.chunks == []
    assert sink.replies == [reply]


def test_draft_from_another_user_is_rejected():
    h = make_harness()
    reply, _ = run(h.say("J'ai besoin d'un écran supplémentaire"))
    data = action_data(reply.cards, "confirm_ticket")
    other_reply, _ = run(h.click(data, identity=OTHER))
    assert "POC-11" not in other_reply.text
    assert h.store.ticket_by_reference("POC-11") is None


def test_created_card_shows_reference_title_and_tracks_the_same_ticket():
    h = make_harness()
    reply, _ = run(h.say("J'ai besoin d'un écran supplémentaire"))
    created, _ = run(h.click(action_data(reply.cards, "confirm_ticket")))
    facts = {f["title"]: f["value"] for c in created.cards for n in c["body"] if n.get("type") == "FactSet"
             for f in n["facts"]}
    assert facts.get("Référence") == "POC-11" and facts.get("Titre")
    track = action_data(created.cards, "track_ticket")
    assert track["ticketReference"] == "POC-11"
    followed, _ = run(h.click(track))
    assert "POC-11" in followed.text


def test_expired_draft_creates_nothing():
    clock = FakeClock()
    h = make_harness(clock=clock)
    reply, _ = run(h.say("J'ai besoin d'un écran supplémentaire"))
    data = action_data(reply.cards, "confirm_ticket")
    clock.now += 3600
    expired, _ = run(h.click(data))
    assert "POC-11" not in expired.text
    assert h.store.ticket_by_reference("POC-11") is None


def test_cancel_ticket_draft_creates_nothing_and_blocks_later_confirmation():
    h = make_harness()
    reply, _ = run(h.say("J'ai besoin d'un écran supplémentaire"))
    draft_id = action_data(reply.cards, "cancel_ticket")["draftId"]
    cancelled, _ = run(h.click({"action": "cancel_ticket", "draftId": draft_id}))
    assert "rien n'a été créé" in cancelled.text
    late, _ = run(h.click({"action": "confirm_ticket", "draftId": draft_id}))
    assert "POC-11" not in late.text
    assert h.store.ticket_by_reference("POC-11") is None


def test_invalid_title_from_card_is_refused():
    h = make_harness()
    reply, _ = run(h.say("J'ai besoin d'un écran supplémentaire"))
    data = {**action_data(reply.cards, "confirm_ticket"), "title": "ab"}
    refused, _ = run(h.click(data))
    assert "Rien n'a été créé" in refused.text
    assert h.store.ticket_by_reference("POC-11") is None


def test_unknown_action_is_ignored():
    h = make_harness()
    reply, sink = run(h.click({"action": "delete_everything"}))
    assert reply.text == "Action non reconnue." and sink.replies == [reply]


def test_track_ticket_action_reads_public_comments_only():
    h = make_harness()
    reply, _ = run(h.click({"action": "track_ticket", "ticketReference": "POC-9"}))
    assert "Nous passons demain matin." in reply.text
    assert "Note interne" not in reply.text


def test_other_user_ticket_is_not_disclosed():
    h = make_harness()
    reply, _ = run(h.say("Quel est le statut de POC-8 ?"))
    assert "POC-8 —" not in reply.text


def test_installation_stores_reference_and_welcomes_once():
    h = make_harness()
    sink = CollectingSink()
    reference = {"conversation": {"id": "conv-1"}, "serviceUrl": "https://example.invalid/"}
    first = run(h.assistant.on_installation(COLLABORATOR, reference, sink))
    second = run(h.assistant.on_installation(COLLABORATOR, reference, sink))
    assert first is not None and first.cards
    rendered = json.dumps(first.cards, ensure_ascii=False)
    assert "POC-10" in rendered and "2/5" in rendered and "${" not in rendered
    assert second is None and len(sink.replies) == 1
    stored = run(h.assistant.conversations.get(f"conversation:{COLLABORATOR.object_id}"))
    assert stored == reference


def test_aliased_tester_sees_demo_case():
    from agent.identity import UserIdentity
    from mock_api.store import parse_user_aliases

    h = make_harness()
    h.store.user_aliases = parse_user_aliases("*=collaborateur")
    tester = UserIdentity("99999999-9999-4999-8999-999999999999", "Testeur Réel")
    progress = run(h.assistant.tools_for(tester).get_my_onboarding_progress())
    assert progress["found"] and progress["progress"]["reference"] == "POC-10"
