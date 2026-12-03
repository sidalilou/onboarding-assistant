"""Client HTTP typé de l'API de ticketing, limité aux 7 opérations collaborateur.

Liste blanche stricte (`specs/agent-tools.openapi.json`) :
session, categories, tickets, createRequest, ticket, comment, respondHandover.
Toute autre route, le paramètre `support` et les champs `internal` et `onBehalf` sont refusés
**avant** tout appel réseau. L'identité est ajoutée par un `IdentityPropagator`
à partir de l'activité Teams, jamais à partir d'une saisie utilisateur.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

from .identity import IdentityPropagator, ObjectIdHeaderPropagator, UserIdentity

CSRF_COOKIE = "poc-csrf"
CSRF_HEADER = "X-CSRF-TOKEN"


@dataclass(frozen=True)
class Operation:
    method: str
    path: str
    query: frozenset[str] = frozenset()
    body: frozenset[str] = frozenset()
    required_body: frozenset[str] = frozenset()
    idempotent_create: bool = False


ALLOWED_OPERATIONS: dict[str, Operation] = {
    "session": Operation("GET", "/api/me"),
    "categories": Operation("GET", "/api/categories"),
    "tickets": Operation("GET", "/api/tickets", query=frozenset({"search"})),
    "createRequest": Operation(
        "POST",
        "/api/tickets",
        body=frozenset({"categoryId", "title", "description"}),
        required_body=frozenset({"categoryId", "title", "description"}),
        idempotent_create=True,
    ),
    "ticket": Operation("GET", "/api/tickets/{id}"),
    "comment": Operation("POST", "/api/tickets/{id}/comments", body=frozenset({"body"}), required_body=frozenset({"body"})),
    # Le nouvel arrivant accepte le créneau de remise proposé, ou en demande un autre (jamais pour un tiers).
    "respondHandover": Operation(
        "POST",
        "/api/tickets/{id}/handover/response",
        body=frozenset({"expectedVersion", "accept", "note"}),
        required_body=frozenset({"expectedVersion", "accept"}),
    ),
}

FORBIDDEN_QUERY = frozenset({"support"})
FORBIDDEN_BODY = frozenset({"internal", "onBehalf"})


class OperationNotAllowed(PermissionError):
    """Appel hors liste blanche : refusé localement, aucune requête émise."""


class TicketingError(Exception):
    def __init__(self, status: int, code: str, message: str, retry_after: int | None = None):
        super().__init__(f"{status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message
        self.retry_after = retry_after


def _uuid(value: Any, what: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise OperationNotAllowed(f"{what} doit être un identifiant UUID.") from None


class TicketingClient:
    def __init__(
        self,
        base_url: str,
        propagator: IdentityPropagator | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 10.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.propagator = propagator or ObjectIdHeaderPropagator()
        self.transport = transport
        self.timeout = timeout

    # ------------------------------------------------------------- generic
    def _validate(
        self,
        operation: str,
        path_params: Mapping[str, Any] | None,
        query: Mapping[str, Any] | None,
        body: Mapping[str, Any] | None,
    ) -> tuple[Operation, str]:
        op = ALLOWED_OPERATIONS.get(operation)
        if op is None:
            raise OperationNotAllowed(f"Opération « {operation} » hors liste blanche.")
        query = query or {}
        if FORBIDDEN_QUERY & set(query):
            raise OperationNotAllowed("Le paramètre « support » est interdit à l'agent.")
        unknown_query = set(query) - op.query
        if unknown_query:
            raise OperationNotAllowed(f"Paramètres non autorisés : {sorted(unknown_query)}.")
        if body is not None:
            if FORBIDDEN_BODY & set(body):
                raise OperationNotAllowed("Le champ « internal » est interdit à l'agent.")
            unknown_body = set(body) - op.body
            if unknown_body:
                raise OperationNotAllowed(f"Champs non autorisés : {sorted(unknown_body)}.")
            missing = op.required_body - set(body)
            if missing:
                raise OperationNotAllowed(f"Champs manquants : {sorted(missing)}.")
        elif op.body:
            raise OperationNotAllowed("Corps de requête requis.")
        path = op.path
        if "{id}" in path:
            ticket_id = _uuid((path_params or {}).get("id"), "id")
            path = path.replace("{id}", quote(ticket_id, safe=""))
        return op, path

    @staticmethod
    def _raise_for(response: httpx.Response) -> None:
        if response.status_code < 400:
            return
        code, message = "http_error", response.reason_phrase or "Erreur"
        try:
            payload = response.json()
            if isinstance(payload, dict):
                code = str(payload.get("error") or payload.get("code") or code)
                message = str(payload.get("message") or payload.get("detail") or message)
        except ValueError:
            pass
        retry_after = None
        raw = response.headers.get("Retry-After")
        if raw and raw.isdigit():
            retry_after = int(raw)
        raise TicketingError(response.status_code, code, message, retry_after)

    async def call(
        self,
        identity: UserIdentity,
        operation: str,
        *,
        path_params: Mapping[str, Any] | None = None,
        query: Mapping[str, Any] | None = None,
        body: Mapping[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> Any:
        if not isinstance(identity, UserIdentity):
            raise OperationNotAllowed("Identité utilisateur requise.")
        op, path = self._validate(operation, path_params, query, body)
        headers = {"Accept": "application/json", **self.propagator.headers(identity)}
        if op.idempotent_create:
            headers["Idempotency-Key"] = _uuid(idempotency_key, "Idempotency-Key")
        async with httpx.AsyncClient(base_url=self.base_url, transport=self.transport, timeout=self.timeout) as http:
            if op.method != "GET":
                session = await http.get(ALLOWED_OPERATIONS["session"].path, headers=headers)
                self._raise_for(session)
                token = session.cookies.get(CSRF_COOKIE) or session.json().get("csrfToken")
                if not token:
                    raise TicketingError(400, "csrf", "Jeton anti-falsification indisponible.")
                headers = {**headers, CSRF_HEADER: token, "Cookie": f"{CSRF_COOKIE}={token}"}
            response = await http.request(
                op.method,
                path,
                params=dict(query) if query else None,
                json=dict(body) if body is not None else None,
                headers=headers,
            )
        self._raise_for(response)
        if response.status_code == 204 or not response.content:
            return None
        return response.json()

    # ---------------------------------------------------------- typed API
    async def session(self, identity: UserIdentity) -> dict[str, Any]:
        return await self.call(identity, "session")

    async def categories(self, identity: UserIdentity) -> list[dict[str, Any]]:
        return await self.call(identity, "categories")

    async def tickets(self, identity: UserIdentity, search: str | None = None) -> list[dict[str, Any]]:
        query = {"search": search[:100]} if search else None
        return await self.call(identity, "tickets", query=query)

    async def ticket(self, identity: UserIdentity, ticket_id: str) -> dict[str, Any]:
        detail = await self.call(identity, "ticket", path_params={"id": ticket_id})
        return sanitize_detail(detail)

    async def create_request(
        self, identity: UserIdentity, *, category_id: str, title: str, description: str, idempotency_key: str
    ) -> dict[str, Any]:
        return await self.call(
            identity,
            "createRequest",
            body={"categoryId": category_id, "title": title, "description": description},
            idempotency_key=idempotency_key,
        )

    async def comment(self, identity: UserIdentity, ticket_id: str, body: str) -> None:
        await self.call(identity, "comment", path_params={"id": ticket_id}, body={"body": body})

    async def respond_handover(self, identity: UserIdentity, ticket_id: str, *, expected_version: int, accept: bool,
                               note: str | None = None) -> None:
        body: dict[str, Any] = {"expectedVersion": expected_version, "accept": accept}
        if note:
            body["note"] = note
        await self.call(identity, "respondHandover", path_params={"id": ticket_id}, body=body)


def sanitize_detail(detail: dict[str, Any]) -> dict[str, Any]:
    """Défense en profondeur : retire tout contenu non public, même si l'API en renvoyait."""
    clean = dict(detail)
    clean["assistantSummary"] = None
    clean["comments"] = [c for c in detail.get("comments") or [] if c.get("visibility") == "public"]
    clean["events"] = [e for e in detail.get("events") or [] if e.get("visibility") == "public"]
    return clean
