"""Point d'entrée du conteneur hosted agent.

Hôte Foundry Activity vérifié sur `azure-ai-agentserver-activity` 1.0.0 :
- `ActivityAgentServerHost(storage=...)` crée l'`AgentApplication` (`host.agent_app`) ;
  sans `storage`, l'hôte choisit `FoundryStorage` en hébergement et `MemoryStorage` en local ;
- route `POST /activity/messages` (en-têtes `x-agent-session-id`, `x-agent-user-id`...) ;
- `host.run(host=..., port=...)` (port par défaut de l'hôte si `PORT` est absent).

Les tests de composition remplacent l'hôte et le stockage ; aucun accès cloud.
"""

from __future__ import annotations

import logging
import os
from typing import Any

from ..agentic import newcomer_day_one_enabled, newcomer_space_enabled, orchestration_mode
from ..app import build_assistant
from ..config import Settings
from ..demo import DemoCase
from ..itsm_mcp import itsm_mode
from ..storage import SdkStorageAdapter
from ..pilot_profiles import PilotProfiles
from .m365_app import _reference_dict, register_handlers, reply_activity

logger = logging.getLogger(__name__)
CLIENT_ID_KEY = "CONNECTIONS__SERVICE_CONNECTION__SETTINGS__CLIENTID"


INVOCATION_TASKS = ("onboarding_sweep", "demo_advance", "pilot_status", "pilot_reset", "knowledge_probe",
                    "workiq_probe", "workiq_ask_probe", "model_probe", "copilot_bridge", "itsm_e2e",
                    "agentic_eval", "day_one", "calendar_probe", "mail_probe")


def probe_knowledge(knowledge: Any, query: str) -> dict[str, Any]:
    """Diagnostic de la base documentaire validée (contenu public, aucune donnée de dossier)."""
    passages = knowledge.search(query[:200]) if query.strip() else []
    return {
        "backend": getattr(knowledge, "last_backend", "local"),
        "error": getattr(knowledge, "last_error", None),
        "citations": [p.citation for p in passages],
        "links": [getattr(p, "url", "") or "" for p in passages],
    }


async def reset_pilot(holder: dict[str, Any]) -> dict[str, Any]:
    """Rejouer la démo : dossier pilote non déclaré, suivi proactif et accueil réarmés.

    Les références de conversation et l'index proactif sont conservés : la prochaine
    déclaration par le technicien sera notifiée sans réinstaller l'application.
    """
    pilot, profiles, conversations = holder.get("pilot"), holder.get("profiles"), holder.get("conversations")
    if pilot is None or profiles is None or conversations is None:
        raise LookupError("pilot_disabled")
    removed = await pilot.reset()
    assistant = holder.get("assistant")
    for oid in sorted(profiles.employees):
        await conversations.delete(f"notified:{oid}")
        await conversations.delete(f"welcome:{oid}")
        if assistant is not None:
            await assistant.forget_conversation(oid)
        else:
            await conversations.delete(f"history:{oid}")
            await conversations.delete(f"support:{oid}")
    # Les cartes déjà affichées (technicien, RH) ne doivent plus valider l'ancien dossier.
    for desk in (holder.get("technician"), holder.get("hr")):
        if desk is not None:
            for slot in ("0", "1", "2", "3", "reset", "plan", "event", "active", "invite"):
                await conversations.delete(desk._card_key(slot))
    if holder.get("hr") is not None:
        await holder["hr"].forget_alerts()
    desk_agent = holder.get("desk_agent")
    from ..agentic.dayone import link_key

    # Le compte Teams de test « arrivant » n'incarne plus personne : la prochaine arrivée avec un compte le reprend.
    if getattr(profiles, "tenant", None):
        await conversations.delete(link_key(profiles.tenant))
    for desk in (holder.get("technician"), holder.get("hr"), holder.get("newcomer")):
        if desk is None:
            continue
        if desk_agent is not None:
            await desk_agent.forget(desk.owner)
        if hasattr(desk, 'forget_digest'):
            await desk.forget_digest()
    result: dict[str, Any] = {"caseRemoved": removed, "followUpsReset": len(profiles.employees)}
    technician = holder.get("technician")
    if technician is not None:
        # Preuve de remise à zéro : plus aucune arrivée de démo dans la file (hors dossier de référence).
        from ..agentic.portfolio import Portfolio

        try:
            async with technician._client() as http:
                result["arrivalsLeft"] = [r.get("reference") for r in await Portfolio(http, True).rows()]
        except Exception:  # noqa: BLE001
            logger.warning("reset_portfolio_unavailable")
    return result


async def newcomer_conversation(holder: dict[str, Any]) -> bool:
    """Une conversation Teams est connue pour le compte de test arrivant (application installée et ouverte)."""
    newcomer, conversations = holder.get("newcomer"), holder.get("conversations")
    if newcomer is None or conversations is None:
        return False
    return bool(await conversations.get(f"desk-conversation:{newcomer.owner}")
                or await conversations.get(f"conversation:{newcomer.owner}"))


async def newcomer_status(holder: dict[str, Any]) -> dict[str, Any] | None:
    """Espace arrivant du jour J : dossier incarné, ouverture, échanges en autonomie et demandes créées (80/20)."""
    newcomer = holder.get("newcomer")
    if newcomer is None:
        return None
    from datetime import datetime

    from ..agentic.dayone import is_day_one
    from ..workiq_scheduling import PARIS

    link = await newcomer.link() or {}
    return {"enabled": True, "conversationKnown": await newcomer_conversation(holder),
            "linked": link.get("reference"), "open": is_day_one(link, datetime.now(PARIS).date()),
            "questions": link.get("questions", 0), "tickets": link.get("tickets", 0)}


