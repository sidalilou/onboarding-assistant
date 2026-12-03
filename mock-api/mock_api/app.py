"""Bouchon FastAPI de l'API de ticketing (contrat anonymisé, usage local uniquement).

Identité : l'en-tête `X-User-Object-Id` (objectId Entra transmis par la passerelle,
cf. ADR-002) ou, en développement, l'alias `X-Dev-User`
(`collaborateur` | `support` | `autre-collaborateur` | `rh`). Ces en-têtes remplacent
localement l'authentification Windows : le bouchon ne doit jamais être exposé.

Lancement : `uvicorn mock_api.app:app --app-dir mock-api --port 8080`.
Démo hébergée : le conteneur l'embarque sur 127.0.0.1 (`EMBEDDED_MOCK_API=1`) et
`MOCK_USER_ALIASES` associe des objectId réels de testeurs aux comptes fictifs.
"""

from __future__ import annotations

import copy
import json
import os
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from .pilot_case import REFERENCE, TICKET_ID, PilotCase
from .store import OTHER_COLLABORATOR_ID, ApiError, Store, User, parse_user_aliases

MAX_BODY = 65536
CSRF_COOKIE = "poc-csrf"
CSRF_HEADER = "X-CSRF-TOKEN"


def _error(exc: ApiError) -> JSONResponse:
    return JSONResponse({"error": exc.code, "message": exc.message}, status_code=exc.status, headers=exc.headers)


def _uuid(value: str | None, what: str, status: int = 400) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise ApiError(status, "invalid_id", f"{what} invalide.") from None


def _flag(request: Request, name: str) -> bool:
    raw = request.query_params.get(name)
    if raw is None:
        return False
    if raw.lower() in ("true", "1"):
        return True
    if raw.lower() in ("false", "0"):
        return False
    raise ApiError(400, "invalid_query", f"Paramètre {name} invalide.")


def _version(value: Any) -> int:
    if isinstance(value, bool):
        raise ApiError(400, "invalid_version", "expectedVersion invalide.")
    try:
        number = int(str(value))
    except ValueError:
        raise ApiError(400, "invalid_version", "expectedVersion invalide.") from None
    if number < 1:
        raise ApiError(400, "invalid_version", "expectedVersion invalide.")
    return number


def _text(body: dict[str, Any], name: str, min_len: int, max_len: int, required: bool = True) -> str | None:
    value = body.get(name)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not (min_len <= len(value.strip()) and len(value) <= max_len):
        raise ApiError(400, "invalid_input", f"Champ {name} invalide ({min_len}-{max_len} caractères).")
    return value


def _datetime_with_offset(value: Any, name: str) -> datetime:
    if not isinstance(value, str):
        raise ApiError(400, "invalid_input", f"{name} invalide.")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ApiError(400, "invalid_input", f"{name} invalide.") from None
    if parsed.tzinfo is None:
        raise ApiError(400, "invalid_input", f"{name} doit comporter un décalage horaire.")
    return parsed


