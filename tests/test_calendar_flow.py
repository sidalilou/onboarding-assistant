"""Agenda personnel : le dossier propose le créneau ; ni le texte, ni la carte ne le choisissent."""

import asyncio
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import pytest

from agent.app import build_assistant
from agent.assistant import CollectingSink
from agent.calendar_flow import CalendarConsentRequired, CalendarUnavailableBeforeWrite
from agent.config import Settings
from agent.cards import CardRenderer
from agent.identity import UserIdentity
from testkit import BASE_URL, COLLABORATOR, OTHER, action_data, all_text, make_harness, run

ROOT = Path(__file__).resolve().parents[1]
PREVIEW, CONFIRM = "preview_calendar_slot", "confirm_calendar_slot"


def example(clock=None):
    h = make_harness()
    if clock:
        h.assistant.calendar_cards.clock = clock
    slot = h.store.ticket_by_reference("POC-10")["onboarding"]
    # Heure d'été à Paris, et offset d'entrée différent du fuseau d'affichage.
    # Agenda personnel : seulement pour un rendez-vous accepté par le nouvel arrivant.
    slot.update(handoverStartAt="2099-07-01T09:30:00+01:00", handoverEndAt="2099-07-01T10:15:00+01:00",
                handoverStatus="accepted", handoverAnsweredBy="newcomer")
    return h, slot


def replica(h):
    assistant = build_assistant(Settings(ticketing_api_base_url=BASE_URL), transport=h.transport,
                                conversations=h.assistant.conversations)
    return replace(h, assistant=assistant)


async def submit(h, data, writer=None, user=COLLABORATOR):
    return await h.assistant.on_card_action(user, data, CollectingSink(), calendar_writer=writer)


def direct(h):
    preview, _ = run(h.say("Bloque le créneau à 10h30", streaming=True))
    return action_data(preview.cards, CONFIRM)


@pytest.mark.parametrize("directory", [ROOT / "m365/cards", ROOT / "src/agent/cards_fallback"])
@pytest.mark.parametrize("source", ["show_briefing", "show_handover"])
def test_personal_calendar_from_teams_to_outlook_draft_only(directory, source):
    h, slot = example()
    h.assistant.cards = CardRenderer([directory])
    origin, _ = run(h.click({"action": source}))
    preview = run(submit(h, action_data(origin.cards, PREVIEW)))
    text = all_text(preview)
    for fact in ("1er juillet 2099", "10:30", "11:15", "Europe/Paris", "sans invité", "dossier reste inchangé", "support"):
        assert fact in text
    assert "OpenUrl" not in str(preview.cards)
    confirm = action_data(preview.cards, CONFIRM)
    reply = run(submit(h, confirm))
    link, = reply.cards[0]["actions"]
    url = urlsplit(link["url"])
    assert link["type"] == "Action.OpenUrl" and url.scheme == "https" and url.netloc == "outlook.office.com"
    assert url.path.endswith("/calendar/deeplink/compose")
    query = parse_qs(url.query, strict_parsing=True)
    assert set(query) == {"path", "rru", "subject", "startdt", "enddt"} and query["rru"] == ["addevent"]
    assert datetime.fromisoformat(query["startdt"][0]) == datetime.fromisoformat(slot["handoverStartAt"])
    assert datetime.fromisoformat(query["enddt"][0]) == datetime.fromisoformat(slot["handoverEndAt"])
    assert "Enregistrer" in all_text(reply) and "rien ajouté" in reply.text
    writer = AsyncMock(return_value="verified")
    replay = run(submit(h, confirm, writer))
    assert "doublon" in replay.text and replay.cards[0]["actions"] == [link]
    writer.assert_not_awaited()
    assert {entry["method"] for entry in h.store.request_log} == {"GET"}


def test_prewrite_unavailable_and_manual_fallback_work_across_replicas():
    first, _ = example()
    second = replica(first)
    origin = action_data(run(first.click({"action": "show_briefing"}))[0].cards, PREVIEW)
    preview = run(submit(second, origin))
    confirm = action_data(preview.cards, CONFIRM)
    writer = AsyncMock(side_effect=CalendarUnavailableBeforeWrite("private detail"))
    draft = run(submit(first, confirm, writer))
    assert draft.cards[0]["actions"][0]["type"] == "Action.OpenUrl" and "private detail" not in all_text(draft)
    again = run(submit(second, confirm, writer))
    assert "doublon" in again.text and draft.cards == again.cards
    writer.assert_awaited_once()


def test_consent_request_reopens_the_attempt_then_adds_once():
    h, _ = example()
    confirm = direct(h)
    link = "https://logic-swedencentral-001.consent.azure-apihub.net/login?data=abc"
    writer = AsyncMock(side_effect=[CalendarConsentRequired(link), "verified-event-id"])
    consent = run(submit(h, confirm, writer))
    assert consent.cards[0]["actions"][0] == {"type": "Action.OpenUrl", "title": "Autoriser", "url": link}
    assert "Rien n’a été ajouté" in consent.text
    added = run(submit(h, confirm, writer))
    assert "ajouté à votre agenda" in added.text and writer.await_count == 2
    assert "déjà été ajouté" in run(submit(h, confirm, writer)).text and writer.await_count == 2