async def day_one(holder: dict[str, Any], reference: str = "") -> dict[str, Any]:
    """Déclencheur de démo « passer au jour J » : le compte de test arrivant incarne une arrivée et est accueilli.

    Sans référence : l'arrivée déjà rattachée, sinon la première arrivée dont le compte est créé.
    """
    newcomer, conversations, profiles = holder.get("newcomer"), holder.get("conversations"), holder.get("profiles")
    if newcomer is None or conversations is None or profiles is None:
        raise LookupError("newcomer_day_one_disabled")
    from ..agentic.catalog import account_from_comments
    from ..agentic.dayone import current_link, link_newcomer, update_link
    from ..agentic.portfolio import Ambiguous, NotFound, Portfolio, arrival_of, name_of

    link = await current_link(conversations, profiles.tenant)
    if reference or link is None:
        async with holder["technician"]._client() as http:
            portfolio = Portfolio(http, True)
            if reference:
                try:
                    detail = await portfolio.resolve(reference)
                except (NotFound, Ambiguous):
                    raise LookupError("reference_not_found") from None
            else:
                detail = next((d for d in await portfolio.details() if account_from_comments(d.get("comments") or [])
                               or any(t["key"] == "account" and t["status"] == "done" for t in d.get("tasks") or [])),
                              None)
                if detail is None:
                    raise LookupError("no_arrival_with_account")
        if link is None or link["ticket"] != detail["ticket"]["id"]:
            arrival = arrival_of(detail)
            await link_newcomer(conversations, profiles.tenant, ticket=detail["ticket"]["id"],
                                reference=detail["ticket"]["reference"],
                                name=name_of({**detail["ticket"], "onboarding": detail.get("onboarding") or {}}),
                                arrival=arrival.isoformat() if arrival else None, replace=True)
    link = await update_link(conversations, profiles.tenant, day_one=True) or {}
    already = bool(await conversations.get(f"welcome:{newcomer.owner}"))
    welcomed = await newcomer.greet(holder["send"]) if holder.get("send") else False
    known = await newcomer_conversation(holder)
    return {"linked": link.get("reference"), "name": link.get("name"), "open": True, "welcomeSent": welcomed,
            "alreadyWelcomed": already, "conversationKnown": known,
            **({} if known else {"todo": "Avec le compte Teams de test arrivant : installer l'application et "
                                         "ouvrir la conversation (l'accueil s'affiche alors une seule fois)."})}


def make_desk_sender(host: Any, conversations: Any):
    """Notification proactive vers l'espace technicien ou RH (référence mémorisée à chaque tour)."""
    notify = make_notifier(host)

    async def send(oid: str, reply: Any) -> bool:
        key = f"desk-conversation:{oid}"
        reference = await conversations.get(key)
        if not reference:
            # Compte arrivant : référence mémorisée par l'espace historique (installation avant le jour J).
            reference = await conversations.get(f"conversation:{oid}")
        if not reference:
            logger.warning("desk_notification_skipped: no conversation reference")
            return False
        refreshed = await notify(reference, reply)
        if isinstance(refreshed, dict) and refreshed != reference:
            await conversations.set(key, refreshed)
        return True

    return send


def make_notifier(host: Any):
    """Envoi proactif Teams à partir d'une référence de conversation stockée."""

    async def notify(reference: dict[str, Any], reply: Any) -> dict[str, Any] | None:
        from microsoft_agents.activity import ChannelAccount, ConversationParameters, ConversationReference

        app_id = (host.connection_config or {}).get(CLIENT_ID_KEY) or os.environ.get(CLIENT_ID_KEY, "")
        # Nouveau message dans la conversation, pas une réponse à une ancienne activité.
        fresh = {k: v for k, v in reference.items() if k not in ("activityId", "activity_id")}
        continuation = ConversationReference.model_validate(fresh).get_continuation_activity()

        async def callback(context: Any) -> None:
            await context.send_activity(reply_activity(reply))

        try:
            await host.adapter.continue_conversation(app_id, continuation, callback)
            return None
        except Exception as exc:  # noqa: BLE001
            if "ConversationNotFound" not in str(exc):
                raise
        # Le chat personnel a été recréé (réinstallation, nouvelle conversation) : Teams rend la
        # conversation 1:1 courante pour ce bot et cet utilisateur, et la référence est mise à jour.
        user, bot = fresh.get("user") or {}, fresh.get("bot") or fresh.get("agent") or {}
        tenant = (fresh.get("conversation") or {}).get("tenantId") or ""
        params = ConversationParameters(is_group=False, agent=ChannelAccount(id=bot.get("id", "")),
                                        members=[ChannelAccount(id=user.get("id", ""))], tenant_id=tenant,
                                        channel_data={"tenant": {"id": tenant}})
        created: dict[str, Any] = {}

        async def on_created(context: Any) -> None:
            await context.send_activity(reply_activity(reply))
            created.update(_reference_dict(context.activity))

        audience = host.adapter.create_claims_identity(app_id).get_token_audience()
        await host.adapter.create_conversation(app_id, fresh.get("channelId", "msteams"), fresh.get("serviceUrl", ""),
                                               audience, params, on_created)
        logger.warning("proactive_conversation_recreated")
        return {**fresh, "conversation": {**(fresh.get("conversation") or {}), **(created.get("conversation") or {})}}

    return notify


