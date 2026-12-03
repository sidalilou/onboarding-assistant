"""Le bouchon respecte les règles du contrat anonymisé (sécurité, idempotence, versions)."""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from mock_api.app import create_app
from mock_api.store import Store, parse_user_aliases, stable_id

POC8 = stable_id("ticket:POC-8")
POC9 = stable_id("ticket:POC-9")
POC10 = stable_id("ticket:POC-10")
WORKSTATION = stable_id("cat:workstation")
ONBOARDING = stable_id("cat:onboarding")


def client(user: str | None = "collaborateur", store: Store | None = None) -> TestClient:
    headers = {"X-Dev-User": user} if user else {}
    return TestClient(create_app(store or Store.seeded(rate_limit_per_minute=None)), headers=headers)


def csrf(c: TestClient) -> dict[str, str]:
    return {"X-CSRF-TOKEN": c.get("/api/me").json()["csrfToken"]}


def create(c: TestClient, key: str, title: str = "Installer un logiciel", headers: dict[str, str] | None = None):
    return c.post(
        "/api/tickets",
        json={"categoryId": WORKSTATION, "title": title, "description": "Besoin d'un outil de dessin."},
        headers={"Idempotency-Key": key, **(headers if headers is not None else csrf(c))},
    )


def test_authentication_required_and_unknown_user_forbidden():
    assert client(None).get("/api/me").status_code == 401
    response = client("inconnu").get("/api/me")
    assert response.status_code == 403 and response.json()["error"] == "not_provisioned"


def test_object_id_header_identifies_user():
    c = TestClient(create_app(Store.seeded(rate_limit_per_minute=None)))
    me = c.get("/api/me", headers={"X-User-Object-Id": "11111111-1111-4111-8111-111111111111"})
    assert me.status_code == 200 and me.json()["canSupport"] is False


def test_collaborator_sees_only_own_tickets():
    refs = {t["reference"] for t in client().get("/api/tickets").json()}
    assert {"POC-9", "POC-10"} <= refs and "POC-8" not in refs
    assert client().get(f"/api/tickets/{POC8}").status_code == 404


def test_support_flag_requires_support_role():
    c = client()
    assert c.get("/api/tickets", params={"support": "true"}).status_code == 403
    assert c.get(f"/api/tickets/{POC10}", params={"support": "true"}).status_code == 403
    assert client("support").get("/api/tickets", params={"support": "true"}).status_code == 200


def test_internal_content_hidden_from_collaborator():
    detail = client().get(f"/api/tickets/{POC10}").json()
    assert detail["assistantSummary"] is None
    assert all(c["visibility"] == "public" for c in detail["comments"])
    assert all(e["visibility"] == "public" for e in detail["events"])
    assert "Note interne" not in str(detail)
    support_view = client("support").get(f"/api/tickets/{POC10}", params={"support": "true"}).json()
    assert any(c["visibility"] == "internal" for c in support_view["comments"])


def test_poc10_seed_matches_first_milestone():
    detail = client().get(f"/api/tickets/{POC10}").json()
    assert (detail["ticket"]["done"], detail["ticket"]["total"]) == (2, 5)
    assert detail["onboarding"]["handoverStatus"] == "proposed"


def test_csrf_required_for_writes():
    c = client()
    response = create(c, str(uuid.uuid4()), headers={})
    assert response.status_code == 400 and response.json()["error"] == "csrf"
    response = create(c, str(uuid.uuid4()), headers={"X-CSRF-TOKEN": "faux"})
    assert response.status_code == 400


def test_idempotent_creation_replay_and_conflict():
    store = Store.seeded(rate_limit_per_minute=None)
    c = client(store=store)
    key = str(uuid.uuid4())
    first = create(c, key)
    assert first.status_code == 201 and first.json()["replayed"] is False
    replay = create(c, key)
    assert replay.status_code == 200 and replay.json()["replayed"] is True
    assert replay.json()["reference"] == first.json()["reference"] == "POC-11"
    conflict = create(c, key, title="Autre contenu")
    assert conflict.status_code == 409 and conflict.json()["error"] == "idempotency_conflict"
    assert store.next_number == 12


def test_creation_validation():
    c = client()
    assert c.post("/api/tickets", json={}, headers=csrf(c)).status_code == 400  # clé d'idempotence absente
    response = c.post(
        "/api/tickets",
        json={"categoryId": ONBOARDING, "title": "Arrivée", "description": "x"},
        headers={"Idempotency-Key": str(uuid.uuid4()), **csrf(c)},
    )
    assert response.status_code == 400
    assert create(c, str(uuid.uuid4()), title="ab").status_code == 400
    assert c.get("/api/tickets", params={"search": "x" * 101}).status_code == 400


def test_comments_public_only_for_collaborator():
    c = client()
    headers = csrf(c)
    assert c.post(f"/api/tickets/{POC9}/comments", json={"body": "Merci", "internal": True}, headers=headers).status_code == 403
    assert c.post(f"/api/tickets/{POC9}/comments", json={"body": "Merci"}, headers=headers).status_code == 204
    assert c.post(f"/api/tickets/{POC8}/comments", json={"body": "Intrusion"}, headers=headers).status_code == 404


