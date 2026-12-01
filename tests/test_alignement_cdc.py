"""Critères de recette du cahier des charges : qualification, reprise sans doublon, absence de source."""

from __future__ import annotations

import pytest

import httpx

from agent.config import REPO_ROOT
from agent.drafts import DraftStore
from agent.knowledge import AzureSearchKnowledge, MarkdownKnowledgeBase, build_knowledge
from agent.tools import ToolInputError, qualified_description, resolve_category
from testkit import COLLABORATOR, action_data, make_harness, run

CATEGORIES = [
    {"id": "c1", "code": "WORKSTATION", "label": "Poste de travail"},
    {"id": "c2", "code": "HARDWARE", "label": "Matériel"},
    {"id": "c3", "code": "QUESTION", "label": "Question"},
]


@pytest.mark.parametrize(
    ("given", "context", "expected"),
    [
        ("WORKSTATION", "", "WORKSTATION"),
        ("Matériel", "", "HARDWARE"),
        ("support", "", "WORKSTATION"),
        ("", "Mon écran clignote", "HARDWARE"),
        ("xyz", "rien de reconnaissable", "QUESTION"),
    ],
)
def test_category_is_resolved_tolerantly(given, context, expected):
    assert resolve_category(given, CATEGORIES, context)["code"] == expected


def test_unknown_category_without_question_fallback_is_refused():
    with pytest.raises(ToolInputError):
        resolve_category("xyz", CATEGORIES[:2], "rien")


def test_qualified_description_keeps_only_provided_sections():
    text = qualified_description("VPN impossible", symptom="Erreur 809", tried="Redémarrage")
    assert text.splitlines() == ["VPN impossible", "Symptôme : Erreur 809", "Déjà essayé : Redémarrage"]
    assert "Impact" not in text


def test_draft_with_free_category_and_qualification_is_created_after_confirmation():
    h = make_harness()
    tools = h.assistant.tools_for(COLLABORATOR)
    result = run(tools.draft_ticket("support", "VPN impossible", "Je n'arrive pas à me connecter au VPN",
                                    symptom="Erreur 809", impact="Télétravail bloqué", tried="Redémarrage du PC"))
    assert result["status"] == "brouillon_non_cree"
    card = tools.artifacts.ticket_drafts[0]
    assert "Impact : Télétravail bloqué" in card["description"]
    assert h.store.ticket_by_reference("POC-11") is None
    created, _ = run(h.click({"action": "confirm_ticket", "draftId": result["draftId"]}))
    assert "POC-11" in created.text


def test_modified_draft_changes_the_key_before_any_attempt_and_is_frozen_after():
    store = DraftStore()
    draft = store.create("ticket", "u", {"title": "Écran"})
    key = draft.idempotency_key
    assert store.update_payload(draft, {"title": "Écran 27 pouces"})
    assert draft.idempotency_key != key
    draft.attempted = True
    assert not store.update_payload(draft, {"title": "Autre chose"})
    assert store.update_payload(draft, {"title": "Écran 27 pouces"})


def test_modified_confirmation_creates_once_and_replay_returns_same_reference():
    h = make_harness()
    reply, _ = run(h.say("J'ai besoin d'un écran supplémentaire"))
    data = action_data(reply.cards, "confirm_ticket")
    created, _ = run(h.click({**data, "title": "Écran supplémentaire 27 pouces"}))
    assert "POC-11" in created.text
    assert h.store.ticket_by_reference("POC-11")["ticket"]["title"] == "Écran supplémentaire 27 pouces"
    replay, _ = run(h.click(data))
    assert "POC-11" in replay.text
    assert h.store.ticket_by_reference("POC-12") is None


def test_question_without_validated_source_invents_nothing():
    h = make_harness()
    tools = h.assistant.tools_for(COLLABORATOR)
    assert tools.search_validated_docs("zorglub quantique intergalactique") == []
    assert tools.artifacts.citations == []
    reply, _ = run(h.say("Comment paramétrer le zorglub quantique intergalactique ?"))
    assert "pas trouvé de réponse validée" in reply.text
    assert "Source" not in reply.text and "http" not in reply.text


class _FakeCredential:
    def get_token(self, *scopes):
        assert scopes == ("https://search.azure.com/.default",)
        return type("T", (), {"token": "jeton-test"})()