def make_invocations_handler(holder: dict[str, Any], settings: Settings):  # noqa: ARG001
    """POST /invocations : point d'entrée des routines Foundry (autopilot), jamais exposé au modèle."""
    from starlette.responses import JSONResponse

    async def invocations(request: Any) -> Any:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        if not isinstance(body, dict):
            body = {}
        payload = body.get("input") if isinstance(body.get("input"), dict) else body
        task = payload.get("task") or "onboarding_sweep"
        if task not in INVOCATION_TASKS:
            return JSONResponse({"error": "unknown_task", "allowed": list(INVOCATION_TASKS)}, status_code=400)
        if task == "copilot_bridge":
            from ..copilot_bridge import BridgeError

            bridge = holder.get("bridge")
            if bridge is None:
                return JSONResponse({"task": task, "error": "bridge_disabled"}, status_code=400)
            try:
                result = await bridge.handle(payload)
            except BridgeError as exc:
                return JSONResponse({"task": task, "error": exc.code, "message": exc.message}, status_code=exc.status)
            except Exception as exc:  # noqa: BLE001
                logger.exception("copilot_bridge_failed")
                return JSONResponse({"task": task, "error": type(exc).__name__,
                                     "message": "Le ticketing du pilote ne répond pas pour le moment."}, status_code=503)
            for desk in (holder.get("technician"), holder.get("hr")):
                if desk is not None:
                    await desk.drain()
            return JSONResponse({"task": task, "result": result})
        if task == "pilot_status":
            writer = bool(holder.get("calendar_writer"))
            return JSONResponse({"task": task, "calendarMode": "workiq_delegated" if writer else "outlook_draft",
                                 "calendarWriterEnabled": writer,
                                 "twoProfilePilot": holder.get("technician") is not None,
                                 "hrProfile": holder.get("hr") is not None,
                                 "copilotBridge": holder.get("bridge") is not None,
                                 "itsmMode": holder.get("itsm_mode"),
                                 "orchestrationMode": orchestration_mode(),
                                 "agenticDesks": holder.get("desk_agent") is not None,
                                 "newcomerSpace": newcomer_space_enabled(),
                                 "newcomerDayOne": await newcomer_status(holder),
                                 "workiqMode": workiq_mode(),
                                 "workiqDirect": getattr(holder.get("bridge"), "workiq_tokens", None) is not None})
        if task == "model_probe":
            probe = getattr(holder["assistant"].orchestrator, "probe", None)
            if probe is None:
                return JSONResponse({"task": task, "error": "no_model"}, status_code=400)
            try:
                answer = await probe()
            except Exception as exc:  # noqa: BLE001
                return JSONResponse({"task": task, "error": type(exc).__name__, "detail": str(exc)[:200]})
            return JSONResponse({"task": task, "model": settings.model_deployment_name, "answered": bool(answer.strip()),
                                 "chars": len(answer)})
        if task == "workiq_probe":
            scheduler = getattr(holder.get("technician"), "scheduler", None)
            if scheduler is None:
                return JSONResponse({"task": task, "error": "workiq_disabled"}, status_code=400)
            from azure.ai.agentserver.core import get_request_context

            ctx = get_request_context()
            subject = ctx.original_subject
            call_id = ctx.call_id or request.headers.get("x-agent-foundry-call-id")
            try:
                # Sans identifiant d'appel, la réponse distingue au moins réseau (ConnectError) et autorisation.
                seen = await scheduler.whoami({"x-agent-foundry-call-id": call_id} if call_id else {})
            except Exception as exc:  # noqa: BLE001
                return JSONResponse({"task": task, "error": type(exc).__name__, "detail": str(exc)[:120]})
            # Seule la correspondance est renvoyée : pas d'identifiant dans la réponse.
            caller = (getattr(subject, "oid", "") or "").lower()
            return JSONResponse({"task": task, "statusCode": seen.get("statusCode"), "hasSubject": bool(caller),
                                 "delegatedAsCaller": bool(caller) and (seen.get("id") or "").lower() == caller})
        if task == "workiq_ask_probe":
            scheduler = getattr(holder.get("technician"), "scheduler", None)
            if scheduler is None:
                return JSONResponse({"task": task, "error": "workiq_disabled"}, status_code=400)
            from azure.ai.agentserver.core import get_request_context

            from ..workiq_search import sources

            call_id = get_request_context().call_id or request.headers.get("x-agent-foundry-call-id")
            try:
                answer = await scheduler.ask(str(payload.get("query") or "Quelle est la procédure MFA ?")[:300],
                                             {"x-agent-foundry-call-id": call_id} if call_id else {})
            except Exception as exc:  # noqa: BLE001
                return JSONResponse({"task": task, "error": type(exc).__name__, "detail": str(exc)[:120]})
            # Diagnostic sans contenu : taille de la réponse et noms des documents cités seulement.
            return JSONResponse({"task": task, "chars": len(answer), "sources": [n for n, _ in sources(answer)]})
        if task in ("calendar_probe", "mail_probe"):
            scheduler = getattr(holder.get("hr"), "scheduler", None) or getattr(holder.get("technician"), "scheduler",
                                                                               None)
            if scheduler is None:
                return JSONResponse({"task": task, "error": "workiq_disabled"}, status_code=400)
            from azure.ai.agentserver.core import get_request_context

            call_id = get_request_context().call_id or request.headers.get("x-agent-foundry-call-id")
            result = await write_probe(scheduler, task, payload, {"x-agent-foundry-call-id": call_id} if call_id else {})
            logger.info("invocation task=%s ok=%s", task, "error" not in result)
            return JSONResponse({"task": task, **result})
        if task == "itsm_e2e":
            try:
                result = await itsm_e2e(holder, settings.ticketing_api_base_url, reset=payload.get("reset") is not False)
            except LookupError:
                return JSONResponse({"task": task, "error": "pilot_disabled"}, status_code=400)
            except Exception as exc:  # noqa: BLE001
                logger.exception("invocation_failed task=%s", task)
                return JSONResponse({"task": task, "error": type(exc).__name__, "detail": str(exc)[:200]},
                                    status_code=500)
            logger.info("invocation task=%s ok=%s", task, result["ok"])
            return JSONResponse({"task": task, "result": result})
        if task == "agentic_eval":
            from ..agentic.evaluation import run_eval

            if holder.get("desk_agent") is None:
                return JSONResponse({"task": task, "error": "agentic_disabled"}, status_code=400)
            role = payload.get("role") if payload.get("role") in ("hr", "technician", "newcomer") else None
            try:
                # Tours réels des espaces (modèle, outils, ITSM) ; aucune carte n'est cliquée. Remettre la démo à
                # zéro ensuite (`pilot_reset`) : les dossiers fictifs de l'évaluation restent sinon visibles.
                result = await run_eval(holder.get("hr"), holder.get("technician"), holder["profiles"], role=role,
                                        offset=int(payload.get("offset") or 0), limit=int(payload.get("limit") or 40),
                                        seed_fixtures=payload.get("seed") is not False,
                                        newcomer=holder.get("newcomer"))
            except Exception as exc:  # noqa: BLE001
                logger.exception("invocation_failed task=%s", task)
                return JSONResponse({"task": task, "error": type(exc).__name__, "detail": str(exc)[:200]},
                                    status_code=500)
            logger.info("invocation task=%s summary=%s", task, result["summary"])
            return JSONResponse({"task": task, "result": result})
        if task == "knowledge_probe":
            import asyncio

            query = str(payload.get("query") or "")
            result = await asyncio.to_thread(probe_knowledge, holder["assistant"].knowledge, query)
            return JSONResponse({"task": task, "result": result})
        if task == "pilot_reset":
            try:
                result = await reset_pilot(holder)
            except LookupError:
                return JSONResponse({"task": task, "error": "pilot_disabled"}, status_code=400)
            except Exception as exc:  # noqa: BLE001
                logger.exception("invocation_failed task=%s", task)
                return JSONResponse({"task": task, "error": type(exc).__name__}, status_code=500)
            logger.info("invocation task=%s result=%s", task, result)
            return JSONResponse({"task": task, "result": result})
        if task == "day_one" or (task == "demo_advance" and holder.get("demo") is None
                                 and holder.get("newcomer") is not None):
            try:
                result = await day_one(holder, str(payload.get("reference") or ""))
            except LookupError as exc:
                return JSONResponse({"task": task, "error": str(exc)}, status_code=400)
            except Exception as exc:  # noqa: BLE001
                logger.exception("invocation_failed task=%s", task)
                return JSONResponse({"task": task, "error": type(exc).__name__}, status_code=500)
            logger.info("invocation task=%s result=%s", task, result)
            return JSONResponse({"task": task, "result": result})
        try:
            demo: DemoCase | None = holder.get("demo")
            if task == "demo_advance":
                if demo is None:
                    return JSONResponse({"task": task, "error": "demo_disabled"}, status_code=400)
                result = await demo.advance()
            else:
                if demo is not None:
                    await demo.sync()
                automation = None
                if holder.get("technician") is not None:
                    # J-7 : l'automatisation de l'annuaire crée le compte (simulée), avant le point au nouvel arrivant.
                    automation = await holder["technician"].automation_sweep(holder.get("send"))
                    await holder["technician"].drain()
                result = await holder["assistant"].run_sweep(make_notifier(holder["host"])) if newcomer_space_enabled() \
                    else {"newcomerSpace": False}
                if automation is not None:
                    result = {**result, "automation": automation}
                if holder.get("hr") is not None:
                    # Échéances dépassées sur les arrivées déclarées par les RH : une alerte par étape.
                    result = {**result, "hr": await holder["hr"].sweep(holder["send"])}
                for desk in (holder.get("technician"), holder.get("hr")):
                    if desk is not None and desk.agent is not None:
                        # Synthèse quotidienne proactive (une fois par jour ouvré, après 8 h).
                        result = {**result, f"digest_{desk.ROLE}": await desk.digest(holder["send"])}
                if holder.get("newcomer") is not None:
                    # Jour J atteint : l'arrivant rattaché est accueilli une seule fois dans Teams.
                    result = {**result, "newcomerWelcome": await holder["newcomer"].greet(holder["send"])}
        except Exception as exc:  # noqa: BLE001
            logger.exception("invocation_failed task=%s", task)
            return JSONResponse({"task": task, "error": type(exc).__name__}, status_code=500)
        logger.info("invocation task=%s result=%s", task, result)
        return JSONResponse({"task": task, "result": result})

    return invocations