def test_delegated_double_click_and_multiple_previews_add_once():
    h, slot = example()

    async def delayed(*, start, end, transaction_id):
        await asyncio.sleep(0)  # Le second clic arrive alors que le premier est en cours.
        return "verified-event-id"

    writer = AsyncMock(side_effect=delayed)
    first = direct(h)
    handover, _ = run(h.click({"action": "show_handover"}))
    preview = run(submit(h, action_data(handover.cards, PREVIEW), writer))
    writer.assert_not_awaited()
    second = action_data(preview.cards, CONFIRM)

    async def click_twice():
        return await asyncio.gather(submit(h, first, writer), submit(h, second, writer))

    replies = run(click_twice())
    writer.assert_awaited_once()
    args = writer.await_args.kwargs
    assert set(args) == {"start", "end", "transaction_id"} and args["transaction_id"]
    for k in ("start", "end"):
        value = datetime.fromisoformat(args[k])
        assert value.utcoffset() is not None and value == datetime.fromisoformat(slot[f"handover{k.capitalize()}At"])
    assert any("déjà été ajouté" in r.text for r in replies)
    assert any("aucune validation auprès du support" in r.text for r in replies)
    assert slot["handoverStatus"] == "accepted" and {r["method"] for r in h.store.request_log} == {"GET"}


@pytest.mark.parametrize("phrase", ["Bloque le créneau à 11h15", "Bloque le créneau à 10h30 ou 11h15",
                                    "Bloque le créneau à 10h30 demain", "Bloque le créneau à 26h70"])
def test_qualifier_or_wrong_hour_never_selects_other_time(phrase):
    h, _ = example()
    reply, _ = run(h.say(phrase, streaming=True))
    assert not reply.cards
    if "à 11h15" in phrase:
        assert "11:15" in reply.text and "10:30" in reply.text


@pytest.mark.parametrize("change", [
    {"handoverStartAt": "2099-07-01T08:30:01Z"},  # même minute visible
    {"handoverEndAt": "2099-07-01T09:30:00Z"}, {"handoverStatus": "none"}, {"handoverStatus": "proposed"},
    {"handoverStartAt": "2099-07-01T08:30:00"}, {"handoverStartAt": "2000-01-01T09:30:00Z"},
    {"handoverEndAt": "2099-07-01T08:25:00Z"},
])
def test_source_card_and_confirmation_refuse_stale_removed_or_invalid_slot(change):
    h, slot = example()
    handover, _ = run(h.click({"action": "show_handover"}))
    origin = action_data(handover.cards, PREVIEW)
    confirm = direct(h)
    slot.update(change)
    writer = AsyncMock(return_value="verified")
    assert not run(submit(h, origin, writer)).cards
    assert not run(submit(h, confirm, writer)).cards
    writer.assert_not_awaited()


def test_card_bound_to_owner_tenant_phase_expiry_and_no_override_fields():
    now = [1000.0]
    h, _ = example(clock=lambda: now[0])
    origin = action_data(run(h.click({"action": "show_briefing"}))[0].cards, PREVIEW)
    confirm = direct(h)
    writer = AsyncMock(return_value="verified")
    different_tenant = UserIdentity(COLLABORATOR.object_id, tenant_id="other-tenant")
    for user, card in ((OTHER, confirm), (different_tenant, confirm), (different_tenant, origin),
                       (COLLABORATOR, dict(origin, action=CONFIRM)), (COLLABORATOR, dict(confirm, draftId="bogus")),
                       (COLLABORATOR, dict(confirm, start="2099-08-01T10:30Z", calendar_writer=True))):
        reply = run(submit(h, card, writer, user))
        assert not reply.cards
    now[0] += h.drafts.ttl_seconds + 1
    assert not run(submit(h, confirm, writer)).cards
    writer.assert_not_awaited()


@pytest.mark.parametrize("result", [RuntimeError("token must not leak"), None, "   ", True, {"id": "not verified"}])
def test_uncertain_result_blocks_every_replay_even_after_restart(result):
    h, _ = example()
    writer = AsyncMock(side_effect=[result, "verified-event-id"])
    confirm = direct(h)
    uncertain = run(submit(h, confirm, writer))
    assert not uncertain.cards and "ne peux pas vérifier" in uncertain.text and "second événement" in uncertain.text
    assert "token" not in uncertain.text
    for active_writer in (writer, None):
        replay = run(submit(h, confirm, active_writer))
        assert replay == uncertain
    restarted = replica(h)
    fresh = direct(restarted)
    for active_writer in (writer, None):
        assert run(submit(restarted, fresh, active_writer)) == uncertain
    writer.assert_awaited_once()
