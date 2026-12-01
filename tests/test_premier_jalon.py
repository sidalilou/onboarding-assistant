"""Premier jalon : POC-10 lu en réel (2/5 → 3/5 → 2/5), création confirmée, pas de doublon sur rejeu."""

from __future__ import annotations

from testkit import COLLABORATOR, action_data, make_harness, run


def progress(h) -> str:
    reply, _ = run(h.say("Où en est mon dossier d'arrivée ?"))
    return reply.text


def test_progress_is_read_live_from_api_after_support_updates():
    h = make_harness()
    assert "2/5" in progress(h)

    run(h.support_set_task("software", True))
    assert "3/5" in progress(h)

    run(h.support_set_task("software", False))
    assert "2/5" in progress(h)


def test_progress_card_action_reads_live_state():
    h = make_harness()
    run(h.support_set_task("software", True))
    reply, _ = run(h.click({"action": "show_progress"}))
    assert "3/5" in reply.text


def test_double_confirmation_creates_a_single_ticket():
    h = make_harness()
    reply, _ = run(h.say("Je veux signaler un écran qui ne s'allume pas"))
    assert h.store.next_number == 11
    data = action_data(reply.cards, "confirm_ticket")

    first, _ = run(h.click(data))
    second, _ = run(h.click(data))
    assert "POC-11" in first.text and "POC-11" in second.text
    assert h.store.next_number == 12
    assert h.store.ticket_by_reference("POC-12") is None


def test_idempotency_key_survives_a_lost_response():
    """Si l'agent rejoue la création avec la même clé (ex. timeout réseau), l'API renvoie la même demande."""
    h = make_harness()
    reply, _ = run(h.say("Je veux signaler un écran qui ne s'allume pas"))
    data = action_data(reply.cards, "confirm_ticket")
    draft = h.drafts.get(data["draftId"], COLLABORATOR.object_id, "ticket")
    assert draft is not None
    first = run(
        h.assistant.client.create_request(
            COLLABORATOR,
            category_id=draft.payload["categoryId"],
            title=draft.payload["title"],
            description=draft.payload["description"],
            idempotency_key=draft.idempotency_key,
        )
    )
    confirmed, _ = run(h.click(data))
    assert first["reference"] in confirmed.text
    assert h.store.next_number == 12
