"""Outils exposés au modèle (Microsoft Agent Framework) et à l'orchestrateur scripté.

Les outils sont construits **par tour** avec l'identité issue de l'activité :
le modèle ne peut jamais choisir l'utilisateur. Aucun outil n'écrit dans l'API :
`draft_ticket` et `draft_comment` préparent un brouillon ; l'écriture n'a lieu
que dans `OnboardingAssistant.on_card_action` après confirmation explicite.

Chaque appel enregistre des « artefacts » du tour (progression, créneau,
brouillons, citations) que l'assistant transforme en Adaptive Cards.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from .drafts import DraftStore
from .identity import UserIdentity
from .knowledge import KnowledgeSource
from .support_gate import REFUSAL
from .labels import (
    TASK_STATE_LABELS,
    arrival_date_label,
    datetime_label,
    slot_labels,
    task_state,
    ticket_status_label,
)
from .ticketing_client import TicketingClient, TicketingError

REFERENCE_PATTERN = re.compile(r"\b([A-Za-z]{2,10}-\d{1,9})\b")
TITLE_MIN, TITLE_MAX, DESCRIPTION_MAX, COMMENT_MAX = 3, 200, 8000, 8000


class ToolInputError(ValueError):
    """Entrée invalide fournie par le modèle ou l'utilisateur (message affichable)."""


@dataclass
class TurnArtifacts:
    progress: dict[str, Any] | None = None
    slot: dict[str, Any] | None = None
    ticket_drafts: list[dict[str, Any]] = field(default_factory=list)
    comment_drafts: list[dict[str, Any]] = field(default_factory=list)
    citations: list[str] = field(default_factory=list)
    citation_links: dict[str, str] = field(default_factory=dict)
    tickets: list[dict[str, Any]] = field(default_factory=list)
    ticket: dict[str, Any] | None = None
    searched: bool = False
    found_docs: bool = False
    draft_refused: bool = False


CATEGORY_SYNONYMS: dict[str, tuple[str, ...]] = {
    "WORKSTATION": ("poste", "poste de travail", "workstation", "support", "logiciel", "application", "vpn",
                    "acces", "messagerie", "outlook", "teams", "session", "imprim", "incident", "bug", "panne"),
    "HARDWARE": ("materiel", "hardware", "pc", "ordinateur", "ecran", "clavier", "souris", "casque",
                 "station", "chargeur", "telephone", "badge"),
    "QUESTION": ("question", "information", "info", "autre", "demande", "general", "renseignement"),
}