def pilot_profiles(settings: Settings) -> PilotProfiles | None:
    spec = os.getenv('MOCK_USER_ALIASES', '')
    if not spec:
        return None
    profiles = PilotProfiles.from_aliases(spec, settings.expected_tenant_id)
    if profiles and os.getenv('EMBEDDED_MOCK_API', '').strip() != '1' and itsm_mode() != 'mcp':
        raise ValueError('Le pilote technicien requiert EMBEDDED_MOCK_API=1 ou ITSM_MODE=mcp.')
    return profiles


def hosted_activity(identity: Any) -> bool:
    """Exclusivement derrière l'ingress Activity BotServiceRbac, jamais sur un port public/direct.

    Bot Service authentifie le canal avant remise. Ces métadonnées Activity 2.0 ne sont pas
    des credentials : elles excluent le chemin local et les attributions contradictoires.
    """
    from azure.ai.agentserver.core import get_request_context

    ctx = get_request_context()
    if not os.getenv('FOUNDRY_HOSTING_ENVIRONMENT') or not ctx.call_id or not ctx.user_id:
        return False
    subject = ctx.original_subject
    if (subject is None or subject.idtype != 'user') and os.getenv('TEAMS_TENANT_AUTH', '').strip() == '1':
        # Publication « Tenant » (BotServiceTenant, Agent 365) : seul Bot Service peut appeler la route Activity,
        # l'expéditeur de l'activité fait donc foi ; le tenant reste vérifié contre EXPECTED_TENANT_ID.
        return bool(identity.tenant_id) and identity.tenant_id == (os.getenv('EXPECTED_TENANT_ID') or '').lower()
    # Une permission d'invocation ne fait pas du corps Activity une preuve d'identité.
    # user_id est une clé opaque de partition : ne pas l'interpréter comme un OID.
    return (subject is not None and subject.idtype == 'user'
            and (subject.oid or '').lower() == identity.object_id
            and (subject.tid or '').lower() == identity.tenant_id)


