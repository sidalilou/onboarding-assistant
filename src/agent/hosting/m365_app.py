"""Handlers M365 Agents SDK → `OnboardingAssistant`.

API vérifiée sur `microsoft-agents-hosting-core` / `microsoft-agents-activity` 1.9.0
(dépendances transitives d'`azure-ai-agentserver-activity` 1.0.0) :
- `AgentApplication[TurnState](storage=...)` ; décorateurs `activity(type)`,
  `conversation_update("membersAdded")` ;
- `context.streaming_response` : `queue_informative_update` / `queue_text_chunk`
  (synchrones) puis `end_stream()` (asynchrone) ;
- `Attachment(content_type=..., content=...)` pour les Adaptive Cards.
Les cartes M365 utilisent `Action.Submit` : l'action arrive dans un `message`
(`activity.value`). L'invoke `adaptiveCard/action` (Action.Execute) est aussi géré.
"""

from __future__ import annotations

import html
import inspect
import logging
import re
import time
from typing import Any

from ..assistant import OnboardingAssistant, Reply
from ..cards import ADAPTIVE_CARD_CONTENT_TYPE
from ..identity import IdentityError, UserIdentity

logger = logging.getLogger(__name__)
COPILOT_CHANNEL = "msteams:COPILOT"

CARD_ACTIONS = {
    "confirm_ticket", "cancel_ticket", "confirm_comment", "cancel_comment",
    "show_progress", "start_request", "track_ticket", "request_other_slot",
    "list_tickets", "show_handover", "show_briefing", "faq",
    "preview_calendar_slot", "confirm_calendar_slot", "accept_handover_slot", "decline_handover_slot",
}


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


def _get(obj: Any, *names: str) -> Any:
    for name in names:
        if obj is None:
            return None
        obj = obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)
    return obj


def plain_text(value: Any) -> str | None:
    """Texte Teams → texte brut : retire mentions et balises HTML, espaces insécables et doublons."""
    if not isinstance(value, str):
        return None
    value = re.sub(r"<at>.*?</at>", " ", value, flags=re.S | re.I)
    value = html.unescape(re.sub(r"<[^>]+>", " ", value)).replace("\u00a0", " ").replace("\u202f", " ")
    return " ".join(value.split()) or None


def tenant_from_activity(activity: Any) -> str | None:
    return (
        _get(activity, "conversation", "tenant_id")
        or _get(activity, "conversation", "tenantId")
        or _get(activity, "channel_data", "tenant", "id")
        or _get(activity, "channelData", "tenant", "id")
    )


def identity_from_activity(activity: Any, expected_tenant_id: str | None = None) -> UserIdentity:
    sender = _get(activity, "from_property") or _get(activity, "from")
    return UserIdentity.from_activity_sender(
        _get(sender, "aad_object_id") or _get(sender, "aadObjectId"),
        _get(sender, "name") or "",
        tenant_id=tenant_from_activity(activity),
        expected_tenant_id=expected_tenant_id,
    )


def is_personal(activity: Any) -> bool:
    conversation_type = _get(activity, "conversation", "conversation_type") or _get(activity, "conversation", "conversationType")
    return conversation_type in (None, "personal")


def card_action_data(activity: Any) -> dict[str, Any] | None:
    """Action.Submit → `activity.value` ; Action.Execute → invoke `adaptiveCard/action` (`value.action.data`)."""
    value = _get(activity, "value")
    if not isinstance(value, dict):
        return None
    if _get(activity, "name") == "adaptiveCard/action":
        data = _get(value, "action", "data")
        if isinstance(data, dict):
            action = data.get("action") or _get(value, "action", "verb")
            return {**data, "action": action} if isinstance(action, str) else None
    if isinstance(value.get('action'), str) and value['action'] in CARD_ACTIONS:
        return value
    return None


NEWCOMER_CLOSED = ('Cet assistant accompagne les RH et le support pendant l’onboarding. Les informations utiles vous '
                   'sont transmises par votre manager ou les RH.')


