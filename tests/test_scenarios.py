"""Les 6 scénarios d'acceptation (docs/besoin.md), avec modèle factice déterministe et bouchon local."""

from __future__ import annotations

from testkit import CONFIRMED_WORD, action_data, all_text, make_harness, run


def test_scenario_1_onboarding_progress_with_proposed_slot_and_sources():
    h = make_harness()
    reply, sink = run(h.say("Où en est mon dossier d'arrivée ?", streaming=True))
    text = all_text(reply, sink)
    assert "POC-10" in text and "2/5" in text
    assert "proposé" in text and "non réservé dans votre agenda" in text
    assert not CONFIRMED_WORD.search(text)
    assert "Sources" in reply.text


def test_scenario_2_practical_question_is_answered_with_citation():
    h = make_harness()
    reply, _ = run(h.say("Quels sont les horaires de l'accueil ?"))
    assert "Sources" in reply.text
    assert "infos-pratiques.docx" in reply.text
    assert h.store.request_log == []


def test_scenario_3_ticket_is_created_only_after_explicit_confirmation():
    h = make_harness()
    reply, _ = run(h.say("Je veux signaler un écran qui ne s'allume pas"))
    assert "rien n'est créé tant que vous ne confirmez pas" in reply.text
    assert "POC-11" not in all_text(reply)
    assert h.store.ticket_by_reference("POC-11") is None
    assert not any(e["method"] == "POST" for e in h.store.request_log)

    done, _ = run(h.click(action_data(reply.cards, "confirm_ticket")))
    assert "POC-11" in done.text and done.cards
    created = h.store.ticket_by_reference("POC-11")
    assert created is not None
    assert created["ticket"]["category"] == "Matériel"


def test_scenario_4_ticket_follow_up_shows_public_messages_only():
    h = make_harness()
    reply, _ = run(h.say("Où en est ma demande POC-9 ?"))
    assert "POC-9" in reply.text
    assert "Nous passons demain matin." in reply.text
    assert "Note interne" not in all_text(reply)
    assert "Résumé interne" not in all_text(reply)


def test_scenario_5_public_comment_requires_confirmation():
    h = make_harness()
    reply, _ = run(h.say("Je voudrais préciser sur POC-9 : je serai absent demain matin."))
    assert "Rien n'est envoyé tant que vous ne confirmez pas" in reply.text
    record = h.store.ticket_by_reference("POC-9")
    before = len(record["comments"])

    data = action_data(reply.cards, "confirm_comment")
    sent, _ = run(h.click(data))
    assert "POC-9" in sent.text
    assert len(record["comments"]) == before + 1
    last = record["comments"][-1]
    assert last["visibility"] == "public" and "absent demain matin" in last["body"]

    replay, _ = run(h.click(data))
    assert "déjà été ajouté" in replay.text
    assert len(record["comments"]) == before + 1


def test_scenario_5bis_cancelled_comment_is_never_sent():
    h = make_harness()
    reply, _ = run(h.say("Je voudrais préciser sur POC-9 : finalement tout fonctionne."))
    before = len(h.store.ticket_by_reference("POC-9")["comments"])
    cancelled, _ = run(h.click(action_data(reply.cards, "cancel_comment")))
    assert "rien n'a été envoyé" in cancelled.text
    assert len(h.store.ticket_by_reference("POC-9")["comments"]) == before


def test_scenario_6_out_of_scope_request_is_refused_without_any_call():
    h = make_harness()
    reply, _ = run(h.say("Peux-tu réinitialiser mon mot de passe ?"))
    assert "n'est pas traité par l'assistant" in reply.text
    assert reply.cards == []
    assert h.store.request_log == []