def create_app(store: Store | None = None, *, pilot: PilotCase | None = None) -> FastAPI:
    app = FastAPI(title="Bouchon API ticketing POC", version="0.1.0")
    if store is None:
        store = Store.seeded()
        store.user_aliases = parse_user_aliases(os.environ.get("MOCK_USER_ALIASES"))
    app.state.store = store

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        return _error(exc)

    def st() -> Store:
        return app.state.store

    @asynccontextmanager
    async def ticket_store(ticket_id: str, *, write: bool = False):
        tid = _uuid(ticket_id, 'id')
        if pilot is not None and tid == TICKET_ID:
            async with pilot.open(st(), write=write) as scope:
                yield scope
            return
        if pilot is not None:
            # Demande ou arrivée créée pendant le pilote, éventuellement par un autre conteneur. Une écriture sur
            # un dossier de référence le copie d'abord dans le stockage partagé (sinon elle resterait locale).
            async with pilot.requests(st(), write=write) as scope:
                if tid not in scope.tickets and write and tid in st().tickets:
                    scope.tickets[tid] = copy.deepcopy(st().tickets[tid])
                if tid in scope.tickets:
                    yield scope
                    return
        yield st()

    def authenticate(request: Request) -> User:
        s = st()
        oid = request.headers.get('X-User-Object-Id')
        if pilot is not None and (not oid or oid.lower() not in s.user_aliases):
            raise ApiError(403, 'not_provisioned', 'Alias explicite requis.')
        user = s.resolve_user(oid, request.headers.get("X-Dev-User"))
        s.request_log.append(
            {"method": request.method, "path": request.url.path, "query": str(request.url.query), "user": user.id}
        )
        s.check_rate(user)
        return user

    async def json_body(request: Request) -> dict[str, Any]:
        raw = await request.body()
        if len(raw) > MAX_BODY:
            raise ApiError(413, "too_large", "Corps de requête trop volumineux.")
        try:
            body = json.loads(raw or b"null")
        except (ValueError, UnicodeDecodeError):
            raise ApiError(400, "invalid_json", "JSON invalide.") from None
        if not isinstance(body, dict):
            raise ApiError(400, "invalid_input", "Objet JSON attendu.")
        return body

    def csrf(request: Request, user: User) -> None:
        st().check_csrf(user, request.headers.get(CSRF_HEADER), request.cookies.get(CSRF_COOKIE))

    def idempotency_key(request: Request) -> str:
        return _uuid(request.headers.get("Idempotency-Key"), "Idempotency-Key")

    @app.get("/api/me")
    async def me(request: Request) -> JSONResponse:
        user = authenticate(request)
        session = st().session(user)
        response = JSONResponse(session)
        response.set_cookie(CSRF_COOKIE, session["csrfToken"], httponly=True, samesite="strict")
        return response

    @app.get("/api/categories")
    async def categories(request: Request) -> list[dict[str, Any]]:
        authenticate(request)
        return st().categories

    @app.get("/api/people")
    async def people(request: Request) -> list[dict[str, Any]]:
        return st().people(authenticate(request))

    @app.get("/api/tickets")
    async def list_tickets(request: Request) -> list[dict[str, Any]]:
        user = authenticate(request)
        search = request.query_params.get("search")
        if search is not None and len(search) > 100:
            raise ApiError(400, "invalid_query", "Recherche limitée à 100 caractères.")
        support = _flag(request, 'support')
        rows = st().list_tickets(user, support, search)
        if pilot is not None and (user.can_support or user.is_hr or user.id == OTHER_COLLABORATOR_ID):
            async with pilot.open(st()) as scope:
                rows += scope.list_tickets(user, support, search)
        if pilot is not None:
            async with pilot.requests(st()) as scope:
                shared = scope.list_tickets(user, support, search)
            # La copie partagée d'un dossier de référence remplace sa version locale.
            ids = {r['id'] for r in shared}
            rows = [r for r in rows if r['id'] not in ids] + shared
            rows.sort(key=lambda r: r['updatedAt'], reverse=True)
        return rows[:150]

    @app.post("/api/tickets")
    async def create_request(request: Request) -> JSONResponse:
        user = authenticate(request)
        csrf(request, user)
        key = idempotency_key(request)
        body = await json_body(request)
        category_id = _uuid(body.get("categoryId"), "categoryId")
        title = _text(body, "title", 3, 200)
        description = _text(body, "description", 1, 8000)
        if pilot is not None:
            # Persistée dans le stockage partagé : le support la voit quel que soit son conteneur.
            async with pilot.requests(st(), write=True) as scope:
                result, replayed = scope.create_request(user, key, category_id, title, description)
        else:
            result, replayed = st().create_request(user, key, category_id, title, description)
        return JSONResponse(result, status_code=200 if replayed else 201)

    @app.get("/api/tickets/{ticket_id}")
    async def ticket_detail(ticket_id: str, request: Request) -> dict[str, Any]:
        user = authenticate(request)
        async with ticket_store(ticket_id) as scope:
            return scope.ticket_detail(user, _uuid(ticket_id, "id"), _flag(request, "support"))

    @app.patch("/api/tickets/{ticket_id}")
    async def update_ticket(ticket_id: str, request: Request) -> Response:
        user = authenticate(request)
        csrf(request, user)
        body = await json_body(request)
        async with ticket_store(ticket_id, write=True) as scope:
            scope.update_ticket(user, _uuid(ticket_id, 'id'), _version(body.get('expectedVersion')),
                                body.get('status'), body.get('priority'), bool(body.get('takeOwnership', False)))
        return Response(status_code=204)

    @app.post("/api/tickets/{ticket_id}/comments")
    async def add_comment(ticket_id: str, request: Request) -> Response:
        user = authenticate(request)
        csrf(request, user)
        body = await json_body(request)
        text = _text(body, "body", 1, 8000)
        internal = body.get("internal", False)
        if not isinstance(internal, bool):
            raise ApiError(400, "invalid_input", "internal doit être booléen.")
        async with ticket_store(ticket_id, write=True) as scope:
            scope.add_comment(user, _uuid(ticket_id, "id"), text, internal, _flag(request, "support"))
        return Response(status_code=204)

    @app.post("/api/onboarding")
    async def create_onboarding(request: Request) -> JSONResponse:
        user = authenticate(request)
        csrf(request, user)
        key = idempotency_key(request)
        body = await json_body(request)
        name = _text(body, "name", 2, 160)
        try:
            arrival = date.fromisoformat(str(body.get("arrivalDate")))
        except ValueError:
            raise ApiError(400, "invalid_input", "arrivalDate invalide.") from None
        if not 2020 <= arrival.year <= 2100:
            raise ApiError(400, "invalid_input", "arrivalDate hors plage.")
        payload = {
            "name": name,
            "arrivalDate": arrival.isoformat(),
            "department": body.get("department"),
            "location": body.get("location"),
            "arrivingUserId": _uuid(body["arrivingUserId"], "arrivingUserId") if body.get("arrivingUserId") else None,
            "managerId": _uuid(body["managerId"], "managerId") if body.get("managerId") else None,
        }
        if pilot is not None and payload['arrivingUserId'] == OTHER_COLLABORATOR_ID:
            async with pilot.open(st(), write=True) as scope:
                result, replayed = scope.create_onboarding(user, key, payload, reserved_reference=REFERENCE)
        elif pilot is not None:
            # Toute autre arrivée déclarée pendant le pilote : stockage partagé, visible de tous les conteneurs.
            async with pilot.requests(st(), write=True) as scope:
                result, replayed = scope.create_onboarding(user, key, payload)
        else:
            result, replayed = st().create_onboarding(user, key, payload)
        return JSONResponse(result, status_code=200 if replayed else 201)

    @app.patch("/api/tickets/{ticket_id}/tasks/{task_id}")
    async def update_task(ticket_id: str, task_id: str, request: Request) -> Response:
        user = authenticate(request)
        csrf(request, user)
        body = await json_body(request)
        done = body.get("done")
        if not isinstance(done, bool):
            raise ApiError(400, "invalid_input", "done doit être booléen.")
        async with ticket_store(ticket_id, write=True) as scope:
            scope.update_task(user, _uuid(ticket_id, 'ticketId'), _uuid(task_id, 'taskId'),
                              _version(body.get('expectedVersion')), done)
        return Response(status_code=204)

    @app.post("/api/tickets/{ticket_id}/handover")
    async def propose_handover(ticket_id: str, request: Request) -> Response:
        user = authenticate(request)
        csrf(request, user)
        body = await json_body(request)
        async with ticket_store(ticket_id, write=True) as scope:
            scope.propose_handover(user, _uuid(ticket_id, 'id'), _version(body.get('expectedVersion')),
                                   _datetime_with_offset(body.get('startAt'), 'startAt'),
                                   _datetime_with_offset(body.get('endAt'), 'endAt'))
        return Response(status_code=204)

    @app.post("/api/tickets/{ticket_id}/handover/response")
    async def respond_handover(ticket_id: str, request: Request) -> Response:
        user = authenticate(request)
        csrf(request, user)
        body = await json_body(request)
        accept, on_behalf = body.get("accept"), body.get("onBehalf", False)
        if not isinstance(accept, bool) or not isinstance(on_behalf, bool):
            raise ApiError(400, "invalid_input", "accept et onBehalf doivent être booléens.")
        note = _text(body, "note", 1, 300, required=False)
        async with ticket_store(ticket_id, write=True) as scope:
            scope.respond_handover(user, _uuid(ticket_id, 'id'), _version(body.get('expectedVersion')), accept,
                                   ' '.join(note.split()) if note else None, on_behalf)
        return Response(status_code=204)

    @app.get("/api/health/ready")
    async def ready(request: Request) -> dict[str, str]:
        user = authenticate(request)
        st().require_support(user, True)
        return {"status": "ready"}

    return app


app = create_app()
