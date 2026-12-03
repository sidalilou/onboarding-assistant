"""Logique conversationnelle indépendante du SDK d'hébergement.

Les handlers M365 Agents SDK (`hosting/m365_app.py`) ne font qu'adapter
l'activité entrante vers ces méthodes et un `ReplySink` vers la réponse
(streaming ou message). Les tests appellent directement ces méthodes.

Garde-fou uniforme : **aucune écriture** dans l'API sans action de carte
explicite (`confirm_ticket` / `confirm_comment` + `draftId`). La création est
faite ici, jamais par le modèle, avec la clé d'idempotence du brouillon ; la
référence n'est affichée qu'après succès. Pour l’agenda personnel, seul
`confirm_calendar_slot` peut appeler le writer délégué du tour, après relecture.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol

from httpx import RequestError

from .af_orchestrator import document_citations
from .calendar_flow import (
    CONFIRM, PREVIEW, SUBJECT, CalendarCards, CalendarConsentRequired, CalendarSlot, CalendarUnavailableBeforeWrite,
    CalendarWriter, calendar_command,
)
from .cards import CardNotFound, CardRenderer
from .drafts import DONE, DraftStore
from .identity import UserIdentity
from .knowledge import KnowledgeSource, source_markdown
from .labels import datetime_label, slot_sentence, ticket_status_label
from .orchestrator import Orchestrator
from .progress_delta import legacy_hash, notification_text, progress_snapshot
from .storage import ConversationStore, MemoryConversationStore
from .support_gate import ESCALATE, SupportGate, fold
from .telemetry import event
from .ticketing_client import OperationNotAllowed, TicketingClient, TicketingError
from .tools import COMMENT_MAX, DESCRIPTION_MAX, TITLE_MAX, TITLE_MIN, OnboardingTools, ToolInputError

logger = logging.getLogger(__name__)

INFORMATIVE_UPDATE = "Je consulte vos informations…"
RESET_COMMANDS = {"reset", "/reset", "nouvelle conversation", "recommencer", "effacer l'historique",
                  "effacer l’historique"}
SLOT_ACTIONS = ("show_progress", "show_handover")
SLOT_TOPICS = re.compile(r"remise|\bpc\b|poste|créneau|creneau|ordinateur|matériel|materiel|dossier|arrivée|arrivee|avancement", re.I)
FAQ_MAX_CHARS = 700
# Questions d'avancement : toujours relues en direct dans le ticketing, jamais depuis l'historique du modèle.
STATUS_QUESTION = re.compile(
    r"\b(mon|ma) (dossier|arrivee|onboarding|integration)\b|\bavancement\b|\bprogression\b|\bprochaine etape\b"
    r"|\bou (en est|j en suis|on en est)\b|\bmes etapes\b|\bqu est ce qui (est pret|reste)\b"
)
NOT_STATUS = re.compile(r"\b(ticket|demande|incident|poc-\d+|probleme|bloque|marche pas|fonctionne pas|cree|creer|ouvre|ouvrir)\b")
PROACTIVE_INDEX = "proactive:index"
CALENDAR_STALE = "Cette carte ne correspond plus à un créneau utilisable pour votre compte. Rouvrez « Mon premier jour »."
CALENDAR_UNCERTAIN = ("Je ne peux pas vérifier l’ajout. Consultez votre agenda Outlook avant toute autre action "
                      "et ne créez pas un second événement. Le dossier reste inchangé.")
DRAFT_EXPIRED = "Ce brouillon a expiré ou n'existe plus : rien n'a été créé ni envoyé. Reformulez votre demande pour en préparer un nouveau."


@dataclass
class Reply:
    text: str = ""
    cards: list[dict[str, Any]] = field(default_factory=list)


class ReplySink(Protocol):
    async def informative(self, text: str) -> None: ...
    async def chunk(self, text: str) -> None: ...
    async def end(self) -> None: ...
    async def send(self, reply: Reply) -> None: ...


Notifier = Callable[[dict[str, Any], Reply], Awaitable[None]]


class CollectingSink:
    """Sink mémoire (tests, CLI) : conserve tout ce qui serait envoyé à Teams."""

    def __init__(self) -> None:
        self.informatives: list[str] = []
        self.chunks: list[str] = []
        self.ended = False
        self.replies: list[Reply] = []

    async def informative(self, text: str) -> None:
        self.informatives.append(text)

    async def chunk(self, text: str) -> None:
        self.chunks.append(text)

    async def end(self) -> None:
        self.ended = True

    async def send(self, reply: Reply) -> None:
        self.replies.append(reply)

    @property
    def streamed_text(self) -> str:
        return "".join(self.chunks)


def friendly_error(exc: Exception) -> str:
    if isinstance(exc, ToolInputError):
        return str(exc)
    if isinstance(exc, OperationNotAllowed):
        return "Cette action n'est pas autorisée pour l'assistant."
    if isinstance(exc, TicketingError):
        if exc.status == 429:
            wait = f" dans {exc.retry_after} secondes" if exc.retry_after else " dans un instant"
            return f"Le service de demandes est très sollicité. Réessayez{wait}."
        if exc.status == 404:
            return "Je ne trouve pas cette demande parmi les vôtres."
        if exc.status in (401, 403):
            return "Votre compte n'est pas encore reconnu par le service de demandes. Contactez le support."
        if exc.status in (400, 409):
            return f"La demande a été refusée par le service ({exc.message}). Rien n'a été créé."
        return "Le service de demandes est momentanément indisponible. Réessayez plus tard."
    return "Une erreur inattendue s'est produite. Réessayez plus tard."


def _text(value: Any) -> str:
    return str(value).strip() if isinstance(value, str) else ""


class OnboardingAssistant:
    def __init__(
        self,
        client: TicketingClient,
        orchestrator: Orchestrator,
        knowledge: KnowledgeSource,
        cards: CardRenderer,
        drafts: DraftStore | None = None,
        conversations: ConversationStore | None = None,
        timezone_name: str = "Europe/Paris",
    ) -> None:
        self.client = client
        self.orchestrator = orchestrator
        self.knowledge = knowledge
        self.cards = cards
        self.drafts = drafts or DraftStore()
        self.conversations = conversations or MemoryConversationStore()
        self.employee_profiles = None  # Renseigné uniquement pour le pilote (profils RH, technicien, arrivant).
        self.tz = timezone_name
        self.calendar_cards = CalendarCards(self.conversations, self.drafts.ttl_seconds)
        # Sérialise la notification immédiate et le balayage pour ne jamais prévenir deux fois.
        self._notify_lock = asyncio.Lock()
        # Documentation d'abord : aucun brouillon de demande avant une solution validée, sauf demande explicite.
        self.support_gate = SupportGate(store=self.conversations)
        # Fourni par l'hôte du pilote : prévient le technicien d'une nouvelle demande (hors chemin de réponse).
        self.on_ticket_created: Callable[[dict[str, Any]], Awaitable[None]] | None = None
        # Fourni par l'hôte du pilote : réponse du nouvel arrivant au créneau de remise (RH et technicien prévenus).
        self.on_handover_answer: Callable[[dict[str, Any]], Awaitable[None]] | None = None
        # Pilote : avant la remise du PC, le nouvel arrivant n'a pas de poste. Il ne reçoit que des messages courts
        # (accueil, créneau de remise) et les fonctions qui exigent le poste ne sont mises en avant qu'après.
        self.workstation_gate = False
        self._pending: set[asyncio.Task] = set()
        attach = getattr(orchestrator, "attach_store", None)
        if callable(attach):
            attach(self.conversations)  # l'historique survit aux redémarrages et mises en veille

    def tools_for(self, identity: UserIdentity) -> OnboardingTools:
        if not self._eligible_employee(identity):
            raise OperationNotAllowed('Le profil ne peut pas utiliser les outils collaborateur.')
        return OnboardingTools(identity, self.client, self.drafts, self.knowledge, self.tz)

    # ----------------------------------------------------------------- cards
    def _card(self, name: str, data: dict[str, Any]) -> dict[str, Any] | None:
        try:
            return self.cards.render(name, data)
        except CardNotFound:
            logger.warning("Carte %s introuvable", name)
            return None

    def _with_workstation(self, progress: dict[str, Any] | None) -> bool:
        """Les fonctions qui exigent le poste (demandes, guide détaillé) sont mises en avant après la remise."""
        return not self.workstation_gate or bool((progress or {}).get("handedOver"))

    async def _cards_from(self, tools: OnboardingTools, text: str = "", action: str = "") -> list[dict[str, Any]]:
        a = tools.artifacts
        specs: list[tuple[str, dict[str, Any]]] = []
        if a.progress and action != "show_handover":
            specs.append(("onboarding-progress", {**a.progress, "withWorkstation": self._with_workstation(a.progress)}))
        if a.slot and (action in SLOT_ACTIONS or SLOT_TOPICS.search(text or "")):
            specs.append(("handover-slot", await self._slot_card_data(tools.identity, a.progress or {}, a.slot)))
        if a.tickets:
            specs.append(("my-tickets", {"tickets": a.tickets, "count": len(a.tickets)}))
        if a.ticket:
            specs.append(("ticket-status", {**a.ticket, "hasComments": bool(a.ticket.get("publicComments"))}))
        specs += [("ticket-draft", d) for d in a.ticket_drafts]
        specs += [("comment-draft", d) for d in a.comment_drafts]
        return [card for card in (self._card(n, d) for n, d in specs) if card is not None]

    # -------------------------------------------------------------- messages
    async def on_message(self, identity: UserIdentity, text: str, sink: ReplySink, streaming: bool = False) -> Reply:
        command = (text or "").strip().casefold().strip(" .!?")
        if command in {"mon premier jour", "mon briefing", "briefing", "bonjour"}:
            return await self.on_card_action(identity, {"action": "show_briefing"}, sink)
        if command in RESET_COMMANDS:
            # Repart d'une conversation vierge ; le dossier et les demandes ne sont pas touchés.
            await self.forget_conversation(identity.object_id)
            reply = Reply("Conversation réinitialisée : je repars de zéro. Votre dossier et vos demandes sont "
                          "inchangés. Écrivez « Mon premier jour » pour revoir votre avancement.")
            await sink.send(reply)
            return reply
        is_calendar, at = calendar_command(command)
        if is_calendar:
            if at is None:
                reply = Reply("Indiquez un seul horaire, par exemple « Bloque le créneau à 10h30 ». Rien n’a été ajouté.")
            else:
                try:
                    reply = await self._calendar_preview(identity, at=at)
                except (OperationNotAllowed, TicketingError, ToolInputError) as exc:
                    reply = Reply(friendly_error(exc))
            await sink.send(reply)
            return reply
        folded = fold(text)
        oid = identity.object_id
        if STATUS_QUESTION.search(folded) and not NOT_STATUS.search(folded):
            # L'historique est conservé, mais signalé comme périmé : le modèle relit le dossier en direct
            # au lieu de recopier une réponse antérieure (« dossier introuvable » avant la déclaration).
            await self._mark_stale(oid)
            event("status_fresh_read")
        tools = self.tools_for(identity)
        await self.support_gate.load(oid)
        tools.draft_allowed = self.support_gate.allows_draft(oid, text or "")
        tools.context_topic = self.support_gate.topic(oid)
        parts: list[str] = []
        if streaming:
            await sink.informative(INFORMATIVE_UPDATE)
        try:
            async for chunk in self.orchestrator.stream(text or "", tools):
                parts.append(chunk)
                if streaming:
                    await sink.chunk(chunk)
        except (ToolInputError, OperationNotAllowed, TicketingError) as exc:
            event("message_error", code=getattr(exc, "code", type(exc).__name__), status=getattr(exc, "status", None))
            message = ("\n\n" if parts else "") + friendly_error(exc)
            parts.append(message)
            if streaming:
                await sink.chunk(message)
        if not "".join(parts).strip():
            # Un modèle qui ne renvoie aucun texte ne doit pas laisser un message vide dans Teams.
            event("empty_model_answer")
            message = "Je n’ai pas obtenu de réponse du modèle. Reformulez ou réessayez dans un instant."
            parts.append(message)
            if streaming:
                await sink.chunk(message)
        a = tools.artifacts
        self.support_gate.after_turn(
            oid, searched=a.searched, found=a.found_docs, drafted=bool(a.ticket_drafts),
            text=text or "", citation=next(iter(document_citations(a.citations)), ""),
        )
        await self.support_gate.save(oid)
        if a.draft_refused:
            event("draft_deferred_kb_first")
        reply = Reply("".join(parts), await self._cards_from(tools, text))
        if streaming:
            await sink.end()
            if reply.cards:
                await sink.send(Reply("", reply.cards))
        else:
            await sink.send(reply)
        return reply

    # ---------------------------------------------------------- card actions
    async def on_card_action(
        self, identity: UserIdentity, data: dict[str, Any], sink: ReplySink, *, calendar_writer: CalendarWriter | None = None
    ) -> Reply:
        action = _text((data or {}).get("action"))
        handlers = {
            "confirm_ticket": self._confirm_ticket,
            "cancel_ticket": self._cancel,
            "confirm_comment": self._confirm_comment,
            "cancel_comment": self._cancel,
            "show_progress": self._show_progress,
            "show_briefing": self._show_briefing,
            "start_request": self._start_request,
            "track_ticket": self._track_ticket,
            "request_other_slot": self._request_other_slot,
            "accept_handover_slot": self._accept_slot,
            "decline_handover_slot": self._decline_slot,
            "list_tickets": self._list_tickets,
            "show_handover": self._show_handover,
            "faq": self._faq,
        }
        handler = handlers.get(action)
        event("card_action", action=action or "unknown")
        try:
            if action in (PREVIEW, CONFIRM):
                if set(data) != {"action", "draftId"} or not isinstance(data["draftId"], str):
                    reply = Reply(CALENDAR_STALE)
                elif action == PREVIEW:
                    reply = await self._calendar_preview(identity, source=data["draftId"])
                else:
                    reply = await self._calendar_confirm(identity, data["draftId"], calendar_writer)
            elif handler:
                reply = await handler(identity, data, action)
            else:
                reply = Reply("Action non reconnue.")
        except (ToolInputError, OperationNotAllowed, TicketingError) as exc:
            event("card_action_error", action=action, code=getattr(exc, "code", type(exc).__name__))
            reply = Reply(friendly_error(exc))
        await sink.send(reply)
        return reply

    async def _slot_card_data(self, identity: UserIdentity, progress: dict, data: dict) -> dict:
        slot = CalendarSlot.from_progress(progress, data)
        if slot is None:
            return data
        handle = await self.calendar_cards.issue(PREVIEW, slot.transaction_id(identity))
        return {**data, "calendarCardId": handle}

    async def _calendar_preview(self, identity: UserIdentity, *, source: str | None = None, at: str = "") -> Reply:
        try:
            result = await self.tools_for(identity).get_my_onboarding_progress()
        except RequestError:
            return Reply("Je ne peux pas relire votre créneau dans le dossier pour le moment.")
        slot = CalendarSlot.from_progress(result.get("progress", {}), result.get("handoverSlot"))
        if not slot:
            if (result.get("handoverSlot") or {}).get("slotState") == "proposed":
                return Reply("Ce créneau n’est encore qu’une proposition : répondez d’abord « Ce créneau me convient » "
                             "sur la carte de remise. Rien n’a été ajouté.")
            return Reply("Aucun créneau de remise futur et exploitable n’est proposé dans votre dossier.")
        tx = slot.transaction_id(identity)
        if source is not None and not await self.calendar_cards.valid(source, PREVIEW, tx):
            return Reply(CALENDAR_STALE)
        if at and at != result["handoverSlot"]["slotStartLabel"]:
            return Reply(f"Aucun créneau ne commence à {at} dans votre dossier. Le créneau proposé est : {slot.when(self.tz)}. "
                         "Je n’ai pas préparé d’ajout pour un autre horaire.")
        handle = await self.calendar_cards.issue(CONFIRM, tx)
        if not handle:
            return Reply("L’aperçu de l’agenda n’est pas disponible pour le moment. Aucune action n’a été lancée.")
        card = self._card("calendar-preview", {"subject": SUBJECT, "when": slot.when(self.tz), "draftId": handle})
        return Reply(f"Créneau proposé · dossier {slot.reference}. Vérifiez l’aperçu avant tout ajout.", [card] if card else [])

    def _calendar_manual(self, slot: CalendarSlot, *, again: bool) -> Reply:
        text = ("Pour éviter un doublon, vérifiez d’abord votre agenda : ne rouvrez ce brouillon que si l’événement "
                "n’y figure pas déjà." if again else "Je n’ai rien ajouté à votre agenda. Ouvrez le brouillon "
                "et enregistrez-le vous-même dans Outlook.")
        url = slot.outlook_url()
        card = self._card("calendar-outlook", {"subject": SUBJECT, "when": slot.when(self.tz), "composeUrl": url})
        return Reply(text if card else f"{text} [Ouvrir le brouillon]({url})", [card] if card else [])

    async def _calendar_confirm(self, identity: UserIdentity, handle: str, writer: CalendarWriter | None) -> Reply:
        async with self.calendar_cards.lock((identity.tenant_id, identity.object_id)):
            # Relire après le verrou : une carte en attente ne garde pas un ancien horaire.
            try:
                result = await self.tools_for(identity).get_my_onboarding_progress()
            except (OperationNotAllowed, TicketingError, RequestError, ToolInputError):
                return Reply("Le créneau ne peut pas être vérifié dans votre dossier. Aucune nouvelle action n’a été lancée.")
            slot = CalendarSlot.from_progress(result.get("progress", {}), result.get("handoverSlot"))
            if not slot:
                return Reply(CALENDAR_STALE)
            tx = slot.transaction_id(identity)
            if not await self.calendar_cards.valid(handle, CONFIRM, tx):
                return Reply(CALENDAR_STALE)
            key = f"personal-calendar:{tx}"
            try:
                first = await self.conversations.set_if_absent(key, {"state": "manual" if writer is None else "delegated"})
                state = (await self.conversations.get(key) or {}).get("state")
                if state == "created":
                    return Reply("Ce créneau a déjà été ajouté à votre agenda personnel. Aucun nouvel événement n’a été créé.")
                if state == "manual":
                    return self._calendar_manual(slot, again=not first)
                if state != "delegated" or not first or writer is None:
                    # Une tentative sans résultat vérifié reste terminale, même avec une nouvelle carte.
                    return Reply(CALENDAR_UNCERTAIN)
                try:
                    event_id = await writer(start=slot.start.isoformat(), end=slot.end.isoformat(), transaction_id=tx)
                except CalendarConsentRequired as exc:
                    # Rien n'a été envoyé : la tentative est rouverte pour après le consentement.
                    await self.conversations.delete(key)
                    return Reply("Autorisez une fois l’accès à votre agenda, puis cliquez de nouveau sur « Confirmer "
                                 "pour mon agenda uniquement ». Rien n’a été ajouté.", [{
                                     'type': 'AdaptiveCard', 'version': '1.4', 'body': [
                                         {'type': 'TextBlock', 'weight': 'Bolder', 'wrap': True,
                                          'text': '🔐 Autoriser l’accès à mon agenda (une seule fois)'},
                                         {'type': 'TextBlock', 'wrap': True, 'size': 'Small', 'isSubtle': True,
                                          'text': 'Accès délégué à votre seul agenda, via Work IQ. Connectez-vous avec '
                                                  'votre compte professionnel, fermez l’onglet, puis confirmez à nouveau.'}],
                                     'actions': [{'type': 'Action.OpenUrl', 'title': 'Autoriser', 'url': exc.url}]}])
                except CalendarUnavailableBeforeWrite:
                    await self.conversations.set(key, {"state": "manual"})
                    return self._calendar_manual(slot, again=False)
                if not isinstance(event_id, str) or not event_id.strip():
                    return Reply(CALENDAR_UNCERTAIN)
                await self.conversations.set(key, {"state": "created"})
            except Exception:  # Ne jamais journaliser une réponse du transport délégué ni son jeton.
                event("personal_calendar_unverified")
                return Reply(CALENDAR_UNCERTAIN)
        return Reply(f"Créneau ajouté à votre agenda personnel : {slot.when(self.tz)}. Aucun invité, aucun changement "
                     "dans le dossier et aucune validation auprès du support.")

    async def _confirm_ticket(self, identity: UserIdentity, data: dict[str, Any], _action: str) -> Reply:
        draft = self.drafts.get(data.get("draftId"), identity.object_id, "ticket")
        if draft is None:
            return Reply(DRAFT_EXPIRED)
        async with draft.lock:
            if draft.status == DONE and draft.result:
                return self._ticket_created_reply(draft.result)
            payload = dict(draft.payload)
            for key in ("categoryId", "title", "description"):
                if _text(data.get(key)):
                    payload[key] = _text(data.get(key))
            if not TITLE_MIN <= len(payload["title"]) <= TITLE_MAX:
                return Reply("Le titre doit comporter entre 3 et 200 caractères. Rien n'a été créé.")
            if not 1 <= len(payload["description"]) <= DESCRIPTION_MAX:
                return Reply("La description doit comporter entre 1 et 8000 caractères. Rien n'a été créé.")
            if not DraftStore.update_payload(draft, payload):
                return Reply("Ce brouillon est déjà en cours d'envoi et ne peut plus être modifié. Réessayez la confirmation sans modification.")
            draft.attempted = True
            created = await self.client.create_request(
                identity,
                category_id=draft.payload["categoryId"],
                title=draft.payload["title"],
                description=draft.payload["description"],
                idempotency_key=draft.idempotency_key,
            )
            event("ticket_created", replayed=bool(created.get("replayed")))
            result = {
                "ticketReference": created.get("reference"),
                "ticketTitle": draft.payload["title"],
                "categoryName": "",
                "createdAtLabel": datetime_label(datetime.now(timezone.utc).isoformat(), self.tz),
                "statusLabel": ticket_status_label("new"),
            }
            try:
                detail = await self.client.ticket(identity, created["id"])
                ticket = detail.get("ticket") or {}
                result.update(
                    ticketTitle=ticket.get("title") or result["ticketTitle"],
                    categoryName=ticket.get("category") or "",
                    createdAtLabel=datetime_label(ticket.get("createdAt"), self.tz) or result["createdAtLabel"],
                    statusLabel=ticket_status_label(ticket.get("status")),
                )
            except (TicketingError, OperationNotAllowed, KeyError):
                pass  # la création a réussi : on affiche la référence même sans le détail.
            # Les deux gabarits (m365/cards et repli) lisent des clés différentes.
            result.update(id=created.get("id"), reference=result["ticketReference"], title=result["ticketTitle"],
                          replayed=bool(created.get("replayed")))
            draft.status, draft.result = DONE, result
            # Nouveau sujet après une création : on repasse par la documentation d'abord.
            await self.support_gate.forget(identity.object_id)
            if self.on_ticket_created is not None and not created.get("replayed") and created.get("id"):
                self._spawn(self.on_ticket_created({
                    "kind": "request", "ticket": created["id"], "reference": result["ticketReference"],
                    "title": result["ticketTitle"], "who": (identity.name or "").split(" ")[0]}))
            return self._ticket_created_reply(result)

    def _spawn(self, coroutine: Awaitable[None]) -> None:
        async def guarded() -> None:
            try:
                await coroutine
            except Exception as exc:  # noqa: BLE001 — la notification ne doit jamais faire échouer le tour
                logger.warning("background_notification_failed: %s", type(exc).__name__)

        task = asyncio.create_task(guarded())
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def drain(self, timeout: float = 15) -> None:
        pending = [t for t in self._pending if not t.done()]
        if pending:
            await asyncio.wait(pending, timeout=timeout)

    def _ticket_created_reply(self, result: dict[str, Any]) -> Reply:
        card = self._card("ticket-created", result)
        return Reply(
            f"Votre demande {result['ticketReference']} a bien été créée.",
            [card] if card else [],
        )

    async def _confirm_comment(self, identity: UserIdentity, data: dict[str, Any], _action: str) -> Reply:
        draft = self.drafts.get(data.get("draftId"), identity.object_id, "comment")
        if draft is None:
            return Reply(DRAFT_EXPIRED)
        async with draft.lock:
            reference = draft.payload["ticketReference"]
            if draft.status == DONE:
                return Reply(f"Votre commentaire a déjà été ajouté à la demande {reference}.")
            payload = dict(draft.payload)
            if _text(data.get("body")):
                payload["body"] = _text(data.get("body"))
            if not 1 <= len(payload["body"]) <= COMMENT_MAX:
                return Reply("Le commentaire doit comporter entre 1 et 8000 caractères. Rien n'a été envoyé.")
            if not DraftStore.update_payload(draft, payload):
                return Reply("Ce commentaire est déjà en cours d'envoi et ne peut plus être modifié.")
            draft.attempted = True
            await self.client.comment(identity, draft.payload["ticketId"], draft.payload["body"])
            draft.status, draft.result = DONE, {"ticketReference": reference}
            event("comment_added")
            return Reply(f"Votre commentaire a été ajouté à la demande {reference}.")

    async def _cancel(self, identity: UserIdentity, data: dict[str, Any], action: str) -> Reply:
        kind = "ticket" if action == "cancel_ticket" else "comment"
        draft = self.drafts.get(data.get("draftId"), identity.object_id, kind)
        if draft is None:
            return Reply("Ce brouillon n'existe plus : rien n'a été créé ni envoyé.")
        async with draft.lock:
            if draft.status == DONE:
                return Reply("Ce brouillon a déjà été envoyé : il ne peut plus être annulé.")
            self.drafts.discard(draft)
        if kind == "ticket":
            await self.support_gate.forget(identity.object_id)
        return Reply("Brouillon annulé : rien n'a été créé ni envoyé." if kind == "ticket" else "Commentaire annulé : rien n'a été envoyé.")

    async def _show_briefing(self, identity: UserIdentity, _data: dict[str, Any], _action: str) -> Reply:
        result = await self.tools_for(identity).get_my_onboarding_progress()
        if not result["found"]:
            return Reply(result["message"])
        progress, slot = result["progress"], result["handoverSlot"]
        itinerary = []
        # Avant la remise (pilote), le guide se limite à l'accueil sur site : la première connexion exige le poste.
        sections = ("Horaires et accueil sur site", "Première connexion", "Restauration") \
            if self._with_workstation(progress) else ("Horaires et accueil sur site",)
        for section in sections:
            known = list(getattr(self.knowledge, "passages", []) or [])
            passage = next((p for p in known if p.section == section), None) or next(
                (p for p in self.knowledge.search(section) if p.section == section), None
            )
            if passage:
                itinerary.append({"heading": section, "body": passage.text, "source": source_markdown(passage.citation, passage.url)})
        name = (identity.name or "").split()
        summary = f"{progress['progressLabel']}." if progress['total'] else "Aucune étape renseignée."
        card = self._card("day-one", {
            **progress, "withWorkstation": self._with_workstation(progress),
            "slot": await self._slot_card_data(identity, progress, slot) if slot else None, "guides": itinerary, "greeting": f"Bienvenue {name[0]}" if name else "Bienvenue",
            "summary": summary, "next": progress["nextStepLabel"] if progress["total"] else "Étapes à préciser par le support",
        })
        try:
            await self.remember_briefing_baseline(identity, result)
        except Exception:  # un stockage proactif indisponible ne bloque pas la consultation
            logger.warning("briefing_baseline_unavailable")
        return Reply(f"Mon premier jour · {progress['reference']} — {summary}", [card] if card else [])

    async def _show_progress(self, identity: UserIdentity, _data: dict[str, Any], action: str) -> Reply:
        tools = self.tools_for(identity)
        result = await tools.get_my_onboarding_progress()
        if not result["found"]:
            return Reply(result["message"])
        progress = result["progress"]
        text = f"Votre dossier d'arrivée {progress['reference']} : {progress['progressLabel']}. Prochaine étape : {progress['nextStepLabel']}."
        if result["handoverSlot"]:
            text += " " + slot_sentence(result["handoverSlot"])
        return Reply(text, await self._cards_from(tools, action=action))

    async def _show_handover(self, identity: UserIdentity, _data: dict[str, Any], action: str) -> Reply:
        tools = self.tools_for(identity)
        result = await tools.get_my_onboarding_progress()
        if not result["found"]:
            return Reply(result["message"])
        slot = result["handoverSlot"]
        if not slot:
            return Reply("Aucun créneau de remise n'est encore proposé pour votre poste. Les RH vous proposeront un "
                         "créneau dès que votre PC sera prêt ; je vous préviendrai ici.")
        return Reply(slot_sentence(slot), await self._cards_from(tools, action=action))

    async def _list_tickets(self, identity: UserIdentity, _data: dict[str, Any], _action: str) -> Reply:
        tools = self.tools_for(identity)
        tickets = await tools.list_my_tickets()
        if not tickets:
            return Reply("Vous n'avez aucune demande en cours. Voulez-vous en créer une ? Décrivez simplement votre besoin.")
        plural = "s" if len(tickets) > 1 else ""
        return Reply(f"Vous avez {len(tickets)} demande{plural}.", await self._cards_from(tools))

    async def _faq(self, _identity: UserIdentity, data: dict[str, Any], _action: str) -> Reply:
        topic = _text(data.get("topic"))
        passages = list(getattr(self.knowledge, "passages", []) or [])
        if topic:
            match = next((p for p in passages if p.section == topic), None)
            if match is None:
                found = self.knowledge.search(topic, top=1)
                match = found[0] if found else None
            if match is None:
                return Reply("Je n'ai pas trouvé ce sujet dans la documentation validée.")
            body = match.text if len(match.text) <= FAQ_MAX_CHARS else match.text[:FAQ_MAX_CHARS].rsplit(" ", 1)[0] + "…"
            return Reply(f"**{match.section or match.title}**\n\n{body}\n\nSource : {source_markdown(match.citation, match.url)}")
        topics = [{"topic": p.section, "group": p.title} for p in passages if p.section]
        if not topics:
            return Reply("Posez-moi votre question pratique : je répondrai à partir de la documentation validée.")
        card = self._card("faq-topics", {"topics": topics})
        return Reply("Choisissez un sujet ou posez directement votre question.", [card] if card else [])

    async def _start_request(self, identity: UserIdentity, _data: dict[str, Any], _action: str) -> Reply:
        await self.support_gate.load(identity.object_id)
        self.support_gate.set(identity.object_id, ESCALATE)
        await self.support_gate.save(identity.object_id)
        return Reply("Décrivez votre besoin en une ou deux phrases ; je préparerai un brouillon de demande à vérifier avant toute création.")

    async def _track_ticket(self, identity: UserIdentity, data: dict[str, Any], _action: str) -> Reply:
        reference = _text(data.get("ticketReference")) or _text(data.get("reference"))
        tools = self.tools_for(identity)
        summary = await tools.get_ticket(reference)
        text = f"Demande {summary['reference']} — {summary['title']} : {summary['statusLabel']}."
        if summary["publicComments"]:
            text += f" Dernier message du support : « {summary['publicComments'][-1]['body']} »."
        return Reply(text, await self._cards_from(tools))

    async def _request_other_slot(self, identity: UserIdentity, data: dict[str, Any], _action: str) -> Reply:
        tools = self.tools_for(identity)
        result = await tools.get_my_onboarding_progress()
        if not result["found"]:
            return Reply(result["message"])
        reference = result["progress"]["reference"]
        original = data.get("ticketReference") or data.get("caseReference")
        if original and original != reference:
            return Reply("Cette carte ne correspond plus à votre dossier actuel. Rouvrez « Mon premier jour ».")
        slot = result.get("handoverSlot")
        if not slot or slot.get("slotState") != "proposed":
            return Reply("Aucun créneau n'est en attente de votre réponse. Rien n'a été envoyé.")
        when = f"{slot['slotDateLabel']} de {slot['slotStartLabel']} à {slot['slotEndLabel']}"
        text = lambda value, **extra: {"type": "TextBlock", "text": value, "wrap": True, **extra}
        card = {"type": "AdaptiveCard", "version": "1.4", "body": [
            text("Proposer un autre créneau", weight="Bolder", size="Medium"),
            text(f"Créneau proposé par les RH : {when}. Indiquez vos disponibilités ; les RH vous proposeront un "
                 "nouveau créneau ici."),
            {"type": "Input.Text", "id": "note", "maxLength": 300, "isMultiline": True,
             "placeholder": "Ex. disponible le matin, ou après 14 h"},
            text("Rien n’est envoyé tant que vous ne cliquez pas « Envoyer ma réponse ». Le créneau actuel reste "
                 "proposé, non réservé dans votre agenda.", isSubtle=True, size="Small")],
            "actions": [{"type": "Action.Submit", "title": "Envoyer ma réponse",
                         "data": {"action": "decline_handover_slot", "slotStart": slot["slotStart"],
                                  "ticketReference": reference}},
                        {"type": "Action.Submit", "title": "Revoir le créneau", "data": {"action": "show_handover"}}]}
        return Reply("Précisez vos disponibilités puis envoyez votre réponse aux RH. Rien n’a été envoyé ; le "
                     "créneau reste proposé, non réservé dans votre agenda.", [card])

    async def _answer_slot(self, identity: UserIdentity, data: dict[str, Any], accept: bool) -> Reply:
        """Réponse du nouvel arrivant au créneau proposé par les RH : seul ce clic peut l'accepter."""
        tools = self.tools_for(identity)
        result = await tools.get_my_onboarding_progress()
        if not result["found"]:
            return Reply(result["message"])
        progress, slot = result["progress"], result.get("handoverSlot")
        original = data.get("ticketReference")
        if original and original != progress["reference"]:
            return Reply("Cette carte ne correspond plus à votre dossier actuel. Rouvrez « Mon premier jour ».")
        if not slot or slot.get("slotState") != "proposed":
            if slot and slot.get("slotState") == "accepted":
                return Reply(slot_sentence(slot), await self._cards_from(tools, action="show_handover"))
            return Reply("Aucun créneau n'est en attente de votre réponse. Rien n'a été envoyé.")
        if data.get("slotStart") != slot["slotStart"]:
            reply = Reply("Le créneau a changé depuis cette carte : voici la proposition actuelle. Rien n'a été envoyé.",
                          await self._cards_from(tools, action="show_handover"))
            return reply
        note = " ".join(_text(data.get("note")).split())[:300] or None
        await self.client.respond_handover(identity, progress["ticketId"], expected_version=progress["onboardingVersion"],
                                           accept=accept, note=None if accept else note)
        event("handover_answered", accepted=accept)
        tools = self.tools_for(identity)
        fresh = await tools.get_my_onboarding_progress()
        # La réponse vient de cette conversation : la routine ne la renverra pas comme une nouveauté.
        await self.conversations.set(f"notified:{identity.object_id}", {"snapshot": progress_snapshot(fresh)})
        when = f"le {slot['slotDateLabel']} de {slot['slotStartLabel']} à {slot['slotEndLabel']}"
        if self.on_handover_answer is not None:
            self._spawn(self.on_handover_answer({
                "kind": "handover_answer", "ticket": progress["ticketId"], "reference": progress["reference"],
                "accepted": accept, "label": when, "note": note or "", "by": "newcomer",
                "name": (identity.name or "").split(" ")[0] or "Le nouvel arrivant"}))
        if accept:
            return Reply(f"C’est noté : rendez-vous de remise de votre PC confirmé {when}. Les RH vous envoient "
                         "l’invitation Outlook et le technicien vous remettra le poste. Pensez à votre pièce "
                         "d’identité et à votre smartphone (enrôlement MFA sur place).",
                         await self._cards_from(tools, action="show_handover"))
        return Reply("Votre demande d’un autre créneau est transmise aux RH : ils vous proposeront un nouveau "
                     "créneau ici. Rien n’est réservé dans votre agenda.")

    async def _accept_slot(self, identity: UserIdentity, data: dict[str, Any], _action: str) -> Reply:
        return await self._answer_slot(identity, data, True)

    async def _decline_slot(self, identity: UserIdentity, data: dict[str, Any], _action: str) -> Reply:
        return await self._answer_slot(identity, data, False)

    # ---------------------------------------------------------- installation
    async def on_installation(
        self, identity: UserIdentity, conversation_reference: dict[str, Any], sink: ReplySink
    ) -> Reply | None:
        if not self._eligible_employee(identity):
            return None
        await self.conversations.set(f"conversation:{identity.object_id}", conversation_reference)
        await self._index_user(identity, add=True)
        first = await self.conversations.set_if_absent(f"welcome:{identity.object_id}", {"sent": True})
        if not first:
            return None
        card = self._card("welcome", await self._welcome_data(identity))
        reply = Reply(
            "Bienvenue ! Je peux vous donner l'avancement de votre arrivée, répondre à vos questions pratiques et préparer vos demandes.",
            [card] if card else [],
        )
        await sink.send(reply)
        return reply

    async def _welcome_data(self, identity: UserIdentity) -> dict[str, Any]:
        data: dict[str, Any] = {
            "firstName": (identity.name or "").split(" ")[0],
            "arrivalDateLabel": "à confirmer",
            "caseReference": "en préparation",
            "done": 0,
            "total": 0,
            "withWorkstation": not self.workstation_gate,
        }
        try:
            result = await self.tools_for(identity).get_my_onboarding_progress()
        except (ToolInputError, OperationNotAllowed, TicketingError) as exc:
            event("welcome_progress_error", code=getattr(exc, "code", type(exc).__name__))
            return data
        if result.get("found"):
            progress = result["progress"]
            data.update(
                arrivalDateLabel=progress.get("arrivalDateLabel") or data["arrivalDateLabel"],
                caseReference=progress.get("reference") or data["caseReference"],
                done=progress.get("done", 0),
                total=progress.get("total", 0),
                withWorkstation=self._with_workstation(progress),
            )
        return data

    async def on_uninstallation(self, identity: UserIdentity) -> None:
        """Désinstallation : la référence ne doit plus servir au proactif ; une réinstallation ré-accueille."""
        await self.conversations.delete(f"conversation:{identity.object_id}")
        await self.conversations.delete(f"welcome:{identity.object_id}")
        await self.conversations.delete(f"notified:{identity.object_id}")
        await self.forget_conversation(identity.object_id)
        await self._index_user(identity, add=False)

    async def forget_conversation(self, oid: str) -> None:
        """Efface l'historique de dialogue et le sujet de support (désinstallation, remise à zéro de la démo)."""
        forget = getattr(self.orchestrator, "forget", None)
        if callable(forget):
            result = forget(oid)
            if asyncio.iscoroutine(result):
                await result
        await self.conversations.delete(f"history:{oid}")
        await self.support_gate.forget(oid)

    async def _mark_stale(self, oid: str) -> None:
        mark = getattr(self.orchestrator, "mark_stale", None)
        if callable(mark):
            result = mark(oid)
            if asyncio.iscoroutine(result):
                await result

    # ------------------------------------------------------ autopilot (routine)
    def _eligible_employee(self, identity: UserIdentity) -> bool:
        profiles = self.employee_profiles
        return profiles is None or (identity.tenant_id == profiles.tenant and identity.object_id in profiles.employees)

    async def remember_conversation(self, identity: UserIdentity, conversation_reference: dict[str, Any]) -> None:
        """Rattrapage : un utilisateur installé avant l'index proactif est enregistré à son premier message 1:1."""
        if not self._eligible_employee(identity):
            return
        key = f"conversation:{identity.object_id}"
        stored = await self.conversations.get(key) or {}
        # Un chat personnel recréé change d'identifiant : l'ancienne référence ferait échouer le proactif.
        if (stored.get("conversation") or {}).get("id") != (conversation_reference.get("conversation") or {}).get("id"):
            await self.conversations.set(key, conversation_reference)
        index = await self.conversations.get(PROACTIVE_INDEX) or {}
        if identity.object_id not in (index.get("oids") or {}):
            await self._index_user(identity, add=True)

    async def _index_user(self, identity: UserIdentity, *, add: bool) -> None:
        index = await self.conversations.get(PROACTIVE_INDEX) or {}
        users = dict(index.get("oids") or {})
        if add:
            users[identity.object_id] = {"name": identity.name or "", "tenant": identity.tenant_id or ""}
        else:
            users.pop(identity.object_id, None)
        await self.conversations.set(PROACTIVE_INDEX, {"oids": users})

    async def remember_briefing_baseline(self, identity: UserIdentity, result: dict[str, Any]) -> None:
        """Amorce le suivi avec la lecture du briefing, sans acquitter une notification en attente."""
        if result.get("found"):
            await self.conversations.set_if_absent(
                f"notified:{identity.object_id}", {"snapshot": progress_snapshot(result)}
            )

    async def run_sweep(self, notifier: Notifier) -> dict[str, int]:
        """Balayage déclenché par la routine : prévient chaque utilisateur installé dont le dossier a changé."""
        index = await self.conversations.get(PROACTIVE_INDEX) or {}
        stats = {"users": 0, "notified": 0, "unchanged": 0, "skipped": 0, "errors": 0}
        for oid, info in (index.get("oids") or {}).items():
            stats["users"] += 1
            try:
                stats[await self.notify_user(oid, notifier, info)] += 1
            except Exception as exc:  # noqa: BLE001 — un utilisateur en échec ne bloque pas le balayage
                stats["errors"] += 1
                logger.warning("sweep_user_failed: %s", type(exc).__name__)
        event("sweep_done", **stats)
        return stats

    async def notify_user(self, oid: str, notifier: Notifier, info: dict[str, Any] | None = None) -> str:
        """Prévient un utilisateur si son dossier a changé ; idempotent grâce à l'instantané notifié.

        Appelé immédiatement après une écriture du support et par le balayage de la routine (filet).
        Retourne « notified », « unchanged » ou « skipped ».
        """
        async with self._notify_lock:
            if info is None:
                index = await self.conversations.get(PROACTIVE_INDEX) or {}
                info = (index.get("oids") or {}).get(oid)
                if info is None:
                    return "skipped"
            reference = await self.conversations.get(f"conversation:{oid}")
            if not reference:
                return "skipped"
            identity = UserIdentity(object_id=oid, name=info.get("name") or None, tenant_id=info.get("tenant") or None)
            if not self._eligible_employee(identity):
                return "skipped"
            tools = self.tools_for(identity)
            result = await tools.get_my_onboarding_progress()
            if not result.get("found"):
                return "skipped"
            current = progress_snapshot(result)
            key = f"notified:{oid}"
            record = await self.conversations.get(key) or {}
            previous = record.get("snapshot")
            if previous is None and not record.get("hash") and any(
                    t.get("key") == "account" and t["state"] != "done" for t in result["progress"]["tasks"]):
                # Sans compte, pas encore de Teams ni de PC : les RH suivent l'avancement, le nouvel arrivant
                # reçoit un premier point complet dès que son compte est créé.
                return "skipped"
            if current == previous:
                return "unchanged"
            if previous is None and record.get("hash"):
                # Les anciens marqueurs précèdent les instants ISO ajoutés pour l’agenda personnel.
                slot = result.get("handoverSlot")
                newer = ("slotState", "slotProposed")
                with_instants = {k: v for k, v in slot.items() if k not in newer} if slot else None
                legacy_slot = {k: v for k, v in slot.items() if k not in ("slotStart", "slotEnd", *newer)} if slot else None
                if record["hash"] in (legacy_hash(result), legacy_hash({**result, "handoverSlot": with_instants}),
                                      legacy_hash({**result, "handoverSlot": legacy_slot})):
                    await self.conversations.set(key, {"snapshot": current})
                    return "unchanged"
            reply = await self._notification(tools, result, current, previous)
            if reply is None:
                # Étape technique avant la remise : rien à faire pour le nouvel arrivant, qui n'a pas encore de poste.
                await self.conversations.set(key, {"snapshot": current})
                return "unchanged"
            refreshed = await notifier(reference, reply)
            if isinstance(refreshed, dict) and refreshed != reference:
                # Conversation recréée par l'envoi : les prochaines notifications partent directement.
                await self.conversations.set(f"conversation:{oid}", refreshed)
            await self.conversations.set(key, {"snapshot": current})
            await self._mark_stale(oid)  # l'historique est gardé mais ne doit pas contredire le dossier
            event("proactive_notified")
            return "notified"

    async def _notification(self, tools: OnboardingTools, result: dict[str, Any], current: dict[str, Any],
                            previous: dict[str, Any] | None) -> Reply | None:
        """Message proactif ; avant la remise (pilote), seulement l'accueil et le créneau, en format court."""
        if previous is not None and previous.get("reference") != current["reference"]:
            previous = None
        progress = result["progress"]
        if not self.workstation_gate or progress.get("handedOver"):
            return Reply(notification_text(current, previous), await self._cards_from(tools, action="show_progress"))
        slot = result.get("handoverSlot")
        if previous is None:
            text = (f"Bienvenue ! Votre compte est créé et votre arrivée se prépare (dossier {current['reference']}, "
                    f"{current['done']}/{current['total']} étapes). Votre poste vous sera remis le jour de votre "
                    f"arrivée, le {progress['arrivalDateLabel']} : les RH vous proposeront ici un créneau de remise, à "
                    "accepter depuis Teams mobile ou web. Aucune autre action n’est attendue de votre part d’ici là.")
            if slot:
                text += " " + slot_sentence(slot)
            return Reply(text, await self._cards_from(tools, action="show_progress" if slot else "progress_only"))
        if current.get("slot") == previous.get("slot"):
            return None
        if not slot:
            return Reply("Les RH vont vous proposer un nouveau créneau de remise de votre PC : je vous préviens ici.")
        if slot.get("slotState") == "accepted":
            lead = "Votre rendez-vous de remise du PC est confirmé"
            lead += " (les RH ont transmis votre accord)." if "RH" in slot.get("slotStatusLabel", "") else "."
        else:
            lead = "Les RH vous proposent un créneau pour la remise de votre PC, avec le technicien."
        return Reply(f"{lead} {slot_sentence(slot)}", await self._cards_from(tools, action="show_handover"))