def test_task_update_is_support_only_and_versioned():
    task = stable_id("task:POC-10:software")
    collab = client()
    assert collab.patch(
        f"/api/tickets/{POC10}/tasks/{task}", json={"expectedVersion": 1, "done": True}, headers=csrf(collab)
    ).status_code == 403
    store = Store.seeded(rate_limit_per_minute=None)
    support = client("support", store)
    headers = csrf(support)
    ok = support.patch(f"/api/tickets/{POC10}/tasks/{task}", json={"expectedVersion": 1, "done": True}, headers=headers)
    assert ok.status_code == 204
    stale = support.patch(f"/api/tickets/{POC10}/tasks/{task}", json={"expectedVersion": 1, "done": False}, headers=headers)
    assert stale.status_code == 409
    assert store.ticket_by_reference("POC-10")["ticket"]["done"] == 3


def test_handover_is_proposed_by_hr_and_only_answered_by_the_newcomer_or_hr_on_their_behalf():
    store = Store.seeded(rate_limit_per_minute=None)
    hr, collab, other, support = (client(u, store) for u in ("rh", "collaborateur", "autre-collaborateur", "support"))
    onboarding = store.ticket_by_reference("POC-10")["onboarding"]
    slot = {"startAt": "2099-01-05T09:30:00Z", "endAt": "2099-01-05T10:00:00Z"}
    url = f"/api/tickets/{POC10}/handover"
    # Proposer : RH (support en repli), jamais le nouvel arrivant ; les RH ne valident aucune étape technique.
    assert collab.post(url, json={**slot, "expectedVersion": 1}, headers=csrf(collab)).status_code == 403
    assert hr.post(url, json={**slot, "expectedVersion": 1}, headers=csrf(hr)).status_code == 204
    assert (onboarding["handoverStatus"], onboarding["handoverAnsweredBy"]) == ("proposed", None)
    task = stable_id("task:POC-10:software")
    assert hr.patch(f"/api/tickets/{POC10}/tasks/{task}", json={"expectedVersion": 1, "done": True},
                    headers=csrf(hr)).status_code == 403
    answer = url + "/response"
    version = onboarding["version"]
    # Répondre : le bénéficiaire seulement ; un autre collaborateur ne voit même pas le dossier.
    assert other.post(answer, json={"expectedVersion": version, "accept": True}, headers=csrf(other)).status_code == 404
    assert support.post(answer, json={"expectedVersion": version, "accept": True},
                        headers=csrf(support)).status_code == 403
    assert collab.post(answer, json={"expectedVersion": version, "accept": True, "onBehalf": True},
                       headers=csrf(collab)).status_code == 403
    assert collab.post(answer, json={"expectedVersion": version - 1, "accept": True},
                       headers=csrf(collab)).status_code == 409
    assert collab.post(answer, json={"expectedVersion": version, "accept": False, "note": "Plutôt l'après-midi"},
                       headers=csrf(collab)).status_code == 204
    assert (onboarding["handoverStatus"], onboarding["handoverAnsweredBy"]) == ("declined", "newcomer")
    assert "Plutôt l'après-midi" in store.ticket_by_reference("POC-10")["comments"][-1]["body"]
    # Plus rien à accepter tant que les RH n'ont pas reproposé.
    assert collab.post(answer, json={"expectedVersion": onboarding["version"], "accept": True},
                       headers=csrf(collab)).status_code == 409
    assert hr.post(url, json={**slot, "expectedVersion": onboarding["version"]}, headers=csrf(hr)).status_code == 204
    assert hr.post(answer, json={"expectedVersion": onboarding["version"], "accept": True, "onBehalf": True,
                                 "note": "accord obtenu par téléphone"}, headers=csrf(hr)).status_code == 204
    assert (onboarding["handoverStatus"], onboarding["handoverAnsweredBy"]) == ("accepted", "hr")
    assert "par les RH pour le nouvel arrivant" in store.ticket_by_reference("POC-10")["comments"][-1]["body"]


def test_rate_limit_returns_429_with_retry_after():
    c = client(store=Store.seeded(rate_limit_per_minute=2))
    assert c.get("/api/categories").status_code == 200
    assert c.get("/api/categories").status_code == 200
    limited = c.get("/api/categories")
    assert limited.status_code == 429 and int(limited.headers["Retry-After"]) >= 1

def test_user_aliases_map_unknown_tenant_users_to_fictitious_accounts():
    real_oid = "00000000-0000-4000-8000-0000000000ab"
    aliases = parse_user_aliases(f"{real_oid.upper()}=collaborateur")
    assert aliases == {real_oid: "11111111-1111-4111-8111-111111111111"}
    store = Store.seeded(rate_limit_per_minute=None)
    store.user_aliases = aliases
    c = TestClient(create_app(store))
    me = c.get("/api/me", headers={"X-User-Object-Id": real_oid})
    assert me.status_code == 200 and me.json()["canSupport"] is False
    assert c.get("/api/me", headers={"X-User-Object-Id": str(uuid.uuid4())}).status_code == 403

    store.user_aliases = parse_user_aliases("*=collaborateur")
    assert c.get("/api/me", headers={"X-User-Object-Id": str(uuid.uuid4())}).status_code == 200


def test_user_aliases_reject_malformed_spec():
    assert parse_user_aliases("") == {}
    try:
        parse_user_aliases("sans-egal")
    except ValueError:
        pass
    else:
        raise AssertionError("ValueError attendue")
