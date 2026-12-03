from agent.hosting.m365_app import card_action_data
from testkit import CONFIRMED_WORD, OTHER, action_data, all_text, make_harness, run


def test_personal_briefing_renders_live_data_and_sourced_guide():
    h = make_harness()
    first, _ = run(h.say('Mon premier jour !', streaming=True))
    assert len(first.cards) == 1 and '2/5' in first.text
    card = first.cards[0]
    toggle = next(a for a in card['actions'] if a['type'] == 'Action.ToggleVisibility')
    guide = next(e for e in card['body'] if e.get('id') in toggle['targetElements'])
    assert guide['isVisible'] is False and len(guide['items']) == 3
    assert 'pièce d’identité' in all_text(first).replace("'", '’')
    assert 'infos-pratiques.docx' in all_text(first) and 'non réservé dans votre agenda' in all_text(first)
    assert card_action_data({'value': {'action': 'show_briefing'}}) == {'action': 'show_briefing'}
    run(h.support_set_task('software', True))
    updated, _ = run(h.click({'action': 'show_briefing'}))
    assert '3/5' in updated.text


def test_other_slot_is_asked_for_the_current_case_and_never_reserves():
    h = make_harness()
    case = h.store.ticket_by_reference('POC-10')
    before = len(case['comments'])
    first, _ = run(h.say('Mon premier jour'))
    action = action_data(first.cards, 'request_other_slot')
    for data, identity in [(dict(action, ticketReference='POC-8'), None), (action, OTHER)]:
        invalid, _ = run(h.click(data, identity) if identity else h.click(data))
        assert not invalid.cards
    form, _ = run(h.click(action))
    decline = action_data(form.cards, 'decline_handover_slot')
    assert not any(e['method'] == 'POST' for e in h.store.request_log)
    stale, _ = run(h.click(dict(decline, slotStart='2026-12-01T08:00:00Z')))
    assert 'a changé' in stale.text and not any(e['method'] == 'POST' for e in h.store.request_log)
    done, _ = run(h.click(dict(decline, note='Je suis disponible après midi.')))
    assert 'transmise aux RH' in done.text and not CONFIRMED_WORD.search(all_text(done))
    assert len(case['comments']) == before + 1 and 'Je suis disponible après midi.' in case['comments'][-1]['body']
    assert (case['onboarding']['handoverStatus'], case['onboarding']['handoverAnsweredBy']) == ('declined', 'newcomer')
    assert 'Aucun créneau' in run(h.click(decline))[0].text


def test_only_the_newcomer_click_accepts_the_proposed_slot_and_hr_and_support_are_told():
    h = make_harness()
    events = []

    async def told(event):
        events.append(event)

    h.assistant.on_handover_answer = told
    case = h.store.ticket_by_reference('POC-10')
    first, _ = run(h.say('Mon premier jour'))
    assert not CONFIRMED_WORD.search(all_text(first))
    accept = action_data(first.cards, 'accept_handover_slot')
    refused, _ = run(h.click(accept, OTHER))
    assert case['onboarding']['handoverStatus'] == 'proposed' and not refused.cards
    done, _ = run(h.click(accept))
    run(h.assistant.drain())
    assert (case['onboarding']['handoverStatus'], case['onboarding']['handoverAnsweredBy']) == ('accepted', 'newcomer')
    assert 'confirmé' in done.text and 'invitation Outlook' in done.text
    assert done.cards and 'accept_handover_slot' not in str(done.cards)
    assert len(events) == 1 and events[0]['accepted'] and events[0]['by'] == 'newcomer'
    again, _ = run(h.click(accept))
    assert len(events) == 1 and 'confirmé' in again.text  # Double clic : aucune seconde réponse.


def test_absent_slot_is_not_actionable():
    h = make_harness()
    h.store.ticket_by_reference('POC-10')['onboarding']['handoverStatus'] = 'none'
    briefing, _ = run(h.say('Mon premier jour'))
    assert 'aucun créneau proposé' in all_text(briefing) and 'request_other_slot' not in all_text(briefing)
    stale, _ = run(h.click({'action': 'request_other_slot'}))
    assert not stale.cards