def typing_activity() -> Any:
    """Indicateur de saisie : une Activity (un dictionnaire n'est pas accepté par send_activity)."""
    from microsoft_agents.activity import Activity, ActivityTypes

    return Activity(type=ActivityTypes.typing)


class TurnSink:
    """`ReplySink` au-dessus d'un `TurnContext`."""

    def __init__(self, context: Any) -> None:
        self.context = context
        self.stream = getattr(context, "streaming_response", None)
        self._buffer: list[str] = []

    async def informative(self, text: str) -> None:
        if self.stream is not None:
            await _maybe_await(self.stream.queue_informative_update(text))
        else:
            await _maybe_await(self.context.send_activity(typing_activity()))

    async def chunk(self, text: str) -> None:
        if self.stream is not None:
            await _maybe_await(self.stream.queue_text_chunk(text))
        else:
            self._buffer.append(text)

    async def end(self) -> None:
        if self.stream is not None:
            await _maybe_await(self.stream.end_stream())
        elif self._buffer:
            await self.send(Reply("".join(self._buffer)))
            self._buffer.clear()

    async def send(self, reply: Reply) -> None:
        await _maybe_await(self.context.send_activity(reply_activity(reply)))


def _reference_dict(activity: Any) -> dict[str, Any]:
    reference = activity.get_conversation_reference()
    if hasattr(reference, "model_dump"):
        reference = reference.model_dump(mode="json", by_alias=True, exclude_none=True)
    return dict(reference)


def reply_activity(reply: Reply) -> Any:
    from microsoft_agents.activity import Activity, ActivityTypes, Attachment

    fields: dict[str, Any] = {"type": ActivityTypes.message}
    if reply.text:
        fields["text"] = reply.text
    if reply.cards:
        fields["attachments"] = [Attachment(content_type=ADAPTIVE_CARD_CONTENT_TYPE, content=c) for c in reply.cards]
    return Activity(**fields)