def build_host(settings: Settings | None = None) -> Any:
    from azure.ai.agentserver.activity import ActivityAgentServerHost
    from starlette.routing import Route

    settings = settings or Settings.from_env()
    holder: dict[str, Any] = {}
    host = ActivityAgentServerHost(
        routes=[Route("/invocations", make_invocations_handler(holder, settings), methods=["POST"])]
    )
    app = host.agent_app
    # Les références de conversation partagent le stockage de l'hôte (FoundryStorage en hébergement).
    storage = getattr(getattr(app, "options", None), "storage", None) or getattr(app, "_storage", None)
    conversations = SdkStorageAdapter(storage) if storage is not None else None
    profiles = pilot_profiles(settings)
    demo = technician = transport = pilot = hr = newcomer_desk = None
    send = make_desk_sender(host, conversations) if conversations is not None else None
    bridge_key = copilot_bridge_key() if profiles else ''
    if profiles:
        from ..technician import TechnicianDesk

        if conversations is None:
            raise ValueError('Le pilote technicien requiert le stockage de l’hôte.')
        transport, pilot = itsm_transport(profiles, bridge_key)
        technician = TechnicianDesk(profiles, settings.ticketing_api_base_url, conversations, transport=transport)
        if profiles.hr:
            from ..hr_desk import HRDesk

            hr = HRDesk(profiles, settings.ticketing_api_base_url, conversations, transport=transport)
    elif os.environ.get('EMBEDDED_MOCK_API', '').strip() == '1':
        demo = DemoCase(settings.ticketing_api_base_url, store=conversations)
    assistant = build_assistant(settings, conversations=conversations, transport=transport)
    assistant.employee_profiles = profiles
    # Pilote : sans poste avant la remise, le nouvel arrivant ne reçoit que l'accueil et le créneau de remise.
    assistant.workstation_gate = bool(profiles)
    newcomer = newcomer_space_enabled()
    if technician is not None and orchestration_mode() == 'agentic':
        new_client = getattr(assistant.orchestrator, 'new_chat_client', None)
        if new_client is not None:
            from ..agentic.harness import DeskAgent

            # Un agent Harness par profil (RH, technicien), outils filtrés par rôle, skills du profil.
            desk_agent = DeskAgent(new_client, conversations, knowledge=assistant.knowledge)
            for desk in (technician, hr):
                if desk is not None:
                    desk.agent = desk_agent
            holder['desk_agent'] = desk_agent
            if newcomer_day_one_enabled():
                from ..newcomer_desk import NewcomerDesk

                # Jour J : le compte de test arrivant devient un 3e profil agentique (outils et skill dédiés).
                newcomer_desk = NewcomerDesk(profiles, settings.ticketing_api_base_url, conversations,
                                             transport=transport)
                newcomer_desk.agent = desk_agent
                newcomer_desk.on_event = lambda event: technician.alert(event, send)
    if technician is not None and newcomer:
        # Notification quasi immédiate ; la routine reste le filet de sécurité idempotent.
        technician.on_change = lambda: assistant.notify_user(profiles.newcomer, make_notifier(host))
    if technician is not None:
        # Réinitialisation de démo depuis l'écran du technicien (même effet que l'invocation `reset_pilot`).
        technician.on_reset = lambda: reset_pilot(holder)
        # Déclaration d'arrivée en langage naturel : le modèle complète seulement les champs non reconnus.
        technician.extractor = getattr(assistant.orchestrator, "extract_arrival", None)
        # Nouvelle demande d'un collaborateur : le technicien est prévenu directement dans Teams.
        assistant.on_ticket_created = lambda event: technician.alert(event, send)
        if hr is not None:
            hr.extractor = technician.extractor
            # Support / automatisation → RH : étape, compte créé, retard. RH → support : arrivée déclarée, relance,
            # réunion de remise proposée ou confirmée. RH → nouvel arrivant : créneau proposé ou confirmé.
            technician.on_event = lambda event: hr.notify_event(event, send)
            hr.on_event = lambda event: technician.alert(event, send)
            hr.on_change = technician.on_change

        async def handover_answer(event: dict[str, Any]) -> None:
            # Réponse du nouvel arrivant au créneau : RH et technicien prévenus dans Teams.
            if hr is not None:
                await hr.notify_event(event, send)
            await technician.alert(event, send)

        assistant.on_handover_answer = handover_answer
    make_scheduler, workiq_tokens = workiq_factory(conversations, bridge_key)
    if technician is not None and make_scheduler is not None:
        shared = tuple(p.strip() for p in os.getenv('WORKIQ_SUPPORT_CALENDARS', '').split(',') if p.strip())
        # Agenda délégué du technicien (Work IQ : toolbox Foundry ou appel direct), droits du technicien.
        technician.scheduler = make_scheduler(shared)
        if hr is not None:
            # Agenda délégué des RH (rendez-vous d'accueil), droits de l'utilisatrice RH.
            hr.scheduler = make_scheduler(())
        workiq_turn = getattr(assistant.orchestrator, "workiq_turn", None)
        if workiq_turn is not None and workiq_functions_enabled():
            # Questions libres des espaces : le modèle appelle les fonctions Work IQ (function calling).
            for desk in (technician, hr):
                if desk is not None:
                    desk.workiq_agent = workiq_turn
    writer_factory = None
    if make_scheduler is not None and (workiq_tokens is not None
                                       or os.getenv('WORKIQ_CALENDAR_ENDPOINT', '').strip()):
        from ..calendar_flow import SUBJECT
        from ..workiq_scheduling import personal_calendar_writer

        # « Bloquer dans mon agenda » côté collaborateur : écriture déléguée dans son seul agenda, après
        # confirmation explicite (droits de la personne du tour Teams, jamais un jeton applicatif).
        personal = make_scheduler(())
        writer_factory = lambda _identity: personal_calendar_writer(personal, SUBJECT)  # noqa: E731
    holder["calendar_writer"] = writer_factory is not None
    register_handlers(app, assistant, settings.expected_tenant_id, pre_turn=demo.sync if demo else None,
                      technician=technician, trusted_activity=hosted_activity,
                      calendar_writer_factory=writer_factory, hr=hr, newcomer_space=newcomer, newcomer=newcomer_desk)
    bridge = None
    if profiles and bridge_key:
        from ..copilot_bridge import CopilotBridge

        # Pont de l'agent déclaratif Copilot (serveur MCP) : mêmes données et notifications que Teams.
        bridge = CopilotBridge(profiles, settings.ticketing_api_base_url, transport, conversations,
                               bytes.fromhex(bridge_key), technician=technician, hr=hr, send=send)
        # Mode Work IQ direct : la page de connexion du serveur MCP relaie le jeton chiffré par ce pont.
        bridge.workiq_tokens = workiq_tokens
    holder.update(host=host, assistant=assistant, demo=demo, technician=technician, hr=hr, newcomer=newcomer_desk,
                  send=send,
                  pilot=pilot, profiles=profiles, conversations=conversations, bridge=bridge, transport=transport,
                  itsm_mode=itsm_mode() if profiles else 'none')
    return host


