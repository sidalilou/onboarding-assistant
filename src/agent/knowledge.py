"""Connaissance validée : interface remplaçable + implémentation locale Markdown.

`MarkdownKnowledgeBase` simule une base documentaire validée (dossier `knowledge/`)
avec une recherche lexicale simple. `AzureSearchKnowledge` interroge l'index
Azure AI Search (Foundry IQ) alimenté par `tools/index_knowledge.py` ou par un
indexeur SharePoint, avec repli sur la base locale.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

_STOPWORDS = frozenset(
    "les des une un le la de du et en est que qui pour par sur dans avec mon ma mes vos votre quel quelle "
    "quels quelles comment quand faire fait doit dois peut puis pas plus aux ces ses son sont etre avoir "
    "elle ils nous vous je tu il on ou ce cette".split()
)


def _normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", _normalize(text))
    return {w for w in words if len(w) >= 3 and w not in _STOPWORDS}


def _stems(text: str) -> set[str]:
    return {w[:5] for w in tokens(text)}


@dataclass(frozen=True)
class Passage:
    source: str
    title: str
    section: str
    text: str
    score: float = 0.0
    url: str = ""

    @property
    def label(self) -> str:
        return f"{self.title} — {self.section}" if self.section else self.title

    @property
    def citation(self) -> str:
        return f"{self.label} ({self.source})"


LINKS_FILE = "sharepoint-links.json"
LINKS_ENV = "KNOWLEDGE_SHAREPOINT_URLS"


def load_links(directory: Path) -> dict[str, str]:
    """Lien SharePoint de la procédure complète, par fichier source.

    Lu dans `knowledge/sharepoint-links.json` (propre au tenant, non versionné ; modèle :
    `sharepoint-links.example.json`), puis complété ou remplacé par `KNOWLEDGE_SHAREPOINT_URLS` (JSON).
    Sans l'un ni l'autre, les citations restent en texte simple.
    """
    links: dict[str, str] = {}
    path = Path(directory) / LINKS_FILE
    if path.is_file():
        links.update(json.loads(path.read_text(encoding="utf-8-sig")))
    if os.environ.get(LINKS_ENV):
        links.update(json.loads(os.environ[LINKS_ENV]))
    return {k: v for k, v in links.items() if isinstance(v, str) and v.startswith("https://")}


_CITATION_SOURCE = re.compile(r"\s*\([^()]*\.md\)$")


def source_markdown(citation: str, url: str = "") -> str:
    """Citation affichable : lien Markdown vers la procédure complète quand il est connu."""
    if not url:
        return citation
    label = _CITATION_SOURCE.sub("", citation).replace("[", "(").replace("]", ")")
    return f"[{label}]({url})"


class KnowledgeSource(Protocol):
    def search(self, query: str, top: int = 3) -> list[Passage]: ...


class MarkdownKnowledgeBase:
    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)
        self.passages: list[Passage] = []
        self.links: dict[str, str] = load_links(self.directory)
        if self.directory.is_dir():
            for path in sorted(self.directory.glob("*.md")):
                self.passages.extend(self._split(path, self.links.get(path.name, "")))

    @staticmethod
    def _split(path: Path, url: str = "") -> list[Passage]:
        title, section, buffer, result = path.stem, "", [], []

        def flush() -> None:
            body = "\n".join(buffer).strip()
            if body:
                result.append(Passage(path.name, title, section, body, url=url))

        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("# "):
                title = line[2:].strip()
            elif line.startswith("## "):
                flush()
                buffer.clear()
                section = line[3:].strip()
            else:
                buffer.append(line)
        flush()
        return result

    def search(self, query: str, top: int = 3) -> list[Passage]:
        wanted = tokens(query)
        if not wanted:
            return []
        scored = []
        for passage in self.passages:
            haystack = tokens(f"{passage.title} {passage.section} {passage.text}")
            overlap = len(wanted & haystack)
            if overlap:
                heading = len(wanted & tokens(f"{passage.title} {passage.section}"))
                scored.append((overlap + heading, passage))
        scored.sort(key=lambda item: item[0], reverse=True)
        return [
            replace(p, score=float(score)) for score, p in scored[:top]
        ]


SEARCH_API_VERSION = "2024-07-01"
SEARCH_SCOPE = "https://search.azure.com/.default"


def passage_id(passage: Passage) -> str:
    """Clé stable d'un passage dans l'index (caractères autorisés par AI Search)."""
    raw = f"{passage.source}--{passage.section or 'intro'}"
    return re.sub(r"[^A-Za-z0-9_\-=]", "_", _normalize(raw))[:1000]


class AzureSearchKnowledge:
    """Connaissance validée servie par un index Azure AI Search (Foundry IQ).

    Authentification par identité managée (rôle « Search Index Data Reader »), sans clé.
    En cas d'indisponibilité ou de résultat vide, la base locale validée sert de repli :
    l'agent ne se retrouve jamais à inventer une procédure faute d'index.
    """

    def __init__(
        self,
        endpoint: str,
        index: str,
        fallback: MarkdownKnowledgeBase,
        *,
        credential: object | None = None,
        transport: object | None = None,
        timeout: float = 4.0,
    ) -> None:
        import httpx

        self.endpoint = endpoint.rstrip("/")
        self.index = index
        self.fallback = fallback
        self._credential = credential
        self._client = httpx.Client(timeout=timeout, transport=transport)  # type: ignore[arg-type]
        self.last_backend = "local"
        self.last_error: str | None = None

    @property
    def passages(self) -> list[Passage]:
        return self.fallback.passages

    def _token(self) -> str:
        if self._credential is None:
            from azure.identity import DefaultAzureCredential

            self._credential = DefaultAzureCredential()
        return self._credential.get_token(SEARCH_SCOPE).token  # type: ignore[attr-defined]

    def _remote(self, query: str, top: int) -> list[Passage]:
        url = f"{self.endpoint}/indexes/{self.index}/docs/search?api-version={SEARCH_API_VERSION}"
        body = {
            "search": query,
            "top": top,
            "searchMode": "any",
            "queryType": "simple",
            "select": "source,title,section,text,url",
        }
        response = self._client.post(url, json=body, headers={"Authorization": f"Bearer {self._token()}"})
        response.raise_for_status()
        wanted = _stems(query)
        return [
            Passage(
                str(doc.get("source") or ""),
                str(doc.get("title") or ""),
                str(doc.get("section") or ""),
                str(doc.get("text") or ""),
                float(doc.get("@search.score") or 0.0),
                url=str(doc.get("url") or "") or self.fallback.links.get(str(doc.get("source") or ""), ""),
            )
            for doc in response.json().get("value", [])
            # L'analyseur linguistique peut rapprocher des termes sans lien : sans radical
            # commun avec la question, le passage n'est pas une source et n'est pas cité.
            if doc.get("text")
            and wanted & _stems(f"{doc.get('title')} {doc.get('section')} {doc.get('text')}")
        ]

    def search(self, query: str, top: int = 3) -> list[Passage]:
        if not tokens(query):
            return []
        try:
            found = self._remote(query, top)
            self.last_error = None
        except Exception as exc:  # noqa: BLE001 - repli documenté, l'erreur ne doit pas casser le tour
            self.last_error = type(exc).__name__
            found = []
        if found:
            self.last_backend = "azure-search"
            return found
        self.last_backend = "local"
        return self.fallback.search(query, top)


def build_knowledge(
    directory: Path,
    search_endpoint: str | None = None,
    search_index: str | None = None,
    *,
    credential: object | None = None,
) -> KnowledgeSource:
    local = MarkdownKnowledgeBase(directory)
    if search_endpoint and search_index:
        return AzureSearchKnowledge(search_endpoint, search_index, local, credential=credential)
    return local
