"""Autopilot (routine) : balayage proactif sans doublon, démo, cartes et actions enrichies."""

from __future__ import annotations

import hashlib
import json

import pytest
from testkit import (
    BASE_URL,
    COLLABORATOR,
    CONFIRMED_WORD,
    POC10_ID,
    action_data,
    all_text,
    find_actions,
    make_harness,
    run,
)

from agent.demo import demo_advance

REFERENCE = {"conversation": {"id": "conv-1"}, "serviceUrl": "https://smba.example/", "channelId": "msteams"}


def install(h) -> None:
    run(h.assistant.on_installation(COLLABORATOR, REFERENCE, _Null()))


class _Null:
    async def send(self, reply):
        pass


def sweep(h):
    sent: list = []

    async def notifier(reference, reply):
        sent.append((reference, reply))

    start = len(h.store.request_log)
    stats = run(h.assistant.run_sweep(notifier))
    for req in h.store.request_log[start:]:
        assert (req["user"], req["method"], req["query"]) == (COLLABORATOR.object_id, "GET", "")
        assert req["path"] in ("/api/me", "/api/tickets", f"/api/tickets/{POC10_ID}")
    return stats, sent


def set_fixture_task(h, key: str, state: str) -> None:
    task = next(t for t in h.store.tickets[POC10_ID]["tasks"] if t["key"] == key)
    task["status"] = state


def read_progress(h):
    return run(h.assistant.tools_for(COLLABORATOR).get_my_onboarding_progress())


def notified_text(h) -> str:
    stats, sent = sweep(h)
    assert stats["notified"] == len(sent) == 1
    assert sent[0][0] == REFERENCE
    assert not CONFIRMED_WORD.search(all_text(sent[0][1]))
    return sent[0][1].text


def assert_silent(h) -> None:
    stats, sent = sweep(h)
    assert stats["unchanged"] == 1 and not sent


def test_sweep_notifies_once_then_names_completed_and_reopened_steps():
    h = make_harness()
    install(h)
    text = notified_text(h)
    assert text.startswith("Point sur votre dossier POC-10") and "2/5" in text
    assert "→" not in text and "Étape «" not in text
    assert "créneau proposé — non réservé dans votre agenda" in text
    assert_silent(h)

    set_fixture_task(h, "software", "done")
    text = notified_text(h)
    assert "Installation des logiciels » : terminée" in text and "2/5 → 3/5" in text
    assert "Prochaine étape : Signature de la charte informatique" in text
    assert_silent(h)

    set_fixture_task(h, "software", "todo")
    text = notified_text(h)
    assert "Installation des logiciels » : à faire" in text and "3/5 → 2/5" in text
    assert_silent(h)


def test_sweep_names_changes_at_equal_count_but_ignores_ticket_timestamp():
    h = make_harness()
    install(h)
    notified_text(h)
    h.store.tickets[POC10_ID]["ticket"]["updatedAt"] = "2026-12-02T12:00:00Z"
    assert_silent(h)
    set_fixture_task(h, "account", "todo")
    set_fixture_task(h, "software", "done")
    text = notified_text(h)
    assert "Création du compte » : à faire" in text and "Installation des logiciels » : terminée" in text
    assert "2/5" in text and "→" not in text
    assert_silent(h)


def test_sweep_detects_slot_only_changes_without_claiming_a_reservation():
    h = make_harness()
    install(h)
    notified_text(h)
    onboarding = h.store.tickets[POC10_ID]["onboarding"]
    onboarding.update(handoverStartAt="2026-12-02T14:00:00Z", handoverEndAt="2026-12-02T14:30:00Z")
    text = notified_text(h)
    assert "créneau proposé — non réservé dans votre agenda" in text and "2 décembre 2026" in text
    assert "Étape «" not in text and "→" not in text
    onboarding["handoverStatus"] = "none"
    text = notified_text(h)
    assert "Aucun créneau de remise proposé" in text and "14:30" not in text and "2 décembre" not in text
    assert_silent(h)


@pytest.mark.parametrize("matching", [False, True], ids=["different", "identique"])
def test_sweep_migrates_legacy_hash_without_inventing_a_change(matching):
    h = make_harness()
    install(h)
    result = read_progress(h)
    old_fields = {"done": 2 if matching else 1, "total": 5, "slot": result["handoverSlot"]}
    old_hash = hashlib.sha256(json.dumps(old_fields, sort_keys=True).encode()).hexdigest()
    run(h.assistant.conversations.set(f"notified:{COLLABORATOR.object_id}", {"hash": old_hash}))
    if matching:
        assert_silent(h)
    else:
        text = notified_text(h)
        assert text.startswith("Point sur votre dossier") and "2/5" in text
        assert "→" not in text and "Étape «" not in text
    assert_silent(h)
    set_fixture_task(h, "software", "in_progress")
    assert "Installation des logiciels » : en cours" in notified_text(h)