def itsm_transport(profiles: PilotProfiles, bridge_key: str) -> tuple[Any, Any]:
    """(transport httpx du ticketing, pilote réinitialisable) selon `ITSM_MODE`.

    `mcp` : le ticketing vit dans le microservice MCP (passerelle ITSM) ; `embedded` (repli) : bouchon dans l'agent,
    état dans le stockage Foundry.
    """
    import httpx

    from ..itsm_mcp import McpItsmTransport, McpPilot, client_from_env

    if itsm_mode() == 'mcp':
        if not bridge_key:
            raise ValueError('ITSM_MODE=mcp : clé du pont Copilot requise (signature de l’en-tête utilisateur).')
        client = client_from_env(bytes.fromhex(bridge_key))
        logger.warning('itsm_mode=mcp url=%s', client.url)
        return McpItsmTransport(client), McpPilot(client, profiles.technician)
    from mock_api.app import create_app
    from mock_api.pilot_case import FoundryCaseBackend, PilotCase

    # Même API HTTP/Swagger, mais sans ouvrir de port acceptant X-User-Object-Id,
    # ni perdre le contexte Foundry du tour en passant sur un serveur loopback.
    pilot = PilotCase(FoundryCaseBackend(profiles.tenant))
    return httpx.ASGITransport(app=create_app(pilot=pilot)), pilot