def _search_backend(handler):
    local = MarkdownKnowledgeBase(REPO_ROOT / "knowledge")
    return AzureSearchKnowledge(
        "https://srch.example", "kb", local, credential=_FakeCredential(), transport=httpx.MockTransport(handler)
    )


def test_knowledge_uses_local_base_when_search_is_not_configured():
    assert isinstance(build_knowledge(REPO_ROOT / "knowledge"), MarkdownKnowledgeBase)


def test_azure_search_results_are_cited_with_their_validated_source():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers["Authorization"]
        seen["path"] = request.url.path
        return httpx.Response(200, json={"value": [
            {"source": "acces-distant-vpn.md", "title": "Accès distant", "section": "VPN", "text": "Lancer le client.", "@search.score": 3.2}
        ]})

    knowledge = _search_backend(handler)
    found = knowledge.search("vpn ne se connecte pas")
    assert seen == {"auth": "Bearer jeton-test", "path": "/indexes/kb/docs/search"}
    assert knowledge.last_backend == "azure-search"
    assert found[0].citation == "Accès distant — VPN (acces-distant-vpn.md)"


def test_unrelated_search_hits_are_not_cited_as_sources():
    knowledge = _search_backend(lambda request: httpx.Response(200, json={"value": [
        {"source": "messagerie-teams.md", "title": "Messagerie", "section": "Boîte pleine", "text": "Archiver les anciens messages.", "@search.score": 0.4}
    ]}))
    assert knowledge.search("recette de la tarte aux pommes") == []


def test_search_outage_falls_back_to_validated_local_base():
    knowledge = _search_backend(lambda request: httpx.Response(503))
    found = knowledge.search("VPN")
    assert knowledge.last_backend == "local"
    assert knowledge.last_error == "HTTPStatusError"
    assert found and found[0].source.endswith(".md")
    assert knowledge.passages


def test_knowledge_probe_reports_backend_and_fallback_reason():
    from agent.hosting.server import probe_knowledge

    result = probe_knowledge(_search_backend(lambda request: httpx.Response(403)), "VPN")
    assert result["backend"] == "local" and result["error"] == "HTTPStatusError"
    assert result["citations"] and all(c.endswith(".md)") for c in result["citations"])


SHAREPOINT = "https://contoso.sharepoint.com/sites/support-it-kb/"


def test_documented_answer_links_the_full_sharepoint_procedure():
    from agent.af_orchestrator import sources_tail

    h = make_harness()
    tools = h.assistant.tools_for(COLLABORATOR)
    found = tools.search_validated_docs("Le VPN ne se connecte pas")
    assert found
    citation = found[0]["citation"]
    assert citation.endswith(".md)")
    assert tools.artifacts.citation_links[citation].startswith(SHAREPOINT)
    tail = sources_tail(tools.artifacts)
    assert tail.startswith("\n\nSource : [")
    assert f"]({SHAREPOINT}" in tail and ".md)" not in tail.split("](")[0]
    already = sources_tail(tools.artifacts, already_cited=True)
    assert already.startswith("\n\n📄 Procédure complète : [")
    assert already.count("acces-distant-vpn.docx") == 1


def test_sharepoint_links_can_be_overridden_per_tenant(tmp_path, monkeypatch):
    from agent.knowledge import load_links, source_markdown

    monkeypatch.delenv("KNOWLEDGE_SHAREPOINT_URLS")
    (tmp_path / "sharepoint-links.example.json").write_text('{"a.md": "https://modele/a"}', encoding="utf-8")
    assert load_links(tmp_path) == {}
    (tmp_path / "sharepoint-links.json").write_text('{"a.md": "https://x/a", "b.md": "http://non-securise"}', encoding="utf-8")
    monkeypatch.setenv("KNOWLEDGE_SHAREPOINT_URLS", '{"a.md": "https://tenant/a"}')
    assert load_links(tmp_path) == {"a.md": "https://tenant/a"}
    assert source_markdown("Titre — Section (a.md)", "https://tenant/a") == "[Titre — Section](https://tenant/a)"
    assert source_markdown("Titre — Section (a.md)") == "Titre — Section (a.md)"
