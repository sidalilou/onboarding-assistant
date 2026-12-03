"""Serveur MCP collaborateur : jeton Entra délégué obligatoire, périmètre collaborateur uniquement."""
from __future__ import annotations

import json
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient

from mock_api.store import Store, parse_user_aliases
from onboarding_mcp.auth import EntraTokenVerifier
from onboarding_mcp.server import build_server

TENANT = "00000000-0000-4000-8000-0000000000aa"
APP = "00000000-0000-4000-8000-0000000000bb"
USER_OID = "00000000-0000-4000-8000-0000000000cc"
UNKNOWN_OID = "00000000-0000-4000-8000-0000000000dd"
BASE = "https://mcp.example.test"
RESOURCE = f"{BASE}/mcp"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
TECHNICIAN_TOOLS = {"declarer_arrivee", "cocher_etape", "proposer_remise", "changer_statut", "people"}


def token(oid: str = USER_OID, *, scp: str | None = "Tickets.Self", aud: str = f"api://{APP}", tid: str = TENANT, key=KEY) -> str:
    now = int(time.time())
    claims = {"iss": f"https://login.microsoftonline.com/{tid}/v2.0", "aud": aud, "tid": tid, "oid": oid, "iat": now, "exp": now + 600}
    if scp is not None:
        claims["scp"] = scp
    return jwt.encode(claims, key, algorithm="RS256")


@pytest.fixture
def client():
    store = Store.seeded()
    store.user_aliases = parse_user_aliases(f"{USER_OID}=collaborateur")
    verifier = EntraTokenVerifier(TENANT, APP, key_resolver=lambda _: KEY.public_key())
    app = build_server(store, verifier, tenant_id=TENANT, app_id=APP, resource_url=RESOURCE).streamable_http_app()
    with TestClient(app, base_url=BASE) as c:
        yield c


def rpc(client: TestClient, method: str, params: dict | None = None, bearer: str | None = None):
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    if bearer is not False:
        headers["Authorization"] = f"Bearer {bearer or token()}"
    return client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})


def call(client: TestClient, name: str, bearer: str | None = None, **arguments):
    response = rpc(client, "tools/call", {"name": name, "arguments": arguments}, bearer)
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    if result.get("isError"):
        return None, result["content"][0]["text"].split(": ", 1)[-1]
    structured = result.get("structuredContent")
    return (structured.get("result", structured) if structured else json.loads(result["content"][0]["text"])), None


@pytest.mark.parametrize(
    "bearer",
    [False, token(aud="api://autre-api"), token(scp=None), token(scp="User.Read"), token(tid="00000000-0000-4000-8000-0000000000ee"),
     token(key=rsa.generate_private_key(public_exponent=65537, key_size=2048))],
    ids=["sans-jeton", "mauvaise-audience", "sans-scp", "mauvais-scope", "autre-tenant", "mauvaise-signature"],
)
def test_rejects_invalid_tokens_with_401_and_resource_metadata(client, bearer):
    response = rpc(client, "tools/list", bearer=bearer)
    assert response.status_code == 401
    assert "resource_metadata=" in response.headers["www-authenticate"]


def test_publishes_protected_resource_metadata(client):
    response = client.get("/.well-known/oauth-protected-resource/mcp")
    assert response.status_code == 200
    body = response.json()
    assert body["resource"] == RESOURCE
    assert body["authorization_servers"] == [f"https://login.microsoftonline.com/{TENANT}/v2.0"]
    assert body["scopes_supported"] == [f"api://{APP}/Tickets.Self"]
    assert client.get("/healthz").json() == {"status": "ok", "mode": "local"}


def test_exposes_only_collaborator_tools(client):
    response = rpc(client, "tools/list")
    assert response.status_code == 200
    names = {t["name"] for t in response.json()["result"]["tools"]}
    assert names == {"ma_session", "catalogue", "mes_tickets", "detail_ticket", "creer_demande", "commenter"}
    assert not names & TECHNICIAN_TOOLS
    for tool in response.json()["result"]["tools"]:
        props = tool["inputSchema"].get("properties", {})
        assert not {"user", "user_id", "oid", "utilisateur"} & set(props), tool["name"]


def test_unknown_identity_is_not_provisioned(client):
    _, error = call(client, "mes_tickets", bearer=token(UNKNOWN_OID))
    assert error == "Votre compte n'est pas autorisé dans le pilote."


def test_detail_shows_progress_but_never_internal_notes(client):
    detail, error = call(client, "detail_ticket", reference="poc-10")
    assert error is None
    assert detail["avancement"] == "2/5 étapes"
    assert detail["prochaineEtape"] == "Installation des logiciels"
    assert detail["remisePc"]["statut"] == ("créneau proposé par les RH, non confirmé tant que le nouvel arrivant ne "
                                            "l'a pas accepté")
    dumped = json.dumps(detail, ensure_ascii=False)
    assert "Note interne" not in dumped and "Résumé interne" not in dumped
    assert [c["message"] for c in detail["commentaires"]] == ["Votre matériel est prêt."]


def test_other_users_ticket_is_invisible(client):
    references = {t["reference"] for t in call(client, "mes_tickets")[0]}
    assert references == {"POC-10", "POC-9"}
    _, error = call(client, "detail_ticket", reference="POC-8")
    assert error == "Demande introuvable ou non visible pour vous."
    _, error = call(client, "commenter", reference="POC-8", message="test")
    assert error == "Demande introuvable ou non visible pour vous."


def test_create_requires_confirmation_then_is_idempotent(client):
    args = {"categorie_code": "hardware", "titre": "Souris défectueuse", "description": "Le clic droit ne répond plus."}
    draft, _ = call(client, "creer_demande", **args)
    assert draft["statut"] == "brouillon" and "reference" not in draft
    assert len(call(client, "mes_tickets")[0]) == 2

    created, _ = call(client, "creer_demande", confirme=True, **args)
    assert created["statut"] == "creee" and created["reference"].startswith("POC-")
    replayed, _ = call(client, "creer_demande", confirme=True, **args)
    assert replayed == {**created, "statut": "deja_creee"}
    assert len(call(client, "mes_tickets")[0]) == 3


def test_collaborator_cannot_open_onboarding_file(client):
    _, error = call(client, "creer_demande", categorie_code="ONBOARDING", titre="Arrivée", description="x", confirme=True)
    assert error == "Catégorie inconnue : utilisez un code renvoyé par l'outil catalogue."
    codes = {c["code"] for c in call(client, "catalogue")[0]}
    assert "ONBOARDING" not in codes
