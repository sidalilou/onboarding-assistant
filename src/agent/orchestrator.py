"""Orchestration d'un tour de conversation.

`Orchestrator` est l'interface : à partir du message et des outils du tour, il
produit le texte de réponse en flux (chunks). Deux implémentations :

- `ScriptedOrchestrator` : « modèle factice » déterministe (règles), utilisé en
  local et dans les tests. Il passe par les mêmes outils que le vrai modèle.
- `AgentFrameworkOrchestrator` (`af_orchestrator.py`) : Microsoft Agent
  Framework + modèle Foundry (Responses API).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import AsyncIterator
from typing import Protocol

from .knowledge import source_markdown
from .labels import slot_sentence
from .tools import REFERENCE_PATTERN, OnboardingTools


class Orchestrator(Protocol):
    def stream(self, text: str, tools: OnboardingTools) -> AsyncIterator[str]: ...


def normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower()


OUT_OF_SCOPE = re.compile(r"mot de passe|password|\bmfa\b|authenticator|droits? d'acces|habilitation|salaire|conge")
PROGRESS = re.compile(r"avancement|mon dossier|ou en est|etape|remise|\bpc\b|creneau|ordinateur portable|arrivee")
LIST = re.compile(r"mes demandes|mes tickets|liste.*demandes|demandes en cours")
CREATE = re.compile(r"\b(cree|creer|ouvre|ouvrir|signaler|declarer|nouvelle demande|faire une demande|j'ai besoin)\b")
COMMENT = re.compile(r"\b(commente|commenter|ajoute un commentaire|repond|repondre|precise|preciser)\b")
FOLLOW = re.compile(r"\b(suivi|suivre|ou en est|statut|etat)\b")

CATEGORY_HINTS = [
    ("HARDWARE", re.compile(r"ecran|clavier|souris|materiel|casque|cable|station d'accueil|imprimante")),
    ("WORKSTATION", re.compile(r"logiciel|poste|application|installation|licence|vpn")),
]


def guess_category(text: str) -> str:
    normalized = normalize(text)
    for code, pattern in CATEGORY_HINTS:
        if pattern.search(normalized):
            return code
    return "QUESTION"


def draft_title(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", text).strip().rstrip(".?!")
    cleaned = re.sub(
        r"^(peux-tu|pouvez-vous|merci de|je voudrais|je souhaite|je veux|j'aimerais)?\s*(cree[rz]?|créer|ouvre|ouvrir|signaler|déclarer)?\s*(une|un)?\s*(nouvelle)?\s*(demande|ticket)?\s*(pour|:)?\s*",
        "",
        cleaned,
        flags=re.IGNORECASE,
    )
    cleaned = cleaned[:1].upper() + cleaned[1:] if cleaned else "Nouvelle demande"
    if len(cleaned) < 3:
        cleaned = "Nouvelle demande"
    return cleaned[:80]


def citations_block(tools: OnboardingTools) -> str:
    if not tools.artifacts.citations:
        return ""
    links = tools.artifacts.citation_links
    return "\n\nSources : " + " ; ".join(source_markdown(c, links.get(c, "")) for c in tools.artifacts.citations)


class ScriptedOrchestrator:
    """Modèle factice déterministe : mêmes outils, aucune dépendance au cloud."""

    async def stream(self, text: str, tools: OnboardingTools) -> AsyncIterator[str]:
        for part in await self._answer(text, tools):
            yield part

    async def _answer(self, text: str, tools: OnboardingTools) -> list[str]:
        normalized = normalize(text)
        reference = REFERENCE_PATTERN.search(text or "")

        if reference and COMMENT.search(normalized) and ":" in text:
            body = text.split(":", 1)[1].strip()
            result = await tools.draft_comment(reference.group(1), body)
            return [
                f"J'ai préparé un commentaire pour la demande {result['ticketReference']}. ",
                "Rien n'est envoyé tant que vous ne confirmez pas sur la carte.",
            ]

        if reference and (FOLLOW.search(normalized) or not CREATE.search(normalized)):
            summary = await tools.get_ticket(reference.group(1))
            parts = [f"Demande {summary['reference']} — {summary['title']} : {summary['statusLabel']}."]
            if summary["publicComments"]:
                last = summary["publicComments"][-1]
                parts.append(f" Dernier message du support : « {last['body']} ».")
            parts.append(citations_block(tools))
            return parts

        if OUT_OF_SCOPE.search(normalized):
            return [
                "Ce sujet n'est pas traité par l'assistant d'accueil (sécurité ou habilitations). ",
                "Merci de contacter directement le support ; je ne demande ni ne conserve aucun secret.",
            ]

        if PROGRESS.search(normalized) and not CREATE.search(normalized):
            result = await tools.get_my_onboarding_progress()
            if not result["found"]:
                return [result["message"]]
            progress = result["progress"]
            parts = [
                f"Votre dossier d'arrivée {progress['reference']} : {progress['progressLabel']}. ",
                f"Prochaine étape : {progress['nextStepLabel']}.",
            ]
            if result["handoverSlot"]:
                parts.append(" " + slot_sentence(result["handoverSlot"]))
            parts.append(citations_block(tools))
            return parts

        if LIST.search(normalized):
            rows = await tools.list_my_tickets()
            if not rows:
                return ["Vous n'avez aucune demande en cours."]
            lines = [f"- {r['reference']} — {r['title']} ({r['statusLabel']})" for r in rows]
            return ["Vos demandes :\n", "\n".join(lines)]

        if CREATE.search(normalized) or tools.draft_allowed and not tools.artifacts.searched and _wants_support(normalized):
            code, title, description, tried = guess_category(text), draft_title(text), text.strip(), ""
            topic = getattr(tools, "context_topic", None)
            if title == "Nouvelle demande" and topic and topic.get("text"):
                # « Je veux créer un ticket » juste après une réponse documentée : on reprend ce sujet.
                code, title, description = guess_category(topic["text"]), draft_title(topic["text"]), topic["text"]
                if topic.get("citation"):
                    tried = f"Procédure documentée consultée : {topic['citation']}"
            result = await tools.draft_ticket(code, title, description, tried=tried)
            if result.get("status") != "brouillon_non_prepare":
                return [
                    f"J'ai préparé un brouillon de demande (catégorie « {result['categoryName']} »). ",
                    "Vérifiez-le : rien n'est créé tant que vous ne confirmez pas sur la carte.",
                ]

        passages = tools.search_validated_docs(text)
        if not passages:
            return [
                "Je n'ai pas trouvé de réponse validée à cette question. ",
                "Souhaitez-vous que je prépare une demande au support ?",
            ]
        best = passages[0]
        return [
            best["text"],
            citations_block(tools),
            "\n\nEst-ce que cela résout votre problème ? Sinon, dites-le-moi et je préparerai une demande au support.",
        ]


def _wants_support(normalized: str) -> bool:
    from .support_gate import AFFIRMATIVE, NOT_RESOLVED, fold

    folded = fold(normalized)
    return bool(NOT_RESOLVED.search(folded) or AFFIRMATIVE.search(folded))
