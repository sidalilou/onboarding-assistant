"""Contrôle de tenant, adaptateur de stockage SDK et désinstallation (sans importer les SDK)."""

from __future__ import annotations

from typing import Any

import pytest

from agent.assistant import CollectingSink
from agent.hosting.m365_app import identity_from_activity, tenant_from_activity
from agent.identity import IdentityError, UserIdentity
from agent.storage import SdkStorageAdapter
from testkit import COLLABORATOR, make_harness, run

OID = "11111111-1111-4111-8111-111111111111"
TENANT = "aaaaaaaa-0000-4000-8000-000000000001"


def _activity(tenant: str | None = TENANT, *, via_channel_data: bool = False) -> dict[str, Any]:
    activity: dict[str, Any] = {"from": {"id": "u1", "aadObjectId": OID, "name": "Nouvel arrivant"}}
    if tenant and via_channel_data:
        activity["channelData"] = {"tenant": {"id": tenant}}
    elif tenant:
        activity["conversation"] = {"id": "c1", "tenantId": tenant}
    return activity


def test_tenant_is_read_from_conversation_or_channel_data():
    assert tenant_from_activity(_activity()) == TENANT
    assert tenant_from_activity(_activity(via_channel_data=True)) == TENANT
    assert tenant_from_activity(_activity(None)) is None


def test_expected_tenant_matches_case_insensitively():
    identity = identity_from_activity(_activity(), expected_tenant_id=TENANT.upper())
    assert identity.object_id == OID and identity.tenant_id == TENANT


@pytest.mark.parametrize("tenant", ["bbbbbbbb-0000-4000-8000-000000000002", None])
def test_other_or_missing_tenant_is_refused(tenant):
    with pytest.raises(IdentityError):
        identity_from_activity(_activity(tenant), expected_tenant_id=TENANT)


def test_no_tenant_check_when_not_configured():
    assert identity_from_activity(_activity(None)).object_id == OID


def test_missing_object_id_is_refused():
    with pytest.raises(IdentityError):
        UserIdentity.from_activity_sender(None, "x", tenant_id=TENANT)


class FakeSdkStorage:
    """Imite `Storage` du M365 Agents SDK : n'accepte que des objets `StoreItem`-like."""

    def __init__(self) -> None:
        self.data: dict[str, dict[str, Any]] = {}

    async def read(self, keys: list[str], *, target_cls: Any) -> dict[str, Any]:
        return {k: target_cls.from_json_to_store_item(self.data[k]) for k in keys if k in self.data}

    async def write(self, changes: dict[str, Any]) -> None:
        for key, item in changes.items():
            assert not isinstance(item, dict), "le SDK exige un StoreItem, pas un dict"
            self.data[key] = item.store_item_to_json()

    async def delete(self, keys: list[str]) -> None:
        for key in keys:
            self.data.pop(key, None)


def test_sdk_storage_adapter_round_trip_and_delete():
    backend = FakeSdkStorage()
    store = SdkStorageAdapter(backend)
    assert run(store.get("k")) is None
    run(store.set("k", {"a": 1}))
    assert run(store.get("k")) == {"a": 1}
    assert run(store.set_if_absent("k", {"a": 2})) is False
    assert run(store.get("k")) == {"a": 1}
    run(store.delete("k"))
    assert run(store.get("k")) is None and backend.data == {}


def test_uninstallation_forgets_conversation_reference():
    h = make_harness()
    reference = {"conversation": {"id": "conv-1"}, "serviceUrl": "https://example.invalid/"}
    run(h.assistant.on_installation(COLLABORATOR, reference, CollectingSink()))
    run(h.assistant.on_uninstallation(COLLABORATOR))
    key = f"conversation:{COLLABORATOR.object_id}"
    assert run(h.assistant.conversations.get(key)) is None
    again = run(h.assistant.on_installation(COLLABORATOR, reference, CollectingSink()))
    assert again is not None and again.cards


