"""Le client HTTP de l'agent est limité aux 7 opérations collaborateur (allow-list stricte)."""

from __future__ import annotations

import uuid

import httpx
import pytest

from agent.identity import IdentityError, ObjectIdHeaderPropagator, UserIdentity
from agent.ticketing_client import ALLOWED_OPERATIONS, OperationNotAllowed, TicketingClient
from mock_api.app import create_app
from mock_api.store import COLLABORATOR_ID, Store, stable_id
from testkit import BASE_URL, COLLABORATOR, POC10_ID, run

POC9 = stable_id("ticket:POC-9")


class Recorder(httpx.AsyncBaseTransport):
    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self.inner = inner
        self.requests: list[httpx.Request] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return await self.inner.handle_async_request(request)


def make_client() -> tuple[TicketingClient, Recorder, Store]:
    store = Store.seeded(rate_limit_per_minute=None)
    recorder = Recorder(httpx.ASGITransport(app=create_app(store)))
    return TicketingClient(BASE_URL, transport=recorder), recorder, store


def test_allow_list_is_exactly_the_seven_collaborator_operations():
    assert set(ALLOWED_OPERATIONS) == {"session", "categories", "tickets", "createRequest", "ticket", "comment",
                                       "respondHandover"}


@pytest.mark.parametrize(
    "operation, kwargs",
    [
        ("people", {}),
        ("updateTask", {"path_params": {"id": POC10_ID, "taskId": POC10_ID}, "body": {"expectedVersion": 1, "done": True}}),
        ("tickets", {"query": {"support": "true"}}),
        ("tickets", {"query": {"assignee": "x"}}),
        ("comment", {"path_params": {"id": POC9}, "body": {"body": "x", "internal": True}}),
        ("comment", {"path_params": {"id": "POC-9"}, "body": {"body": "x"}}),
        # Répondre pour un tiers (accord par téléphone) est réservé aux RH, jamais à l'agent du collaborateur.
        ("respondHandover", {"path_params": {"id": POC10_ID}, "body": {"expectedVersion": 1, "accept": True, "onBehalf": True}}),
        ("proposeHandover", {"path_params": {"id": POC10_ID}, "body": {"expectedVersion": 1}}),
        ("ticket", {"path_params": {"id": "../people"}}),
        ("createRequest", {"body": {"categoryId": POC9, "title": "abc", "description": "d"}, "idempotency_key": "pas-un-uuid"}),
        ("createRequest", {"body": {"categoryId": POC9, "title": "abc", "description": "d", "beneficiaryId": COLLABORATOR_ID}, "idempotency_key": str(uuid.uuid4())}),
    ],
)
def test_forbidden_calls_are_refused_before_any_network_call(operation, kwargs):
    client, recorder, _ = make_client()
    with pytest.raises(OperationNotAllowed):
        run(client.call(COLLABORATOR, operation, **kwargs))
    assert recorder.requests == []


def test_identity_must_be_a_validated_user_identity():
    client, recorder, _ = make_client()
    with pytest.raises(OperationNotAllowed):
        run(client.call("11111111-1111-4111-8111-111111111111", "tickets"))  # type: ignore[arg-type]
    with pytest.raises(IdentityError):
        UserIdentity("POC-10")
    assert recorder.requests == []


def test_object_id_header_is_propagated_and_never_dev_header():
    client, recorder, _ = make_client()
    run(client.tickets(COLLABORATOR))
    request = recorder.requests[-1]
    assert request.headers[ObjectIdHeaderPropagator.header_name] == COLLABORATOR.object_id
    assert "X-Dev-User" not in request.headers
    assert "support" not in str(request.url.query)


def test_ticket_detail_is_sanitized_even_if_api_leaked_internal_items():
    client, _, _ = make_client()
    detail = run(client.ticket(COLLABORATOR, POC10_ID))
    assert detail.get("assistantSummary") is None
    assert all(c.get("visibility") == "public" for c in detail["comments"])
    assert "Note interne" not in str(detail)


def test_writes_send_csrf_token_and_idempotency_key():
    client, recorder, store = make_client()
    key = str(uuid.uuid4())
    created = run(
        client.create_request(
            COLLABORATOR,
            category_id=stable_id("cat:hardware"),
            title="Souris défectueuse",
            description="Le clic droit ne répond plus.",
            idempotency_key=key,
        )
    )
    post = [r for r in recorder.requests if r.method == "POST"][-1]
    assert post.headers["Idempotency-Key"] == key
    assert post.headers["X-CSRF-TOKEN"]
    assert "poc-csrf=" in post.headers.get("cookie", "")
    assert created["reference"] == "POC-11" and created["replayed"] is False
    again = run(
        client.create_request(
            COLLABORATOR,
            category_id=stable_id("cat:hardware"),
            title="Souris défectueuse",
            description="Le clic droit ne répond plus.",
            idempotency_key=key,
        )
    )
    assert again["replayed"] is True and again["reference"] == "POC-11"
    assert store.next_number == 12


def test_long_search_is_truncated_to_contract_limit():
    client, recorder, _ = make_client()
    run(client.tickets(COLLABORATOR, search="é" * 150))
    assert len(recorder.requests[-1].url.params["search"]) == 100