def _fold(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def resolve_category(category: str, categories: list[dict[str, Any]], context: str = "") -> dict[str, Any]:
    """Catégorie de demande à partir d'un code, d'un libellé ou d'un synonyme ; repli sur QUESTION.

    Le modèle propose souvent « support » ou « poste » : on ne bloque pas la demande pour autant,
    l'utilisateur peut toujours corriger la catégorie sur la carte avant de confirmer.
    """
    by_code = {str(c.get("code")).upper(): c for c in categories}
    wanted = _fold(category)
    if wanted:
        for c in categories:
            if wanted in {_fold(c.get("id")), _fold(c.get("code")), _fold(c.get("label"))}:
                return c
    for source in (wanted, _fold(context)):
        if not source:
            continue
        for code in ("HARDWARE", "WORKSTATION", "QUESTION"):
            if code in by_code and any(re.search(rf"\b{re.escape(s)}", source) for s in CATEGORY_SYNONYMS[code]):
                return by_code[code]
    if "QUESTION" in by_code:
        return by_code["QUESTION"]
    codes = ", ".join(sorted(by_code))
    raise ToolInputError(f"Catégorie inconnue. Codes valides : {codes}.")


def ticket_row_summary(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "reference": row.get("reference"),
        "title": row.get("title"),
        "statusLabel": ticket_status_label(row.get("status")),
        "category": row.get("category"),
        "updatedAt": row.get("updatedAt"),
    }



QUALIFICATION_LABELS = (("Symptôme", "symptom"), ("Impact", "impact"), ("Déjà essayé", "tried"))


def qualified_description(need: str, symptom: str = "", impact: str = "", tried: str = "") -> str:
    """Description structurée : besoin puis sections de qualification renseignées (aucune n'est inventée)."""
    values = {"symptom": symptom, "impact": impact, "tried": tried}
    lines = [(need or "").strip()]
    for label, key in QUALIFICATION_LABELS:
        value = (values[key] or "").strip()
        if value and f"{label} :" not in lines[0]:
            lines.append(f"{label} : {value}")
    return "\n".join(line for line in lines if line)

class OnboardingTools:
    def __init__(
        self,
        identity: UserIdentity,
        client: TicketingClient,
        drafts: DraftStore,
        knowledge: KnowledgeSource,
        timezone_name: str = "Europe/Paris",
    ) -> None:
        self.identity = identity
        self.client = client
        self.drafts = drafts
        self.knowledge = knowledge
        self.tz = timezone_name
        self.artifacts = TurnArtifacts()
        # Garde « documentation d'abord » : l'assistant la positionne pour chaque message libre.
        self.draft_allowed = True
        # Dernier sujet documenté ({"text", "citation"}) pour préremplir « je veux créer un ticket ».
        self.context_topic: dict[str, str] | None = None
        self._categories: list[dict[str, Any]] | None = None

    # ------------------------------------------------------------ helpers
    async def _request_categories(self) -> list[dict[str, Any]]:
        if self._categories is None:
            all_categories = await self.client.categories(self.identity)
            # L'agent ne crée jamais de dossier d'arrivée : catégories « onboarding » exclues.
            self._categories = [c for c in all_categories if c.get("kind") == "request"]
        return self._categories

    async def _resolve_reference(self, reference: str) -> dict[str, Any]:
        reference = (reference or "").strip()
        match = REFERENCE_PATTERN.search(reference)
        if not match:
            raise ToolInputError("Référence de demande invalide (format attendu : POC-12).")
        wanted = match.group(1).upper()
        rows = await self.client.tickets(self.identity, search=wanted)
        row = next((r for r in rows if str(r.get("reference", "")).upper() == wanted), None)
        if row is None:
            raise ToolInputError(f"Je ne trouve pas la demande {wanted} dans vos demandes.")
        return row

    def _cite(self, citation: str) -> None:
        if citation not in self.artifacts.citations:
            self.artifacts.citations.append(citation)

    # -------------------------------------------------------------- tools
    async def get_my_onboarding_progress(self) -> dict[str, Any]:
        """Avancement réel du dossier d'arrivée de l'utilisateur (étapes, prochaine étape, créneau proposé)."""
        # Le compte ticketing est résolu côté API depuis l'identité Entra : son id peut différer de l'objectId.
        account_id = (await self.client.session(self.identity)).get("id") or self.identity.object_id
        rows = await self.client.tickets(self.identity)
        mine = [r for r in rows if r.get("kind") == "onboarding" and r.get("beneficiaryId") == account_id]
        if not mine:
            return {"found": False, "message": "Aucun dossier d'arrivée à votre nom pour le moment."}
        mine.sort(key=lambda r: str(r.get("updatedAt") or ""), reverse=True)
        detail = await self.client.ticket(self.identity, mine[0]["id"])
        ticket = detail.get("ticket") or {}
        onboarding = detail.get("onboarding") or {}
        tasks = sorted(detail.get("tasks") or [], key=lambda t: t.get("position") or 0)
        task_items = []
        for task in tasks:
            state = task_state(task.get("status"))
            task_items.append({"key": task.get("key"), "label": task.get("label"), "state": state,
                               "stateLabel": TASK_STATE_LABELS[state]})
        done = sum(1 for t in task_items if t["state"] == "done")
        total = len(task_items)
        next_step = next((t["label"] for t in task_items if t["state"] != "done"), None)
        progress = {
            "reference": ticket.get("reference"),
            "ticketReference": ticket.get("reference"),
            "ticketId": ticket.get("id"),
            "title": ticket.get("title"),
            "done": done,
            "total": total,
            "progressLabel": f"{done}/{total} étapes terminées",
            "progressBar": "🟩" * done + "⬜" * (total - done),
            "arrivalDateLabel": arrival_date_label(onboarding.get("arrivalDate") or ticket.get("arrivalDate")),
            "updatedAtLabel": datetime_label(ticket.get("updatedAt"), self.tz),
            "statusLabel": ticket_status_label(ticket.get("status")),
            "locationLabel": onboarding.get("location") or "Lieu à préciser par le support",
            "nextStepLabel": next_step or "Toutes les étapes sont terminées",
            "tasks": task_items,
            # Avant la remise, le nouvel arrivant n'a pas encore de poste (lecture sur Teams mobile ou web).
            "handedOver": any(t["key"] == "pc_handover" and t["state"] == "done" for t in task_items),
            "onboardingVersion": onboarding.get("version"),
        }
        slot = slot_labels(onboarding, self.tz)
        if slot:
            slot = {"ticketReference": ticket.get("reference"), **slot}
        self.artifacts.progress = progress
        self.artifacts.slot = slot
        self._cite(f"Dossier {ticket.get('reference')} (API de ticketing, lu à l'instant)")
        return {"found": True, "progress": progress, "handoverSlot": slot}

    async def list_categories(self) -> list[dict[str, Any]]:
        """Catégories de demande ouvertes au collaborateur (code, libellé)."""
        return [{"code": c.get("code"), "label": c.get("label")} for c in await self._request_categories()]

    async def list_my_tickets(self, search: str | None = None) -> list[dict[str, Any]]:
        """Demandes visibles par l'utilisateur, avec filtre texte optionnel (100 caractères max)."""
        rows = await self.client.tickets(self.identity, search=(search or None))
        summaries = [ticket_row_summary(r) for r in rows if r.get("kind") != "onboarding"]
        self.artifacts.tickets = summaries
        return summaries

    async def get_ticket(self, reference: str) -> dict[str, Any]:
        """Détail public d'une demande de l'utilisateur à partir de sa référence (ex. POC-9)."""
        row = await self._resolve_reference(reference)
        detail = await self.client.ticket(self.identity, row["id"])
        ticket = detail.get("ticket") or {}
        summary = {
            "reference": ticket.get("reference"),
            "title": ticket.get("title"),
            "statusLabel": ticket_status_label(ticket.get("status")),
            "category": ticket.get("category"),
            "updatedAtLabel": datetime_label(ticket.get("updatedAt"), self.tz),
            "publicComments": [
                {"author": c.get("author"), "body": c.get("body"), "createdAtLabel": datetime_label(c.get("createdAt"), self.tz)}
                for c in detail.get("comments") or []
            ],
        }
        self.artifacts.ticket = summary
        self._cite(f"Demande {ticket.get('reference')} (API de ticketing, lu à l'instant)")
        return summary

    async def draft_ticket(
        self,
        category: str,
        title: str,
        description: str,
        symptom: str = "",
        impact: str = "",
        tried: str = "",
    ) -> dict[str, Any]:
        """Prépare un BROUILLON de demande (rien n'est créé). category : WORKSTATION (poste, logiciel, VPN, accès),
        HARDWARE (matériel, PC, écran, casque) ou QUESTION (information, autre).
        Qualification : description = besoin ; symptom = ce qui se passe (message d'erreur…) ; impact = ce qui est
        bloqué ; tried = ce qui a déjà été essayé. L'utilisateur confirme sur la carte.
        Refusé tant qu'une solution documentée n'a pas été proposée, sauf demande explicite de l'utilisateur."""
        if not self.draft_allowed:
            self.artifacts.draft_refused = True
            return dict(REFUSAL)
        categories = await self._request_categories()
        if not categories:
            raise ToolInputError("Aucune catégorie de demande n'est disponible pour le moment.")
        chosen = resolve_category(category, categories, f"{title} {description}")
        title = (title or "").strip()[:TITLE_MAX]
        description = qualified_description(description, symptom, impact, tried)[:DESCRIPTION_MAX]
        if len(title) < TITLE_MIN:
            raise ToolInputError("Le titre doit comporter au moins 3 caractères.")
        if not description:
            raise ToolInputError("La description est obligatoire.")
        draft = self.drafts.create(
            "ticket",
            self.identity.object_id,
            {"categoryId": chosen["id"], "title": title, "description": description},
        )
        card = {
            "draftId": draft.id,
            "categoryId": chosen["id"],
            "categoryName": chosen.get("label"),
            "title": title,
            "description": description,
            "categories": [{"title": c.get("label"), "value": c.get("id")} for c in categories],
        }
        self.artifacts.ticket_drafts.append(card)
        return {"draftId": draft.id, "status": "brouillon_non_cree", "categoryName": chosen.get("label"), "title": title}

    async def draft_comment(self, reference: str, body: str) -> dict[str, Any]:
        """Prépare un BROUILLON de commentaire public (rien n'est envoyé sans confirmation sur la carte)."""
        body = (body or "").strip()
        if not body or len(body) > COMMENT_MAX:
            raise ToolInputError("Le commentaire doit comporter entre 1 et 8000 caractères.")
        row = await self._resolve_reference(reference)
        draft = self.drafts.create(
            "comment",
            self.identity.object_id,
            {"ticketId": row["id"], "ticketReference": row.get("reference"), "ticketTitle": row.get("title"), "body": body},
        )
        card = {
            "draftId": draft.id,
            "ticketReference": row.get("reference"),
            "ticketTitle": row.get("title"),
            "body": body,
        }
        self.artifacts.comment_drafts.append(card)
        return {"draftId": draft.id, "status": "brouillon_non_envoye", "ticketReference": row.get("reference")}

    def search_validated_docs(self, query: str) -> list[dict[str, Any]]:
        """Recherche dans la connaissance validée ; chaque passage doit être cité dans la réponse."""
        passages = self.knowledge.search(query, top=3)
        self.artifacts.searched = True
        self.artifacts.found_docs = self.artifacts.found_docs or bool(passages)
        for passage in passages:
            self._cite(passage.citation)
            if passage.url:
                self.artifacts.citation_links[passage.citation] = passage.url
        return [{"citation": p.citation, "text": p.text} for p in passages]

    def as_functions(self) -> list[Any]:
        """Fonctions simples (docstring + annotations) à donner à Agent Framework."""
        return [
            self.get_my_onboarding_progress,
            self.list_categories,
            self.list_my_tickets,
            self.get_ticket,
            self.draft_ticket,
            self.draft_comment,
            self.search_validated_docs,
        ]


__all__ = ["OnboardingTools", "ToolInputError", "TurnArtifacts", "TicketingError", "REFERENCE_PATTERN"]