async def itsm_e2e(holder: dict[str, Any], base_url: str, reset: bool = True) -> dict[str, Any]:
    """Parcours de bout en bout sur le transport des espaces (RH → technicien → nouvel arrivant), sans donnée réelle.

    Chaque étape rend un statut ; aucun contenu de dossier ni identifiant n'est renvoyé. `reset` remet la démo à zéro.
    """
    import uuid
    from contextlib import AsyncExitStack
    from datetime import date, datetime, time, timedelta, timezone

    import httpx
    from mock_api.store import OTHER_COLLABORATOR_ID

    profiles, transport = holder.get('profiles'), holder.get('transport')
    if profiles is None or transport is None:
        raise LookupError('pilot_disabled')
    steps: list[dict[str, Any]] = []
    run_id = uuid.uuid4().hex[:12]

    def check(name: str, ok: bool, **extra: Any) -> None:
        steps.append({'step': name, 'ok': bool(ok), **extra})

    async def client(stack: AsyncExitStack, oid: str) -> httpx.AsyncClient:
        http = await stack.enter_async_context(httpx.AsyncClient(
            base_url=base_url, transport=transport, trust_env=False, headers={'X-User-Object-Id': oid}, timeout=60))
        me = await http.get('/api/me')
        if me.status_code == 200:
            http.headers['X-CSRF-TOKEN'] = me.json()['csrfToken']
        return http

    hr_oid, tech_oid, new_oid = profiles.hr, profiles.technician, profiles.newcomer
    if reset:
        # Démo repartie de zéro avant et après : le dossier pilote est déclaré par la sonde.
        await reset_pilot(holder)
    async with AsyncExitStack() as stack:
        tech, newcomer = await client(stack, tech_oid), await client(stack, new_oid)
        me = (await tech.get('/api/me')).json()
        check('support_session', me.get('canSupport') is True)
        mine = await newcomer.get('/api/me')
        check('newcomer_session', mine.status_code == 200 and not mine.json().get('canSupport'))
        denied = await newcomer.get('/api/tickets', params={'support': 'true'})
        check('newcomer_support_queue_denied', denied.status_code == 403, status=denied.status_code)
        case_id = None
        if hr_oid:
            hr = await client(stack, hr_oid)
            session = (await hr.get('/api/me')).json()
            check('hr_session', session.get('canFollowArrivals') is True)
            arrival = {'name': 'Camille (pilote fictif)', 'arrivingUserId': OTHER_COLLABORATOR_ID,
                       'arrivalDate': (date.today() + timedelta(days=14)).isoformat()}
            declared = await hr.post('/api/onboarding', json=arrival, headers={'Idempotency-Key': str(uuid.uuid4())})
            check('hr_declares_arrival', declared.status_code in (200, 201), status=declared.status_code)
            case_id = declared.json().get('id') if declared.status_code in (200, 201) else None
        if case_id:
            detail = await tech.get(f'/api/tickets/{case_id}', params={'support': 'true'})
            check('support_reads_case', detail.status_code == 200, status=detail.status_code)
            record = detail.json()
            tasks = {t['key']: t for t in record['tasks']}
            if hr_oid:
                refused = await hr.patch(f"/api/tickets/{case_id}/tasks/{tasks['hardware']['id']}",
                                         json={'expectedVersion': 1, 'done': True})
                check('hr_cannot_tick_technical_step', refused.status_code == 403, status=refused.status_code)
            # Parcours métier : compte par l'automatisation (identité du support, comme la routine), puis le
            # technicien prépare matériel et logiciels ; les RH proposent la réunion ; le nouvel arrivant accepte.
            for key in ('account', 'hardware', 'software'):
                ticked = await tech.patch(f"/api/tickets/{case_id}/tasks/{tasks[key]['id']}",
                                          json={'expectedVersion': tasks[key]['version'], 'done': True})
                check(f'{key}_done', ticked.status_code == 204, status=ticked.status_code)
            seen = await newcomer.get(f'/api/tickets/{case_id}')
            view = seen.json() if seen.status_code == 200 else {}
            check('newcomer_sees_progress', seen.status_code == 200 and view['ticket'].get('done', 0) >= 3,
                  status=seen.status_code)
            check('newcomer_no_internal_notes', all(c.get('visibility') == 'public' for c in view.get('comments', [])))
            if hr_oid:
                version = view['onboarding']['version']
                start = datetime.combine(date.today() + timedelta(days=14), time(10, 0), timezone.utc)
                slot = {'expectedVersion': version, 'startAt': start.isoformat(),
                        'endAt': (start + timedelta(minutes=30)).isoformat()}
                forbidden = await newcomer.post(f'/api/tickets/{case_id}/handover', json=slot)
                check('newcomer_cannot_propose_slot', forbidden.status_code == 403, status=forbidden.status_code)
                proposed = await hr.post(f'/api/tickets/{case_id}/handover', json=slot)
                check('hr_proposes_handover', proposed.status_code == 204, status=proposed.status_code)
                current = (await newcomer.get(f'/api/tickets/{case_id}')).json()['onboarding']
                check('slot_proposed_not_confirmed', current.get('handoverStatus') == 'proposed')
                answer = await newcomer.post(f'/api/tickets/{case_id}/handover/response',
                                             json={'expectedVersion': current['version'], 'accept': True})
                check('newcomer_accepts_slot', answer.status_code == 204, status=answer.status_code)
                final = (await hr.get(f'/api/tickets/{case_id}')).json()['onboarding']
                check('slot_accepted_by_newcomer', (final.get('handoverStatus'), final.get('handoverAnsweredBy'))
                      == ('accepted', 'newcomer'))
        categories = (await newcomer.get('/api/categories')).json()
        category = next(c for c in categories if c.get('kind') == 'request')
        key = str(uuid.uuid5(uuid.NAMESPACE_URL, f'itsm-e2e:{run_id}'))
        request = {'categoryId': category['id'], 'title': 'Sonde de bout en bout', 'description': 'Test automatisé.'}
        first = await newcomer.post('/api/tickets', json=request, headers={'Idempotency-Key': key})
        again = await newcomer.post('/api/tickets', json=request, headers={'Idempotency-Key': key})
        check('newcomer_creates_request', first.status_code == 201, status=first.status_code)
        check('request_idempotent', again.status_code == 200
              and again.json().get('reference') == first.json().get('reference'), status=again.status_code)
        internal = await newcomer.post(f"/api/tickets/{first.json().get('id')}/comments",
                                       json={'body': 'note', 'internal': True})
        check('newcomer_internal_note_denied', internal.status_code == 403, status=internal.status_code)
        queue = await tech.get('/api/tickets', params={'support': 'true'})
        check('support_sees_request', queue.status_code == 200
              and any(r.get('reference') == first.json().get('reference') for r in queue.json()))
    if reset:
        check('demo_reset', 'caseRemoved' in await reset_pilot(holder))
    return {'itsmMode': holder.get('itsm_mode'), 'ok': all(s['ok'] for s in steps), 'steps': steps}


