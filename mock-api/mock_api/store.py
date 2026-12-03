"""Stockage mémoire du bouchon de l'API de ticketing (données fictives du POC).

Le bouchon reproduit les règles métier du contrat anonymisé
(`specs/ticketing-api.anonymized.openapi.json`) sans base de données :
périmètre collaborateur / support, idempotence des créations, versions
optimistes, notes internes invisibles en vue collaborateur.
"""

from __future__ import annotations

import copy
import hashlib
import json
import secrets
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

_NS = uuid.UUID("6f1c1d1e-5a0b-4c3d-8e9f-0a1b2c3d4e5f")


def stable_id(name: str) -> str:
    return str(uuid.uuid5(_NS, name))


COLLABORATOR_ID = "11111111-1111-4111-8111-111111111111"
SUPPORT_ID = "22222222-2222-4222-8222-222222222222"
OTHER_COLLABORATOR_ID = "33333333-3333-4333-8333-333333333333"
# Extension proposée du contrat : profil RH (déclare et suit les arrivées, sans droit technicien).
HR_ID = "44444444-4444-4444-8444-444444444444"
SUPPORT_TEAM_ID = stable_id("team:support")

# Alias de développement (en-tête X-Dev-User) -> objectId Entra fictif.
# Remplace localement l'authentification Windows / la passerelle (ADR-002).
DEV_USERS: dict[str, str] = {
    "collaborateur": COLLABORATOR_ID,
    "support": SUPPORT_ID,
    "autre-collaborateur": OTHER_COLLABORATOR_ID,
    "rh": HR_ID,
}

def parse_user_aliases(spec: str | None) -> dict[str, str]:
    """Analyse `MOCK_USER_ALIASES` : "<objectId|*>=<alias DEV_USERS|objectId fictif>,...".

    Sert uniquement à la démo hébergée (testeurs réels -> dossiers fictifs) ;
    vide par défaut, donc sans effet sur les tests et le lancement local.
    """
    aliases: dict[str, str] = {}
    for item in (spec or "").split(","):
        if not item.strip():
            continue
        source, sep, target = item.partition("=")
        source, target = source.strip().lower(), target.strip().lower()
        if not sep or not source or not target:
            raise ValueError(f"Alias invalide : {item!r}")
        if source in aliases:
            raise ValueError('Un même identifiant ne peut pas avoir deux alias.')
        aliases[source] = DEV_USERS.get(target, target)
    return aliases


# Ordre du parcours : la charte se signe le jour de la remise, sur le poste remis (pas avant).
TASK_TEMPLATE: list[tuple[str, str]] = [
    ("account", "Création du compte"),
    ("hardware", "Préparation du matériel"),
    ("software", "Installation des logiciels"),
    ("pc_handover", "Remise du PC"),
    ("charter", "Signature de la charte informatique"),
]

TASK_DONE = "done"
TASK_TODO = "todo"
HANDOVER_NONE = "none"
HANDOVER_PROPOSED = "proposed"
# Réponse au créneau proposé : par le nouvel arrivant, ou par les RH pour lui (accord obtenu par téléphone).
HANDOVER_ACCEPTED = "accepted"
HANDOVER_DECLINED = "declined"
HANDOVER_ACCEPTED_MARK = "Créneau de remise accepté"
HANDOVER_DECLINED_MARK = "Autre créneau demandé"
MAX_HANDOVER = timedelta(hours=4)


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, headers: dict[str, str] | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers or {}


@dataclass(frozen=True)
class User:
    id: str
    name: str
    roles: tuple[str, ...]

    @property
    def can_support(self) -> bool:
        return "support" in self.roles

    @property
    def is_hr(self) -> bool:
        return "hr" in self.roles

    @property
    def can_declare_arrival(self) -> bool:
        return self.can_support or self.is_hr


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


