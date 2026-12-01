"""Garde « documentation d'abord » avant tout brouillon de demande au support.

L'assistant propose d'abord une solution issue de la connaissance validée. Un brouillon
n'est préparé que si l'utilisateur le demande explicitement, indique que la solution
proposée ne répond pas à son besoin, ou accepte l'escalade quand aucun document ne couvre
le sujet. La décision est déterministe : elle ne dépend pas du bon vouloir du modèle.
"""

from __future__ import annotations

import re
import time
import unicodedata

EXPLICIT_REQUEST = re.compile(
    r"\b(cree|creer|ouvre|ouvrir|ouvrez|fais|faire|faites|prepare|preparer|preparez|lance|lancer|envoie|envoyer|declare|declarer)\b"
    r".{0,40}\b(ticket|demande|incident|requete)\b"
    r"|\b(ticket|demande)\b.{0,20}\b(au|pour le|aupres du) support\b"
    r"|\b(contacter|joindre|parler (a|au)|passer par)\b.{0,20}\b(support|technicien|help ?desk)\b"
    r"|\bje (veux|voudrais|souhaite|prefere)\b.{0,30}\b(ticket|demande au support|technicien)\b"
    r"|\bje (veux|voudrais|souhaite|dois) (signaler|declarer|remonter)\b"
    # Demande de service (équipement) : rien à dépanner, la documentation ne remplace pas la demande.
    r"|\b(j ai besoin d|il me faut|je voudrais|je souhaite|je demande)\b.{0,12}\b(un|une|des|nouvel|nouvelle)\b.{0,20}"
    r"\b(ecran|souris|clavier|casque|badge|telephone|adaptateur|dock|station d accueil|chargeur|webcam|ordinateur|portable|sacoche)\b",
    re.I,
)
NOT_RESOLVED = re.compile(
    r"\b(ne|n)\b.{0,25}\b(marche|fonctionne|resout|resolu|regle|repond|aide|suffit|convient)\b.{0,10}\bpas\b"
    r"|\b(toujours|encore) (pas|le meme|bloque|en panne|impossible)\b"
    r"|\bpas (resolu|regle|mieux|ca|suffisant)\b"
    r"|\b(deja|j ai) (essaye|teste|fait)\b"
    r"|\bca (ne )?(marche|fonctionne) toujours pas\b"
    r"|\bsans (succes|resultat)\b",
    re.I,
)
# Réponse « non » à « Est-ce que cela résout votre problème ? » (hors « non merci, c'est bon »).
NEGATIVE = re.compile(r"^\s*(non|nan|pas vraiment|bof)\b(?!.{0,20}\b(merci|c est bon|ca va|resolu|regle)\b)", re.I)
AFFIRMATIVE = re.compile(r"^\s*(oui|ok|d accord|daccord|vas ?y|allez ?y|go|volontiers|je veux bien|s il te plait|svp)\b", re.I)

KB_ANSWERED = "kb_answered"  # une solution documentée a été proposée
KB_EMPTY = "kb_empty"  # aucun document validé ne couvre le sujet
ESCALATE = "escalate"  # l'utilisateur a demandé le support : la qualification peut continuer
# Une journée de travail : « je veux créer un ticket » une heure après la réponse VPN reste rattaché au VPN.
TTL_SECONDS = 12 * 3600
TOPIC_MAX = 500

REFUSAL = {
    "status": "brouillon_non_prepare",
    "reason": "documentation_d_abord",
    "instruction": (
        "Ne prépare pas encore de demande et ne la propose pas. Appelle search_validated_docs, propose la "
        "solution documentée avec sa source, puis demande si elle résout le problème. Le brouillon ne sera "
        "possible que si l'utilisateur le demande explicitement ou répond que la solution ne suffit pas."
    ),
}


def fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().casefold()
    return re.sub(r"[’'`]", " ", text)


class SupportGate:
    """État par utilisateur : dernière étape (documentation / escalade) et sujet de support en cours.

    Gardé en mémoire et, si un stockage est fourni, persisté sous `support:{oid}` pour survivre
    à un redémarrage ou à une mise en veille du conteneur.
    """

    def __init__(self, ttl_seconds: int = TTL_SECONDS, clock=time.time, store=None) -> None:
        self._state: dict[str, dict] = {}
        self._ttl = ttl_seconds
        self._clock = clock
        self._store = store

    @staticmethod
    def key(oid: str) -> str:
        return f"support:{oid}"

    def _entry(self, oid: str) -> dict | None:
        entry = self._state.get(oid)
        if entry and self._clock() - float(entry.get("at", 0)) <= self._ttl:
            return entry
        self._state.pop(oid, None)
        return None

    def state(self, oid: str) -> str | None:
        entry = self._entry(oid)
        return entry.get("state") if entry else None

    def topic(self, oid: str) -> dict | None:
        """Dernier sujet documenté : {"text": question de l'utilisateur, "citation": source proposée}."""
        entry = self._entry(oid)
        return entry.get("topic") if entry else None

    def set(self, oid: str, state: str) -> None:
        entry = self._entry(oid) or {}
        self._state[oid] = {**entry, "state": state, "at": self._clock()}

    def clear(self, oid: str) -> None:
        self._state.pop(oid, None)

    async def load(self, oid: str) -> None:
        if self._store is None or oid in self._state:
            return
        try:
            record = await self._store.get(self.key(oid))
        except Exception:  # noqa: BLE001 - la garde reste fonctionnelle sans stockage
            return
        if record and record.get("state"):
            self._state[oid] = record

    async def save(self, oid: str) -> None:
        if self._store is None:
            return
        try:
            entry = self._entry(oid)
            if entry is None:
                await self._store.delete(self.key(oid))
            else:
                await self._store.set(self.key(oid), entry)
        except Exception:  # noqa: BLE001
            pass

    async def forget(self, oid: str) -> None:
        self.clear(oid)
        await self.save(oid)

    def allows_draft(self, oid: str, user_text: str) -> bool:
        """Vrai si un brouillon de demande peut être préparé pour ce message."""
        text = fold(user_text)
        previous = self.state(oid)
        allowed = (
            previous == ESCALATE
            or bool(EXPLICIT_REQUEST.search(text))
            or (previous in (KB_ANSWERED, KB_EMPTY) and bool(NOT_RESOLVED.search(text)))
            or (previous == KB_EMPTY and bool(AFFIRMATIVE.search(text)))
            or (previous == KB_ANSWERED and bool(NEGATIVE.search(text)))
        )
        if allowed:
            self.set(oid, ESCALATE)
        return allowed

    def after_turn(
        self, oid: str, *, searched: bool, found: bool, drafted: bool, text: str = "", citation: str = ""
    ) -> None:
        if drafted or self.state(oid) == ESCALATE:
            return
        if searched:
            self.set(oid, KB_ANSWERED if found else KB_EMPTY)
            if text.strip():
                self._state[oid]["topic"] = {"text": text.strip()[:TOPIC_MAX], "citation": citation}


__all__ = ["SupportGate", "REFUSAL", "ESCALATE", "KB_ANSWERED", "KB_EMPTY", "fold"]