def test_first_sweep_after_briefing_retries_a_real_change_even_after_another_briefing():
    h = make_harness()
    install(h)
    remember = h.assistant.remember_briefing_baseline
    run(remember(COLLABORATOR, {"found": False}))
    assert run(h.assistant.conversations.get(f"notified:{COLLABORATOR.object_id}")) is None
    run(remember(COLLABORATOR, read_progress(h)))
    set_fixture_task(h, "software", "done")

    attempts = []

    async def unavailable(reference, reply):
        attempts.append(reply.text)
        raise ConnectionError

    stats = run(h.assistant.run_sweep(unavailable))
    assert stats["errors"] == 1 and stats["notified"] == 0
    assert len(attempts) == 1 and "2/5 → 3/5" in attempts[0]
    run(remember(COLLABORATOR, read_progress(h)))
    text = notified_text(h)
    assert "2/5 → 3/5" in text and "Installation des logiciels » : terminée" in text
    assert_silent(h)


def test_uninstalled_user_is_not_swept():
    h = make_harness()
    install(h)
    run(h.assistant.on_uninstallation(COLLABORATOR))
    stats, sent = sweep(h)
    assert stats["notified"] == 0 and not sent


def test_briefing_repairs_missing_index_and_presenter_triggers_one_named_update():
    h = make_harness()
    run(h.assistant.conversations.set(f"conversation:{COLLABORATOR.object_id}", REFERENCE))
    run(h.assistant.remember_conversation(COLLABORATOR, REFERENCE))
    briefing, _ = run(h.say("Mon premier jour"))
    assert "2/5" in briefing.text
    assert_silent(h)
    run(demo_advance(BASE_URL, transport=h.transport))
    stats, sent = sweep(h)
    assert stats["notified"] == len(sent) == 1
    ref, update = sent[0]
    assert ref == REFERENCE and "2/5 → 3/5" in update.text
    assert "Installation des logiciels » : terminée" in update.text and update.cards
    assert_silent(h)


def test_recreated_personal_chat_replaces_stale_reference_for_proactive_updates():
    h = make_harness()
    install(h)
    briefing, _ = run(h.say("Mon premier jour"))
    recreated = {**REFERENCE, "conversation": {"id": "conv-2"}}
    run(h.assistant.remember_conversation(COLLABORATOR, recreated))
    key = f"conversation:{COLLABORATOR.object_id}"
    assert run(h.assistant.conversations.get(key))["conversation"]["id"] == "conv-2"
    # Si Teams ne connaît plus la conversation, le notifier en recrée une et la référence suit.
    after_send = {**REFERENCE, "conversation": {"id": "conv-3"}}

    async def notifier(reference, reply):
        assert reference["conversation"]["id"] == "conv-2"
        return after_send

    run(demo_advance(BASE_URL, transport=h.transport))
    assert run(h.assistant.run_sweep(notifier))["notified"] == 1
    assert run(h.assistant.conversations.get(key))["conversation"]["id"] == "conv-3"


def test_reset_command_clears_conversation_history_only():
    h = make_harness()
    install(h)
    key = f"history:{COLLABORATOR.object_id}"
    run(h.assistant.conversations.set(key, {"turns": [["user", "VPN"]], "at": 0}))
    reply, _ = run(h.say("/reset"))
    assert "réinitialisée" in reply.text and run(h.assistant.conversations.get(key)) is None
    assert "2/5" in read_progress(h)["progress"]["progressLabel"]


def test_demo_advance_ticks_next_task_then_resets():
    h = make_harness()
    first = run(demo_advance(BASE_URL, transport=h.transport))
    assert first["action"] == "advanced" and first["done"] == 3
    run(demo_advance(BASE_URL, transport=h.transport))
    run(demo_advance(BASE_URL, transport=h.transport))
    reset = run(demo_advance(BASE_URL, transport=h.transport))
    assert reset["action"] == "reset" and reset["done"] == 2
    reply, _ = run(h.say("Où en est mon dossier d'arrivée ?"))
    assert "2/5" in reply.text


def test_demo_state_is_shared_between_containers():
    from agent.demo import DemoCase
    from agent.storage import MemoryConversationStore

    shared = MemoryConversationStore()
    routine, teams = make_harness(), make_harness()
    run(DemoCase(BASE_URL, store=shared, transport=routine.transport).advance())
    teams_demo = DemoCase(BASE_URL, store=shared, transport=teams.transport)
    assert run(teams_demo.sync()) is True
    assert run(teams_demo.sync()) is False
    reply, _ = run(teams.say("Où en est mon dossier d'arrivée ?"))
    assert "3/5" in reply.text


def test_demo_advance_refuses_a_remote_api():
    with pytest.raises(PermissionError):
        run(demo_advance("https://ticketing.example"))


def test_unrelated_question_shows_no_handover_card():
    h = make_harness()
    reply, _ = run(h.say("Comment configurer le Wi-Fi ?"))
    actions = [d["action"] for c in reply.cards for d in find_actions(c)]
    assert "request_other_slot" not in actions


def test_list_tickets_and_faq_actions():
    h = make_harness()
    reply, _ = run(h.click({"action": "list_tickets"}))
    assert "POC-9" in all_text(reply)
    action_data(reply.cards, "track_ticket")

    reply, _ = run(h.click({"action": "faq"}))
    assert reply.text or reply.cards