def register_handlers(
    app: Any, assistant: OnboardingAssistant, expected_tenant_id: str | None = None, pre_turn: Any = None,
    *, calendar_writer_factory: Any = None, technician: Any = None, trusted_activity: Any = None, hr: Any = None,
    newcomer_space: bool = True, newcomer: Any = None,
) -> Any:
    """Enregistre les handlers sur une `AgentApplication` existante (ex. `host.agent_app`)."""
    # Espaces (technicien, RH, arrivant du jour J en mode agentique) : un compte Teams = un espace, choisi par l'OID
    # vérifié.
    desks = {d.owner: d for d in (technician, hr, newcomer) if d is not None and d.owner}
    prefixes = {'pilot_technician': technician, 'pilot_hr': hr}

    async def prepare() -> None:
        if pre_turn is None:
            return
        try:
            await pre_turn()
        except Exception:  # noqa: BLE001 — la synchro de démo ne doit jamais bloquer un tour
            logger.warning("pre_turn_failed")

    async def safe_identity(context: Any) -> UserIdentity | None:
        try:
            activity = context.activity
            identity = identity_from_activity(activity, expected_tenant_id)
            if technician is not None:
                profiles = technician.profiles
                channel = _get(activity, 'channel_id') or _get(activity, 'channelId')
                scope = _get(activity, 'conversation', 'conversation_type') or _get(activity, 'conversation', 'conversationType')
                tenants = (_get(activity, 'conversation', 'tenant_id'), _get(activity, 'conversation', 'tenantId'),
                           _get(activity, 'channel_data', 'tenant', 'id'), _get(activity, 'channelData', 'tenant', 'id'))
                # Copilot (custom engine agent) ouvre une conversation 1:1 sans toujours la typer « personal » :
                # seuls les espaces partagés (conversation de groupe, canal) sont refusés.
                # Microsoft 365 Copilot : canal « msteams:COPILOT », fil 1:1 typé « groupChat ».
                copilot = channel == COPILOT_CHANNEL
                checks = {'tenant': identity.tenant_id == profiles.tenant, 'channel': channel in ('msteams', COPILOT_CHANNEL),
                          'scope': scope not in ('groupChat', 'channel') or (copilot and scope == 'groupChat'),
                          'tenants': not any(t and str(t).lower() != profiles.tenant for t in tenants),
                          'pilot': identity.object_id in profiles.employees | set(desks),
                          'trusted': bool(trusted_activity and trusted_activity(identity))}
                if not all(checks.values()):
                    logger.warning('identity_rejected failed=%s channel=%s scope=%s',
                                   ','.join(k for k, ok in checks.items() if not ok), channel, scope)
                    raise IdentityError('Conversation non autorisée.')
            # Work IQ direct : le jeton délégué utilisé dans ce tour est celui de cette identité vérifiée.
            from ..workiq_auth import bind_user

            bind_user(identity.object_id, identity.tenant_id)
            return identity
        except IdentityError as exc:
            logger.warning('identity_error: %s', exc)
            await context.send_activity("Je ne peux pas vous identifier (compte organisationnel requis).")
            return None

    async def dispatch_card(context: Any, identity: UserIdentity, data: dict, sink: TurnSink) -> None:
        if data.get("action") not in ("preview_calendar_slot", "confirm_calendar_slot"):
            await assistant.on_card_action(identity, data, sink)
            return
        activity = context.activity
        chat_type = _get(activity, "conversation", "conversation_type") or _get(activity, "conversation", "conversationType")
        channel = _get(activity, "channel_id") or _get(activity, "channelId")
        one_to_one = (chat_type == "personal" and channel == "msteams") or channel == COPILOT_CHANNEL
        if not one_to_one or not expected_tenant_id:
            await context.send_activity("Ouvrez la conversation personnelle Teams avec votre compte du pilote.")
            return
        writer = None
        if calendar_writer_factory is not None and data["action"] == "confirm_calendar_slot":
            writer = calendar_writer_factory(identity)
        await assistant.on_card_action(identity, data, sink, calendar_writer=writer)

    async def technician_turn(context: Any, identity: UserIdentity, *, install: bool = False) -> bool:
        if technician is None:
            return False
        raw = _get(context.activity, 'value')
        data = card_action_data(context.activity) or raw
        # Un message tapé peut porter un `value` résiduel ({} ou état de carte) : seul un `action` compte.
        if not (isinstance(data, dict) and isinstance(data.get('action'), str) and data['action']):
            data = None
        desk = desks.get(identity.object_id)
        if desk is not None:
            try:
                # Notifications push : seulement vers la conversation Teams 1:1, jamais vers un fil Copilot.
                if is_personal(context.activity) and (_get(context.activity, 'channel_id')
                                                      or _get(context.activity, 'channelId')) == 'msteams':
                    await desk.remember(_reference_dict(context.activity))
            except Exception:  # noqa: BLE001 — le proactif ne doit jamais bloquer la réponse
                logger.warning("desk_remember_failed")
            # Indicateur de saisie pendant une recherche Work IQ (une vingtaine de secondes).
            desk.progress = lambda: context.send_activity(typing_activity())
            reply = await desk.turn(identity, None if install else data,
                                    None if install else plain_text(_get(context.activity, 'text')) or '')
            if reply.text or reply.cards:
                # Réponse vide : accueil déjà affiché, ou espace arrivant pas encore ouvert à l'installation.
                await TurnSink(context).send(reply)
            # La réponse est déjà partie ; on garde la requête ouverte le temps de prévenir les autres profils.
            drain = getattr(desk, 'drain', None)
            if callable(drain):
                await drain()
            return True
        action = str(data.get('action', '')) if isinstance(data, dict) else ''
        if any(action.startswith(prefix) for prefix in prefixes):
            await context.send_activity('Action réservée à un autre profil du pilote.')
            return True
        return False

    @app.activity("message")
    async def on_message(context: Any, _state: Any) -> None:
        identity = await safe_identity(context)
        if identity is None or await technician_turn(context, identity):
            return
        if not newcomer_space:
            await context.send_activity(NEWCOMER_CLOSED)
            return
        await prepare()
        if is_personal(context.activity):
            try:
                await assistant.remember_conversation(identity, _reference_dict(context.activity))
            except Exception:  # noqa: BLE001 — le proactif ne doit jamais bloquer la réponse
                logger.warning("remember_conversation_failed")
        data = card_action_data(context.activity)
        sink = TurnSink(context)
        if data is not None:
            await dispatch_card(context, identity, data, sink)
            # Nouvelle demande : la notification au technicien part avant la fin de la requête hébergée.
            drain = getattr(assistant, 'drain', None)
            if callable(drain):
                await drain()
            return
        streaming = is_personal(context.activity) and sink.stream is not None
        await assistant.on_message(identity, context.activity.text or "", sink, streaming=streaming)

    @app.activity("invoke")
    async def on_invoke(context: Any, _state: Any) -> None:
        from microsoft_agents.activity import Activity, ActivityTypes, InvokeResponse

        data = card_action_data(context.activity)
        if technician is not None and (_get(context.activity, 'name') != 'adaptiveCard/action'
                                       or not isinstance(_get(context.activity, 'value', 'action', 'data'), dict)):
            data = None
        if data is not None:
            identity = await safe_identity(context)
            handled = identity is None or await technician_turn(context, identity)
            if not handled and not newcomer_space:
                await context.send_activity(NEWCOMER_CLOSED)
            elif not handled:
                await prepare()
                await dispatch_card(context, identity, data, TurnSink(context))
                drain = getattr(assistant, 'drain', None)
                if callable(drain):
                    await drain()
        await context.send_activity(
            Activity(type=ActivityTypes.invoke_response, value=InvokeResponse(status=200, body={}))
        )

    install_screens: dict[str, float] = {}

    async def installed(context: Any) -> None:
        identity = await safe_identity(context)
        if identity is None:
            return
        if (_get(context.activity, 'channel_id') or _get(context.activity, 'channelId')) == COPILOT_CHANNEL:
            # Ouverture d'un fil Copilot : pas d'accueil ni de référence proactive (le push reste dans Teams) ;
            # les démarreurs du manifeste et « bonjour » suffisent.
            return
        desk = desks.get(identity.object_id)
        if desk is not None:
            # Une installation Teams émet installationUpdate ET membersAdded, parfois sur deux sessions hébergées
            # différentes : un seul écran, dédupliqué dans le stockage partagé (et en mémoire en repli).
            now = time.monotonic()
            if now - install_screens.get(identity.object_id, float('-inf')) < 60:
                return
            install_screens[identity.object_id] = now
            cards = getattr(desk, 'cards', None)
            if cards is not None and hasattr(cards, 'set_if_absent'):
                try:
                    if not await cards.set_if_absent(f'install-screen:{identity.object_id}:{int(time.time() // 120)}',
                                                     {'at': time.time()}):
                        return
                except Exception:  # noqa: BLE001 — la déduplication ne doit jamais bloquer l'accueil
                    logger.warning("install_dedupe_failed")
        if await technician_turn(context, identity, install=True) or not newcomer_space:
            return
        await prepare()
        await assistant.on_installation(identity, _reference_dict(context.activity), TurnSink(context))

    @app.activity("installationUpdate")
    async def on_installation_update(context: Any, _state: Any) -> None:
        action = _get(context.activity, "action")
        if action in (None, "add"):
            await installed(context)
        elif action == "remove":
            identity = await safe_identity(context)
            if identity is not None:
                await assistant.on_uninstallation(identity)

    @app.conversation_update("membersAdded")
    async def on_members_added(context: Any, _state: Any) -> None:
        recipient_id = _get(context.activity, "recipient", "id")
        added = _get(context.activity, "members_added") or []
        if any(_get(member, "id") == recipient_id for member in added):
            await installed(context)

    return app


def build_agent_application(
    assistant: OnboardingAssistant, storage: Any | None = None, expected_tenant_id: str | None = None, **app_kwargs: Any
) -> Any:
    """`AgentApplication` autonome (hors hôte Foundry : tests de fumée, hôte personnalisé)."""
    from microsoft_agents.hosting.core import AgentApplication, MemoryStorage, TurnState

    app = AgentApplication[TurnState](storage=storage or MemoryStorage(), **app_kwargs)
    return register_handlers(app, assistant, expected_tenant_id)
