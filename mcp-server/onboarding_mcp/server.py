"""Serveur MCP (streamable HTTP) qui expose uniquement le périmètre collaborateur de l'API de ticketing fictive.

L'identité vient exclusivement du jeton Entra délégué (claim `oid`) transmis par Foundry en OAuth identity
passthrough : aucun outil n'accepte d'identifiant utilisateur en paramètre, et aucune opération technicien
(déclarer une arrivée, cocher une étape, proposer une remise, changer un statut) n'est exposée.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from typing import Any

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.requests import Request
from starlette.responses import JSONResponse

from mock_api.store import TASK_DONE, ApiError, Store, User, parse_user_aliases

from .auth import SCOPE, EntraTokenVerifier

log = logging.getLogger(__name__)

INSTRUCTIONS = (
    "Outils du collaborateur authentifié (données fictives). Ne jamais afficher une référence de demande avant "
    "la réussite de la création. Toujours présenter le brouillon (catégorie, titre, description) et obtenir une "
    "confirmation explicite avant d'appeler creer_demande avec confirme=true. Un créneau de remise proposé n'est "
    "jamais une réservation confirmée dans l'agenda."
)
REFERENCE = re.compile(r"^POC-\d{1,6}$", re.IGNORECASE)
KEY = re.compile(r"^[A-Za-z0-9._:-]{8,100}$")
ERRORS = {
    "not_provisioned": "Votre compte n'est pas autorisé dans le pilote.",
    "not_found": "Demande introuvable ou non visible pour vous.",
    "rate_limited": "Trop de requêtes, réessayez dans une minute.",
    "idempotency_conflict": "Cette clé d'idempotence a déjà servi pour une autre demande.",
    "onboarding_category": "Les dossiers d'arrivée sont déclarés par les RH, pas par le collaborateur.",
    "invalid_category": "Catégorie inconnue.",
}
STATUTS = {"new": "nouvelle", "in_progress": "en cours", "waiting": "en attente", "resolved": "résolue", "closed": "clôturée"}


def _tool_error(exc: ApiError) -> ToolError:
    return ToolError(ERRORS.get(exc.code, exc.message))


def _text(value: str, name: str, min_len: int, max_len: int) -> str:
    value = (value or "").strip()
    if not (min_len <= len(value) <= max_len):
        raise ToolError(f"Le champ {name} doit contenir entre {min_len} et {max_len} caractères.")
    return value


def _ticket_summary(t: dict[str, Any]) -> dict[str, Any]:
    summary = {
        "reference": t["reference"],
        "titre": t["title"],
        "type": "dossier d'arrivée" if t["kind"] == "onboarding" else "demande",
        "categorie": t["category"],
        "statut": STATUTS.get(t["status"], t["status"]),
        "misAJourLe": t["updatedAt"],
    }
    if t.get("total"):
        summary["avancement"] = f"{t['done']}/{t['total']} étapes"
    return summary


def _ticket_view(record: dict[str, Any]) -> dict[str, Any]:
    view = _ticket_summary(record["ticket"])
    view["description"] = record["description"]
    if record["tasks"]:
        tasks = sorted(record["tasks"], key=lambda t: t["position"])
        view["etapes"] = [{"etape": t["label"], "faite": t["status"] == TASK_DONE} for t in tasks]
        nxt = next((t["label"] for t in tasks if t["status"] != TASK_DONE), None)
        view["prochaineEtape"] = nxt or "Toutes les étapes sont terminées."
    onboarding = record.get("onboarding") or {}
    if onboarding:
        view["arrivee"] = {"date": onboarding.get("arrivalDate"), "lieu": onboarding.get("location")}
    if onboarding.get("handoverStartAt") and onboarding.get("handoverStatus") in ("proposed", "accepted"):
        view["remisePc"] = {
            "debut": onboarding["handoverStartAt"],
            "fin": onboarding["handoverEndAt"],
            "statut": "rendez-vous confirmé (créneau accepté)" if onboarding.get("handoverStatus") == "accepted"
            else "créneau proposé par les RH, non confirmé tant que le nouvel arrivant ne l'a pas accepté",
        }
    view["commentaires"] = [
        {"auteur": c["author"], "le": c["createdAt"], "message": c["body"]}
        for c in record["comments"]
        if c["visibility"] == "public"
    ]
    return view


def build_server(
    store: Store,
    verifier: Any,
    *,
    tenant_id: str,
    app_id: str,
    resource_url: str,
    bridge: Any = None,
    itsm: Any = None,
    once: Any = None,
) -> FastMCP:
    """Modes : passerelle ITSM (`itsm`), pont Copilot historique (`bridge` seul) ou collaborateur local."""
    from .copilot import INSTRUCTIONS as COPILOT_INSTRUCTIONS, register_copilot_tools
    from .gateway import GatewayMCP, LocalCopilot, register_gateway_tools

    copilot_mode = bridge is not None or itsm is not None
    mcp = GatewayMCP(
        "onboarding-ticketing",
        instructions=COPILOT_INSTRUCTIONS if copilot_mode else INSTRUCTIONS,
        token_verifier=verifier,
        auth=AuthSettings(
            issuer_url=f"https://login.microsoftonline.com/{tenant_id}/v2.0",
            resource_server_url=resource_url,
            required_scopes=[f"api://{app_id}/{SCOPE}"],
            # L'audience est vérifiée par EntraTokenVerifier (api://<appId>), pas par l'URL publique du serveur.
            validate_token_resource=False,
        ),
        host="0.0.0.0",
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        # L'hôte public est fixé par l'ingress ACA ; l'accès est protégé par le jeton Entra, pas par l'en-tête Host.
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )

    def current_user() -> User:
        token = get_access_token()
        if token is None or not token.subject:
            raise ToolError("Identité absente.")
        try:
            user = store.resolve_user(token.subject, None)
            store.check_rate(user)
        except ApiError as exc:
            raise _tool_error(exc) from exc
        return user

    def visible_ticket_id(user: User, reference: str) -> str:
        if not REFERENCE.match((reference or "").strip()):
            raise ToolError("Référence attendue au format POC-123.")
        record = store.ticket_by_reference(reference.strip().upper())
        if record is None:
            raise ToolError(ERRORS["not_found"])
        return record["ticket"]["id"]

    mode = "itsm-gateway" if itsm is not None else "copilot-bridge" if bridge is not None else "local"

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(_: Request) -> JSONResponse:
        payload: dict[str, Any] = {"status": "ok", "mode": mode}
        if itsm is not None:
            payload["persistent"] = bool(getattr(getattr(itsm, "backend", None), "persistent", False))
        return JSONResponse(payload)

    def copilot_oid() -> str:
        token = get_access_token()
        if token is None or not token.subject:
            raise ToolError("Identité absente.")
        return str(token.subject).lower()

    if itsm is not None:
        # Passerelle ITSM : l'agent hébergé (outils itsm_*) et Copilot partagent le même ticketing ; le pont
        # vers l'agent ne sert plus qu'aux notifications Teams (et au relais Work IQ direct).
        register_gateway_tools(mcp, itsm)
        register_copilot_tools(mcp, LocalCopilot(itsm, once or itsm.backend, bridge), copilot_oid)
        return mcp

    if bridge is not None:
        # Mode Copilot : données et droits du pilote hébergé (pont signé), mêmes notifications Teams.
        def current_oid() -> str:
            token = get_access_token()
            if token is None or not token.subject:
                raise ToolError("Identité absente.")
            return str(token.subject).lower()

        register_copilot_tools(mcp, bridge, current_oid)
        return mcp

    read_only = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)

    @mcp.tool(annotations=read_only)
    def ma_session() -> dict[str, Any]:
        """Identité et rôle du collaborateur connecté dans le ticketing du pilote."""
        user = current_user()
        return {"nom": user.name, "profil": "collaborateur", "peutCreerDemande": True}

    @mcp.tool(annotations=read_only)
    def catalogue() -> list[dict[str, str]]:
        """Catégories de demande que le collaborateur peut ouvrir (hors dossiers d'arrivée, réservés au support)."""
        current_user()
        return [{"code": c["code"], "libelle": c["label"]} for c in store.categories if c["kind"] == "request"]

    @mcp.tool(annotations=read_only)
    def mes_tickets(recherche: str = "") -> list[dict[str, Any]]:
        """Liste les demandes et dossiers d'arrivée visibles par le collaborateur connecté (recherche optionnelle sur la référence ou le titre)."""
        user = current_user()
        if len(recherche) > 100:
            raise ToolError("Recherche limitée à 100 caractères.")
        try:
            return [_ticket_summary(t) for t in store.list_tickets(user, False, recherche or None)]
        except ApiError as exc:
            raise _tool_error(exc) from exc

    @mcp.tool(annotations=read_only)
    def detail_ticket(reference: str) -> dict[str, Any]:
        """Détail d'une demande ou d'un dossier d'arrivée : étapes, prochaine étape, créneau de remise et commentaires publics."""
        user = current_user()
        try:
            return _ticket_view(store.ticket_detail(user, visible_ticket_id(user, reference), False))
        except ApiError as exc:
            raise _tool_error(exc) from exc

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    def creer_demande(
        categorie_code: str, titre: str, description: str, confirme: bool = False, cle_idempotence: str = ""
    ) -> dict[str, Any]:
        """Crée une demande de support pour le collaborateur connecté.

        Avec confirme=false (par défaut), renvoie seulement le brouillon à faire valider. N'appeler avec
        confirme=true qu'après l'accord explicite du collaborateur sur ce brouillon. La référence n'est
        communiquée qu'après création réussie ; un appel identique est rejoué sans doublon.
        """
        user = current_user()
        category = next(
            (c for c in store.categories if c["code"] == (categorie_code or "").strip().upper() and c["kind"] == "request"),
            None,
        )
        if category is None:
            raise ToolError("Catégorie inconnue : utilisez un code renvoyé par l'outil catalogue.")
        titre = _text(titre, "titre", 3, 200)
        description = _text(description, "description", 1, 8000)
        draft = {"categorie": category["label"], "titre": titre, "description": description}
        if not confirme:
            return {"statut": "brouillon", "brouillon": draft, "action": "Faire confirmer ce brouillon par le collaborateur."}
        key = cle_idempotence.strip()
        if key and not KEY.match(key):
            raise ToolError("Clé d'idempotence invalide (8 à 100 caractères alphanumériques).")
        if not key:
            payload = json.dumps([user.id, category["id"], titre, description], ensure_ascii=False)
            key = "auto-" + hashlib.sha256(payload.encode()).hexdigest()[:40]
        try:
            result, replayed = store.create_request(user, key, category["id"], titre, description)
        except ApiError as exc:
            raise _tool_error(exc) from exc
        log.info("Demande %s %s", result["reference"], "rejouée" if replayed else "créée")
        return {"statut": "deja_creee" if replayed else "creee", "reference": result["reference"], "demande": draft}

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
    def commenter(reference: str, message: str) -> dict[str, str]:
        """Ajoute un commentaire public du collaborateur sur l'une de ses demandes."""
        user = current_user()
        message = _text(message, "message", 1, 8000)
        try:
            store.add_comment(user, visible_ticket_id(user, reference), message, False, False)
        except ApiError as exc:
            raise _tool_error(exc) from exc
        return {"statut": "commentaire ajouté", "reference": reference.strip().upper()}

    return mcp


def widget_origin(resource_url: str) -> str:
    """Hôte de rendu des widgets Copilot : SHA-256 du domaine du serveur MCP."""
    from urllib.parse import urlsplit

    host = urlsplit(resource_url).hostname or ""
    return f"https://{hashlib.sha256(host.encode()).hexdigest()}.widget-renderer.usercontent.microsoft.com"


def _csv(name: str) -> list[str]:
    return [v.strip() for v in os.environ.get(name, "").split(",") if v.strip()]


def itsm_from_env() -> Any:
    """`ITSM_BACKEND` : `blob` (Azure Blob Storage) ou `cosmos` (Azure Cosmos DB), par identité managée ;
    `memory` (développement) ; vide = passerelle désactivée."""
    backend_name = os.environ.get("ITSM_BACKEND", "").strip().lower()
    if not backend_name:
        return None
    from .case_store import (BlobCaseBackend, CosmosCaseBackend, MemoryCaseBackend,
                             managed_identity_token as storage_token)
    from .itsm import MockItsmAdapter

    if backend_name == "blob":
        backend = BlobCaseBackend(os.environ["ITSM_STORAGE_BLOB_ENDPOINT"],
                                  os.environ.get("ITSM_STORAGE_CONTAINER") or "itsm-mock", storage_token())
    elif backend_name == "cosmos":
        endpoint = os.environ["ITSM_COSMOS_ENDPOINT"]
        backend = CosmosCaseBackend(endpoint, os.environ.get("ITSM_COSMOS_DATABASE") or "onboarding",
                                    os.environ.get("ITSM_COSMOS_CONTAINER") or "itsm-mock",
                                    storage_token(f"{endpoint.rstrip('/')}/.default"))
    elif backend_name == "memory":
        log.warning("ITSM_BACKEND=memory : état perdu au redémarrage (développement uniquement)")
        backend = MemoryCaseBackend()
    else:
        raise ValueError("ITSM_BACKEND attendu : blob, cosmos ou memory.")
    return MockItsmAdapter(backend, os.environ.get("MCP_USER_ALIASES"))


def create_app():
    tenant_id = os.environ["TENANT_ID"]
    app_id = os.environ["API_CLIENT_ID"]
    store = Store.seeded()
    store.user_aliases = parse_user_aliases(os.environ.get("MCP_USER_ALIASES"))
    itsm = itsm_from_env()
    verifier = EntraTokenVerifier(tenant_id, app_id, agent_app_ids=_csv("AGENT_APP_IDS") if itsm else None,
                                  agent_object_ids=_csv("AGENT_OBJECT_IDS") if itsm else None)
    bridge = None
    bridge_key = bytes.fromhex(os.environ["COPILOT_BRIDGE_KEY"]) if os.environ.get("COPILOT_BRIDGE_KEY") else b""
    if os.environ.get("AGENT_INVOCATIONS_URL") and bridge_key:
        from .bridge import AgentBridge, managed_identity_token

        bridge = AgentBridge(os.environ["AGENT_INVOCATIONS_URL"], bridge_key, managed_identity_token())
    if itsm is not None and not bridge_key:
        raise ValueError("Passerelle ITSM : COPILOT_BRIDGE_KEY requise (clé de l'en-tête utilisateur signé).")
    resource_url = os.environ["RESOURCE_SERVER_URL"]
    server = build_server(store, verifier, tenant_id=tenant_id, app_id=app_id, resource_url=resource_url,
                          bridge=bridge, itsm=itsm)
    if bridge is not None and os.environ.get("WORKIQ_CLIENT_ID") and os.environ.get("WORKIQ_CLIENT_SECRET"):
        from .workiq_login import WORKIQ_SCOPE, register_workiq_login

        # Mode Work IQ direct : connexion déléguée de l'utilisateur, jeton relayé chiffré à l'agent par le pont.
        register_workiq_login(server, bridge=bridge, master=bytes.fromhex(os.environ["COPILOT_BRIDGE_KEY"]),
                              tenant_id=tenant_id, client_id=os.environ["WORKIQ_CLIENT_ID"],
                              client_secret=os.environ["WORKIQ_CLIENT_SECRET"], base_url=resource_url,
                              scope=os.environ.get("WORKIQ_SCOPE") or WORKIQ_SCOPE)
    app = server.streamable_http_app()
    from starlette.middleware.cors import CORSMiddleware

    origins = [o.strip() for o in os.environ.get("CORS_ORIGINS", "").split(",") if o.strip()]
    app.add_middleware(CORSMiddleware, allow_origins=origins or [widget_origin(resource_url)],
                       allow_methods=["GET", "POST", "OPTIONS"],
                       allow_headers=["Content-Type", "Authorization", "mcp-session-id", "mcp-protocol-version"])
    if itsm is not None:
        from .agent_auth import SignedUserMiddleware, UserHeaderVerifier, derive_key

        return SignedUserMiddleware(app, UserHeaderVerifier(derive_key(bridge_key)))
    return app


if __name__ == "__main__":
    import uvicorn

    logging.basicConfig(level=logging.INFO)
    uvicorn.run(create_app(), host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), proxy_headers=True, forwarded_allow_ips="*")