@pytest.mark.parametrize('chat_type,channel,action,allowed', [
    ('personal', 'msteams', 'confirm_calendar_slot', True),
    ('groupChat', 'msteams', 'confirm_calendar_slot', False),
    (None, 'msteams', 'confirm_calendar_slot', False),
    ('personal', 'other', 'confirm_calendar_slot', False),
    ('personal', 'msteams', 'preview_calendar_slot', True),
])
def test_calendar_card_only_passes_writer_to_personal_teams_confirmation(chat_type, channel, action, allowed):
    from types import SimpleNamespace as NS
    from unittest.mock import AsyncMock, Mock
    from agent.hosting.m365_app import register_handlers

    handlers = {}
    def route(key):
        def register(handler):
            handlers[key] = handler
            return handler
        return register
    assistant, factory = NS(on_card_action=AsyncMock(), remember_conversation=AsyncMock()), Mock()
    register_handlers(NS(activity=route, conversation_update=route), assistant, TENANT, calendar_writer_factory=factory)
    activity = _activity()
    activity.update(channelId=channel, value={'action': action, 'draftId': 'sample'})
    activity['conversation']['conversationType'] = chat_type
    context = NS(activity=activity, send_activity=AsyncMock())
    run(handlers['message'](context, None))
    assert assistant.on_card_action.await_count == int(allowed)
    assert factory.call_count == int(allowed and action == 'confirm_calendar_slot')
    if factory.called:
        assert factory.call_args.args[0].object_id == OID


def test_pilot_status_needs_no_user_store_or_notification_sink():
    import json
    from types import SimpleNamespace as NS
    from unittest.mock import AsyncMock
    from agent.config import Settings
    from agent.hosting.server import make_invocations_handler

    reply = run(make_invocations_handler({}, Settings())(NS(json=AsyncMock(return_value={'task': 'pilot_status'}))))
    assert json.loads(reply.body) == {'task': 'pilot_status', 'calendarMode': 'outlook_draft',
                                      'calendarWriterEnabled': False, 'twoProfilePilot': False,
                                      'hrProfile': False, 'copilotBridge': False, 'itsmMode': None,
                                      'orchestrationMode': 'agentic', 'agenticDesks': False,
                                      'newcomerSpace': False, 'newcomerDayOne': None, 'workiqMode': 'toolbox',
                                      'workiqDirect': False}


def test_pilot_reset_clears_case_follow_ups_and_cards_but_keeps_conversations():
    import json
    from types import SimpleNamespace as NS
    from unittest.mock import AsyncMock
    from agent.config import Settings
    from agent.hosting.server import make_invocations_handler

    handler = lambda holder: make_invocations_handler(holder, Settings())(
        NS(json=AsyncMock(return_value={'task': 'pilot_reset'})))
    assert run(handler({})).status_code == 400

    store = {f'{k}:{OID}': {'x': 1} for k in ('welcome', 'notified', 'conversation')}
    store.update({'card:0': {}, 'card:1': {}, 'proactive:index': {'oids': {OID: {}}}})

    class Conversations:
        async def delete(self, key):
            store.pop(key, None)

    pilot = NS(reset=AsyncMock(return_value=True))
    technician = NS(_card_key=lambda slot: f'card:{slot}')
    holder = {'pilot': pilot, 'profiles': NS(employees=frozenset({OID})),
              'conversations': Conversations(), 'technician': technician}
    reply = run(handler(holder))
    assert json.loads(reply.body) == {'task': 'pilot_reset', 'result': {'caseRemoved': True, 'followUpsReset': 1}}
    pilot.reset.assert_awaited_once()
    assert set(store) == {f'conversation:{OID}', 'proactive:index'}


def test_turn_sink_sends_text_only_reply_without_attachments():
    pytest.importorskip("microsoft_agents.activity")
    from agent.assistant import Reply
    from agent.hosting.m365_app import TurnSink

    sent: list[Any] = []

    class _Context:
        streaming_response = None

        async def send_activity(self, activity: Any) -> None:
            sent.append(activity)

    run(TurnSink(_Context()).send(Reply("Brouillon annulé.")))
    assert sent[0].text == "Brouillon annulé." and not sent[0].attachments