async def write_probe(scheduler: Any, task: str, payload: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    """Diagnostic des écritures déléguées, au nom de l'utilisateur qui invoque l'agent (aucune donnée métier).

    `calendar_probe` : crée un vrai événement (participants facultatifs `attendees`) le lendemain à 19 h, puis
    l'annule aussitôt (participants prévenus). `mail_probe` : envoie un e-mail de test sans secret à `to`.
    """
    import re
    from datetime import datetime, time, timedelta

    from ..workiq_scheduling import PARIS, WorkIQConsentRequired

    email = re.compile(r'^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$')
    toolbox = lambda endpoint: endpoint.split('/toolboxes/')[-1].split('/')[0]  # noqa: E731
    try:
        if task == "mail_probe":
            to = str(payload.get("to") or "").strip()
            if not email.fullmatch(to):
                return {"error": "to_required"}
            outcome, message_id = await scheduler.send_mail_detail(
                to=[to], subject="[POC accueil] Diagnostic d’envoi d’e-mail",
                html="<p>Test technique de l’assistant d’accueil (serveur Mail Microsoft 365). Aucun secret.</p>",
                call_headers=headers)
            return {"outcome": outcome, "messageId": message_id, "toolbox": toolbox(scheduler.mail_endpoint)}
        attendees = [a.strip() for a in payload.get("attendees") or [] if email.fullmatch(str(a).strip())][:3]
        day = datetime.now(PARIS).date() + timedelta(days=1)
        start = datetime.combine(day, time(19, 0), PARIS)
        event = await scheduler.create_event(
            subject="[POC accueil] Diagnostic d’invitation (annulée aussitôt)", start=start,
            end=start + timedelta(minutes=15), attendees=attendees, location="Diagnostic",
            html="<p>Test technique de l’assistant d’accueil : invitation annulée automatiquement.</p>",
            call_headers=headers)
        cancelled = await scheduler.cancel_event(event["id"], "Test technique : invitation annulée.",
                                                 call_headers=headers)
        return {"eventId": event["id"], "isOrganizer": event.get("isOrganizer"), "isDraft": event.get("isDraft"),
                "attendees": len(event.get("attendees") or []), "cancelled": cancelled,
                "toolbox": toolbox(scheduler.calendar_endpoint)}
    except WorkIQConsentRequired:
        return {"error": "consent_required"}
    except Exception as exc:  # noqa: BLE001
        return {"error": type(exc).__name__, "detail": str(exc)[:120]}


def workiq_mode() -> str:
    """`WORKIQ_MODE` : `toolbox` (défaut, toolboxes Foundry) ou `direct` (appel du code, jeton délégué)."""
    mode = (os.getenv('WORKIQ_MODE') or 'toolbox').strip().lower()
    if mode not in ('toolbox', 'direct'):
        raise ValueError('WORKIQ_MODE attendu : toolbox ou direct.')
    return mode


def workiq_functions_enabled() -> bool:
    """Fonctions Work IQ exposées au modèle : `WORKIQ_FUNCTIONS=1`, actif par défaut en mode direct seulement."""
    value = os.getenv('WORKIQ_FUNCTIONS', '').strip()
    return value == '1' if value else workiq_mode() == 'direct'


def workiq_factory(conversations: Any, bridge_key: str) -> tuple[Any, Any]:
    """(fabrique de planificateur Work IQ ou None, jetons délégués du mode direct ou None)."""
    if workiq_mode() == 'direct':
        if conversations is None or not bridge_key:
            logger.error('workiq_direct_disabled: stockage de l’hôte et clé du pont Copilot requis')
            return None, None
        from ..workiq_auth import direct_tokens_from_env
        from ..workiq_direct import direct_scheduler

        try:
            tokens = direct_tokens_from_env(conversations, bytes.fromhex(bridge_key))
        except Exception as exc:  # noqa: BLE001 - Work IQ désactivé, l'agent démarre.
            logger.error('workiq_direct_disabled: %s: %s', type(exc).__name__, str(exc)[:200])
            return None, None
        return (lambda shared=(): direct_scheduler(tokens, os.environ, shared)), tokens
    endpoint = os.getenv('WORKIQ_TOOLBOX_ENDPOINT', '').strip()
    if not endpoint:
        return None, None
    from ..workiq_scheduling import hosted_scheduler

    calendar = os.getenv('WORKIQ_CALENDAR_ENDPOINT', '').strip()
    mail = os.getenv('WORKIQ_MAIL_ENDPOINT', '').strip()
    return (lambda shared=(): hosted_scheduler(endpoint, shared, calendar, mail)), None


def copilot_bridge_key() -> str:
    """Clé du pont Copilot : COPILOT_BRIDGE_KEY, ou secret Key Vault (COPILOT_BRIDGE_KEY_SECRET_URI)."""
    from ..secret_store import resolve_secret

    try:
        return resolve_secret('COPILOT_BRIDGE_KEY')
    except Exception as exc:  # noqa: BLE001 - le pont reste désactivé, l'agent démarre.
        logger.warning('copilot_bridge_key_unavailable: %s', type(exc).__name__)
        return ''


def start_embedded_mock_api(base_url: str) -> None:
    """Démo hébergée : lance le bouchon de ticketing dans le conteneur (127.0.0.1 uniquement)."""
    import threading
    from urllib.parse import urlparse

    import uvicorn
    from mock_api.app import create_app

    url = urlparse(base_url)
    if url.hostname not in ("127.0.0.1", "localhost"):
        raise ValueError("EMBEDDED_MOCK_API exige un TICKETING_API_BASE_URL local (127.0.0.1).")
    server = uvicorn.Server(uvicorn.Config(create_app(), host='127.0.0.1', port=url.port or 80, log_level='warning'))
    threading.Thread(target=server.run, name="embedded-mock-api", daemon=True).start()
    logger.warning("Bouchon de ticketing embarqué (données fictives) sur %s", base_url)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    settings = Settings.from_env()
    if os.environ.get("EMBEDDED_MOCK_API", "").strip() == "1" and pilot_profiles(settings) is None:
        start_embedded_mock_api(settings.ticketing_api_base_url)
    host = build_host(settings)
    from ..telemetry import install_safe_attributes

    install_safe_attributes()
    port = os.environ.get("PORT")
    host.run(host="0.0.0.0", port=int(port) if port else None)


if __name__ == "__main__":
    main()