@dataclass
class Store:
    users: dict[str, User] = field(default_factory=dict)
    categories: list[dict[str, Any]] = field(default_factory=list)
    tickets: dict[str, dict[str, Any]] = field(default_factory=dict)
    next_number: int = 11
    rate_limit_per_minute: int | None = 100
    csrf_tokens: dict[str, str] = field(default_factory=dict)
    idempotency: dict[tuple[str, str, str], tuple[str, dict[str, Any]]] = field(default_factory=dict)
    request_log: list[dict[str, Any]] = field(default_factory=list)
    _hits: dict[str, list[float]] = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock)
    _event_seq: int = 100
    # Démo hébergée : objectId Entra réel -> objectId fictif ("*" = tout compte inconnu).
    user_aliases: dict[str, str] = field(default_factory=dict)

    # ------------------------------------------------------------------ seed
    @classmethod
    def seeded(cls, rate_limit_per_minute: int | None = 100) -> "Store":
        store = cls(rate_limit_per_minute=rate_limit_per_minute)
        for user in (
            User(COLLABORATOR_ID, "Collaborateur POC", ("employee",)),
            User(SUPPORT_ID, "Support POC", ("employee", "support")),
            User(OTHER_COLLABORATOR_ID, "Autre collaborateur POC", ("employee",)),
            User(HR_ID, "RH POC", ("employee", "hr")),
        ):
            store.users[user.id] = user
        store.categories = [
            {"id": stable_id("cat:onboarding"), "code": "ONBOARDING", "label": "Arrivée d'un collaborateur", "kind": "onboarding"},
            {"id": stable_id("cat:workstation"), "code": "WORKSTATION", "label": "Poste de travail", "kind": "request"},
            {"id": stable_id("cat:hardware"), "code": "HARDWARE", "label": "Matériel", "kind": "request"},
            {"id": stable_id("cat:question"), "code": "QUESTION", "label": "Question / information", "kind": "request"},
        ]
        t0 = datetime(2026, 11, 2, 8, 0, tzinfo=timezone.utc)

        # POC-10 : dossier d'arrivée du collaborateur, 2/5, créneau proposé.
        poc10 = store._new_ticket(
            reference="POC-10",
            title="Arrivée de Collaborateur POC",
            kind="onboarding",
            category=store.category_by_code("ONBOARDING"),
            requester=store.users[SUPPORT_ID],
            beneficiary=store.users[COLLABORATOR_ID],
            description="Dossier d'arrivée fictif utilisé pour le premier jalon.",
            created_at=t0,
        )
        poc10["ticket"]["status"] = "in_progress"
        poc10["ticket"]["arrivalDate"] = "2026-12-01"
        poc10["assistantSummary"] = "Résumé interne réservé au support."
        poc10["onboarding"] = {
            "id": stable_id("onb:POC-10"),
            "name": "Collaborateur POC",
            "arrivalDate": "2026-12-01",
            "department": "Direction fictive",
            "location": "Site fictif - bâtiment A",
            "status": "in_progress",
            "version": 1,
            "handoverStartAt": "2026-12-01T09:30:00Z",
            "handoverEndAt": "2026-12-01T10:00:00Z",
            "handoverStatus": HANDOVER_PROPOSED,
            "handoverAnsweredBy": None,
        }
        poc10["tasks"] = store._make_tasks("POC-10", done_keys={"account", "hardware"}, at=t0)
        poc10["comments"] = [
            store._comment("Support POC", "public", "Votre matériel est prêt.", t0 + timedelta(days=1)),
            store._comment("Support POC", "internal", "Note interne : vérifier la licence avant remise.", t0 + timedelta(days=1)),
        ]
        poc10["events"] += [
            store._event("handover_proposed", "public", "Support POC", t0 + timedelta(days=2)),
            store._event("internal_note", "internal", "Support POC", t0 + timedelta(days=2)),
        ]
        store._recount(poc10)

        # POC-9 : demande du collaborateur avec une note interne.
        poc9 = store._new_ticket(
            reference="POC-9",
            title="Écran secondaire non détecté",
            kind="request",
            category=store.category_by_code("HARDWARE"),
            requester=store.users[COLLABORATOR_ID],
            beneficiary=store.users[COLLABORATOR_ID],
            description="Mon second écran n'est pas détecté.",
            created_at=t0 + timedelta(days=3),
        )
        poc9["assistantSummary"] = "Résumé interne réservé au support."
        poc9["comments"] = [
            store._comment("Support POC", "public", "Nous passons demain matin.", t0 + timedelta(days=3, hours=2)),
            store._comment("Support POC", "internal", "Note interne : câble défectueux probable.", t0 + timedelta(days=3, hours=2)),
        ]

        # POC-8 : appartient à un autre collaborateur (hors périmètre).
        store._new_ticket(
            reference="POC-8",
            title="Demande d'un autre collaborateur",
            kind="request",
            category=store.category_by_code("QUESTION"),
            requester=store.users[OTHER_COLLABORATOR_ID],
            beneficiary=store.users[OTHER_COLLABORATOR_ID],
            description="Hors périmètre du collaborateur.",
            created_at=t0 + timedelta(days=1),
        )
        return store

    # --------------------------------------------------------------- helpers
    def category_by_code(self, code: str) -> dict[str, Any]:
        return next(c for c in self.categories if c["code"] == code)

    def category_by_id(self, category_id: str) -> dict[str, Any] | None:
        return next((c for c in self.categories if c["id"] == category_id), None)

    def ticket_by_reference(self, reference: str) -> dict[str, Any] | None:
        return next((t for t in self.tickets.values() if t["ticket"]["reference"] == reference), None)

    def _next_event_id(self) -> int:
        self._event_seq += 1
        return self._event_seq

    def _event(self, type_: str, visibility: str, actor: str, at: datetime) -> dict[str, Any]:
        return {"id": self._next_event_id(), "type": type_, "visibility": visibility, "actor": actor, "at": iso(at)}

    @staticmethod
    def _comment(author: str, visibility: str, body: str, at: datetime) -> dict[str, Any]:
        return {"id": str(uuid.uuid4()), "author": author, "visibility": visibility, "body": body, "createdAt": iso(at)}

    @staticmethod
    def _make_tasks(scope: str, done_keys: set[str], at: datetime) -> list[dict[str, Any]]:
        tasks = []
        for position, (key, label) in enumerate(TASK_TEMPLATE, start=1):
            done = key in done_keys
            tasks.append(
                {
                    "id": stable_id(f"task:{scope}:{key}"),
                    "key": key,
                    "label": label,
                    "position": position,
                    "required": True,
                    "status": TASK_DONE if done else TASK_TODO,
                    "completedAt": iso(at) if done else None,
                    "version": 1,
                }
            )
        return tasks

    def _new_ticket(
        self,
        *,
        reference: str,
        title: str,
        kind: str,
        category: dict[str, Any],
        requester: User,
        beneficiary: User,
        description: str,
        created_at: datetime,
        ticket_id: str | None = None,
    ) -> dict[str, Any]:
        ticket_id = ticket_id or stable_id(f"ticket:{reference}")
        record = {
            "ticket": {
                "id": ticket_id,
                "reference": reference,
                "title": title,
                "kind": kind,
                "status": "new",
                "priority": "normal",
                "requesterId": requester.id,
                "beneficiaryId": beneficiary.id,
                "teamId": SUPPORT_TEAM_ID,
                "assigneeId": None,
                "requester": requester.name,
                "assignee": None,
                "createdAt": iso(created_at),
                "updatedAt": iso(created_at),
                "version": 1,
                "category": category["label"],
                "done": 0,
                "total": 0,
                "arrivalDate": None,
            },
            "description": description,
            "assistantSummary": None,
            "onboarding": None,
            "tasks": [],
            "comments": [],
            "events": [self._event("created", "public", requester.name, created_at)],
        }
        self.tickets[ticket_id] = record
        return record

    @staticmethod
    def _recount(record: dict[str, Any]) -> None:
        tasks = record["tasks"]
        record["ticket"]["done"] = sum(1 for t in tasks if t["status"] == TASK_DONE)
        record["ticket"]["total"] = len(tasks)

    @staticmethod
    def _touch(record: dict[str, Any]) -> None:
        record["ticket"]["version"] += 1
        record["ticket"]["updatedAt"] = iso(utcnow())

    # ------------------------------------------------------------ security
    def resolve_user(self, object_id: str | None, dev_user: str | None) -> User:
        if not object_id and not dev_user:
            raise ApiError(401, "unauthenticated", "Identité absente.")
        if not object_id:
            object_id = DEV_USERS.get((dev_user or "").strip().lower())
            if object_id is None:
                raise ApiError(403, "not_provisioned", "Compte non provisionné.")
        key = object_id.strip().lower()
        user = self.users.get(key)
        if user is None:
            alias = self.user_aliases.get(key) or self.user_aliases.get("*")
            user = self.users.get(alias) if alias else None
        if user is None:
            raise ApiError(403, "not_provisioned", "Compte non provisionné.")
        return user

    def check_rate(self, user: User) -> None:
        if self.rate_limit_per_minute is None:
            return
        now = time.monotonic()
        with self._lock:
            hits = [h for h in self._hits.get(user.id, []) if now - h < 60]
            if len(hits) >= self.rate_limit_per_minute:
                retry = max(1, int(60 - (now - hits[0])) + 1)
                self._hits[user.id] = hits
                raise ApiError(429, "rate_limited", "Trop de requêtes.", {"Retry-After": str(retry)})
            hits.append(now)
            self._hits[user.id] = hits

    def csrf_token_for(self, user: User) -> str:
        with self._lock:
            token = self.csrf_tokens.get(user.id)
            if token is None:
                token = secrets.token_urlsafe(24)
                self.csrf_tokens[user.id] = token
            return token

    def check_csrf(self, user: User, header: str | None, cookie: str | None) -> None:
        expected = self.csrf_tokens.get(user.id)
        if not expected or not header or not cookie or header != cookie or header != expected:
            raise ApiError(400, "csrf", "Jeton anti-falsification invalide.")

    @staticmethod
    def require_support(user: User, support: bool) -> None:
        if support and not user.can_support:
            raise ApiError(403, "forbidden", "Rôle support requis.")

    # ------------------------------------------------------------- queries
    def session(self, user: User) -> dict[str, Any]:
        return {
            "id": user.id,
            "name": user.name,
            "roles": list(user.roles),
            "canSupport": user.can_support,
            "canDeclareArrival": user.can_declare_arrival,
            "canFollowArrivals": user.is_hr,
            "csrfToken": self.csrf_token_for(user),
        }

    def people(self, user: User) -> list[dict[str, Any]]:
        if not user.can_declare_arrival:
            raise ApiError(403, "forbidden", "Rôle support ou RH requis.")
        return [{"id": u.id, "name": u.name} for u in self.users.values()]

    def _visible(self, user: User, record: dict[str, Any], support: bool) -> bool:
        if support:
            return True
        t = record["ticket"]
        # Les RH suivent tous les dossiers d'arrivée, en vue publique (jamais les notes internes ni les demandes).
        return user.id in (t["requesterId"], t["beneficiaryId"]) or (user.is_hr and t["kind"] == "onboarding")

    def _get_visible(self, user: User, ticket_id: str, support: bool) -> dict[str, Any]:
        record = self.tickets.get(ticket_id)
        if record is None or not self._visible(user, record, support):
            raise ApiError(404, "not_found", "Demande introuvable.")
        return record

    def list_tickets(self, user: User, support: bool, search: str | None) -> list[dict[str, Any]]:
        self.require_support(user, support)
        needle = (search or "").strip().lower()
        with self._lock:
            rows = [
                copy.deepcopy(r["ticket"])
                for r in self.tickets.values()
                if self._visible(user, r, support)
                and (
                    not needle
                    or needle in r["ticket"]["reference"].lower()
                    or needle in r["ticket"]["title"].lower()
                )
            ]
        rows.sort(key=lambda r: r["updatedAt"], reverse=True)
        return rows[:150]

    def ticket_detail(self, user: User, ticket_id: str, support: bool) -> dict[str, Any]:
        self.require_support(user, support)
        with self._lock:
            record = copy.deepcopy(self._get_visible(user, ticket_id, support))
        if not support:
            record["assistantSummary"] = None
            record["comments"] = [c for c in record["comments"] if c["visibility"] == "public"]
            record["events"] = [e for e in record["events"] if e["visibility"] == "public"]
        return record

    # ----------------------------------------------------------- commands
    def _idempotent(self, user: User, scope: str, key: str, payload: dict[str, Any], create) -> tuple[dict[str, Any], bool]:
        fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
        with self._lock:
            existing = self.idempotency.get((user.id, scope, key))
            if existing is not None:
                if existing[0] != fingerprint:
                    raise ApiError(409, "idempotency_conflict", "Clé d'idempotence réutilisée avec un autre contenu.")
                return {**existing[1], "replayed": True}, True
            result = create()
            self.idempotency[(user.id, scope, key)] = (fingerprint, result)
            return {**result, "replayed": False}, False

    def create_request(self, user: User, key: str, category_id: str, title: str, description: str) -> tuple[dict[str, Any], bool]:
        category = self.category_by_id(category_id)
        if category is None:
            raise ApiError(400, "invalid_category", "Catégorie inconnue.")
        if category["kind"] == "onboarding":
            raise ApiError(400, "onboarding_category", "Les arrivées passent par la déclaration dédiée du support.")

        def create() -> dict[str, Any]:
            reference = f"POC-{self.next_number}"
            self.next_number += 1
            record = self._new_ticket(
                reference=reference,
                title=title,
                kind="request",
                category=category,
                requester=user,
                beneficiary=user,
                description=description,
                created_at=utcnow(),
                ticket_id=str(uuid.uuid4()),
            )
            return {"id": record["ticket"]["id"], "reference": reference}

        payload = {"categoryId": category_id, "title": title, "description": description}
        return self._idempotent(user, "createRequest", key, payload, create)

    def add_comment(self, user: User, ticket_id: str, body: str, internal: bool, support: bool) -> None:
        self.require_support(user, support)
        if internal and not support:
            raise ApiError(403, "forbidden", "Les notes internes exigent le mode support.")
        with self._lock:
            record = self._get_visible(user, ticket_id, support)
            visibility = "internal" if internal else "public"
            now = utcnow()
            record["comments"].append(self._comment(user.name, visibility, body, now))
            record["events"].append(self._event("comment_added", visibility, user.name, now))
            self._touch(record)

    def update_ticket(self, user: User, ticket_id: str, expected_version: int, status: str | None, priority: str | None, take_ownership: bool) -> None:
        self.require_support(user, True)
        with self._lock:
            record = self._get_visible(user, ticket_id, True)
            t = record["ticket"]
            if t["version"] != expected_version:
                raise ApiError(409, "stale_version", "Version obsolète.")
            if status:
                t["status"] = status
            if priority:
                t["priority"] = priority
            if take_ownership:
                t["assigneeId"], t["assignee"] = user.id, user.name
            record["events"].append(self._event("updated", "public", user.name, utcnow()))
            self._touch(record)

    def update_task(self, user: User, ticket_id: str, task_id: str, expected_version: int, done: bool) -> None:
        self.require_support(user, True)
        with self._lock:
            record = self._get_visible(user, ticket_id, True)
            task = next((t for t in record["tasks"] if t["id"] == task_id), None)
            if task is None:
                raise ApiError(404, "not_found", "Étape introuvable.")
            if task["version"] != expected_version:
                raise ApiError(409, "stale_version", "Version obsolète.")
            now = utcnow()
            task["status"] = TASK_DONE if done else TASK_TODO
            task["completedAt"] = iso(now) if done else None
            task["version"] += 1
            self._recount(record)
            record["events"].append(self._event("task_completed" if done else "task_reopened", "public", user.name, now))
            self._touch(record)

    def propose_handover(self, user: User, ticket_id: str, expected_version: int, start: datetime, end: datetime) -> None:
        # Les RH pilotent la réunion de remise ; le support garde ce droit (repli sans profil RH).
        if not user.can_declare_arrival:
            raise ApiError(403, "forbidden", "Rôle support ou RH requis.")
        if end <= start:
            raise ApiError(400, "invalid_slot", "La fin doit suivre le début.")
        if end - start > MAX_HANDOVER:
            raise ApiError(400, "invalid_slot", "Le créneau ne peut dépasser 4 heures.")
        with self._lock:
            record = self._get_visible(user, ticket_id, user.can_support)
            onboarding = record["onboarding"]
            if onboarding is None:
                raise ApiError(404, "not_found", "Aucun dossier d'arrivée.")
            if onboarding["version"] != expected_version:
                raise ApiError(409, "stale_version", "Version obsolète.")
            onboarding["handoverStartAt"] = iso(start)
            onboarding["handoverEndAt"] = iso(end)
            onboarding["handoverStatus"] = HANDOVER_PROPOSED
            onboarding["handoverAnsweredBy"] = None
            onboarding["version"] += 1
            record["events"].append(self._event("handover_proposed", "public", user.name, utcnow()))
            self._touch(record)

    def respond_handover(self, user: User, ticket_id: str, expected_version: int, accept: bool, note: str | None,
                         on_behalf: bool) -> None:
        """Réponse au créneau proposé : le nouvel arrivant, ou les RH pour lui (`on_behalf`, accord oral)."""
        with self._lock:
            record = self._get_visible(user, ticket_id, False)
            ticket, onboarding = record["ticket"], record["onboarding"]
            if onboarding is None:
                raise ApiError(404, "not_found", "Aucun dossier d'arrivée.")
            if on_behalf:
                if not user.is_hr:
                    raise ApiError(403, "forbidden", "Seules les RH répondent pour le nouvel arrivant.")
            elif user.id != ticket["beneficiaryId"]:
                raise ApiError(403, "forbidden", "Seul le nouvel arrivant répond au créneau proposé.")
            if onboarding.get("handoverStatus") != HANDOVER_PROPOSED:
                raise ApiError(409, "no_proposal", "Aucun créneau en attente de réponse.")
            if onboarding["version"] != expected_version:
                raise ApiError(409, "stale_version", "Version obsolète.")
            now = utcnow()
            onboarding["handoverStatus"] = HANDOVER_ACCEPTED if accept else HANDOVER_DECLINED
            onboarding["handoverAnsweredBy"] = "hr" if on_behalf else "newcomer"
            onboarding["version"] += 1
            who = "par les RH pour le nouvel arrivant (accord obtenu par téléphone)" if on_behalf else \
                "par le nouvel arrivant"
            body = f"{HANDOVER_ACCEPTED_MARK if accept else HANDOVER_DECLINED_MARK} {who}"
            if note:
                body += f" : {note}"
            record["comments"].append(self._comment(user.name, "public", body, now))
            record["events"].append(self._event("handover_accepted" if accept else "handover_declined", "public",
                                                user.name, now))
            self._touch(record)

    def create_onboarding(self, user: User, key: str, payload: dict[str, Any], *, reserved_reference: str | None = None) -> tuple[dict[str, Any], bool]:
        if not user.can_declare_arrival:
            raise ApiError(403, "forbidden", "Rôle support ou RH requis.")
        for field_name in ("arrivingUserId", "managerId"):
            value = payload.get(field_name)
            if value is not None and value not in self.users:
                raise ApiError(400, "invalid_person", f"{field_name} inconnu.")

        def create() -> dict[str, Any]:
            reference = reserved_reference or f"POC-{self.next_number}"
            if reserved_reference and self.ticket_by_reference(reserved_reference):
                raise ApiError(409, 'already_declared', 'Cette arrivée a déjà été déclarée.')
            self.next_number += 1
            arriving = self.users.get(payload.get("arrivingUserId") or "", user)
            now = utcnow()
            record = self._new_ticket(
                reference=reference,
                title=f"Arrivée de {payload['name']}",
                kind="onboarding",
                category=self.category_by_code("ONBOARDING"),
                requester=user,
                beneficiary=arriving,
                description=f"Arrivée prévue le {payload['arrivalDate']}.",
                created_at=now,
                ticket_id=stable_id('ticket:' + reference) if reserved_reference else str(uuid.uuid4()),
            )
            record["ticket"]["arrivalDate"] = payload["arrivalDate"]
            record["onboarding"] = {
                "id": str(uuid.uuid4()),
                "name": payload["name"],
                "arrivalDate": payload["arrivalDate"],
                "department": payload.get("department"),
                "location": payload.get("location"),
                "status": "new",
                "version": 1,
                "handoverStartAt": None,
                "handoverEndAt": None,
                "handoverStatus": HANDOVER_NONE,
                "handoverAnsweredBy": None,
            }
            record["tasks"] = self._make_tasks(reference, set(), now)
            self._recount(record)
            return {"id": record["ticket"]["id"], "reference": reference}

        return self._idempotent(user, "createOnboarding", key, payload, create)
