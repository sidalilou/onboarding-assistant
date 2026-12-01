from agent.hosting.m365_app import card_action_data
from testkit import OTHER, action_data, all_text, make_harness, run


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


def test_other_slot_drafts_for_current_case_and_never_reserves():
    h = make_harness()
    case = h.store.ticket_by_reference('POC-10')
    before = len(case['comments'])
    first, _ = run(h.say('Mon premier jour'))
    action = action_data(first.cards, 'request_other_slot')
    for data, identity in [(dict(action, ticketReference='POC-8'), None), (action, OTHER)]:
        invalid, _ = run(h.click(data, identity) if identity else h.click(data))
        assert not invalid.cards
    draft, _ = run(h.click(action))
    confirm = action_data(draft.cards, 'confirm_comment')
    assert not any(e['method'] == 'POST' for e in h.store.request_log)
    run(h.click(dict(confirm, body='Je suis disponible après midi.')))
    assert len(case['comments']) == before + 1 and case['comments'][-1]['body'] == 'Je suis disponible après midi.'
    assert case['onboarding']['handoverStatus'] == 'proposed'


def test_absent_slot_is_not_actionable():
    h = make_harness()
    h.store.ticket_by_reference('POC-10')['onboarding']['handoverStatus'] = 'none'
    briefing, _ = run(h.say('Mon premier jour'))
    assert 'aucun créneau proposé' in all_text(briefing) and 'request_other_slot' not in all_text(briefing)
    stale, _ = run(h.click({'action': 'request_other_slot'}))
    assert not stale.cards
