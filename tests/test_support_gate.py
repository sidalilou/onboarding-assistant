"""Documentation d'abord : pas de brouillon de demande avant une solution documentée."""

from agent.support_gate import ESCALATE, KB_ANSWERED, KB_EMPTY, REFUSAL, SupportGate
from testkit import COLLABORATOR, action_data, all_text, find_actions, make_harness, run

OID = "user-1"


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_how_to_question_does_not_allow_a_draft():
    assert not SupportGate().allows_draft(OID, "Mon VPN ne se connecte pas")


def test_explicit_request_allows_a_draft():
    assert SupportGate().allows_draft(OID, "Peux-tu créer un ticket pour mon VPN ?")
    assert SupportGate().allows_draft(OID, "J'ai besoin d'un nouvel écran")


def test_not_resolved_after_documented_answer_allows_a_draft():
    gate = SupportGate()
    gate.set(OID, KB_ANSWERED)
    assert gate.allows_draft(OID, "Ça ne résout pas mon problème")
    assert gate.state(OID) == ESCALATE


def test_plain_no_after_documented_answer_allows_a_draft_but_not_thanks():
    gate = SupportGate()
    gate.set(OID, KB_ANSWERED)
    assert not gate.allows_draft(OID, "Non merci, c'est bon")
    assert gate.allows_draft(OID, "Non")


def test_yes_after_no_document_allows_a_draft():
    gate = SupportGate()
    gate.set(OID, KB_EMPTY)
    assert gate.allows_draft(OID, "oui vas-y")


def test_yes_without_context_does_not_allow_a_draft():
    assert not SupportGate().allows_draft(OID, "oui")


def test_state_expires():
    clock = FakeClock()
    gate = SupportGate(ttl_seconds=60, clock=clock)
    gate.set(OID, KB_ANSWERED)
    clock.now = 61
    assert gate.state(OID) is None
    assert not gate.allows_draft(OID, "ça ne marche pas")


def test_draft_ticket_tool_refuses_when_not_allowed():
    h = make_harness()
    tools = h.assistant.tools_for(COLLABORATOR)
    tools.draft_allowed = False
    result = run(tools.draft_ticket(category="QUESTION", title="Test VPN", description="Le VPN ne marche pas"))
    assert result == REFUSAL
    assert tools.artifacts.draft_refused
    assert not tools.artifacts.ticket_drafts


def test_problem_gets_documented_answer_first_then_draft_when_not_resolved():
    h = make_harness()
    reply, sink = run(h.say("Mon VPN ne se connecte pas"))
    text = all_text(reply, sink)
    assert "Source" in text
    assert "résout" in text
    assert not any(d.get("action") == "confirm_ticket" for c in reply.cards for d in find_actions(c))

    reply, sink = run(h.say("Ça ne résout pas mon problème, crée une demande"))
    action_data(reply.cards, "confirm_ticket")


def test_after_ticket_creation_a_new_problem_goes_back_to_documentation():
    h = make_harness()
    reply, _ = run(h.say("Crée un ticket : mon écran ne s'allume plus"))
    run(h.click(action_data(reply.cards, "confirm_ticket")))
    reply, sink = run(h.say("Mon VPN ne se connecte pas"))
    assert not any(d.get("action") == "confirm_ticket" for c in reply.cards for d in find_actions(c))
    assert "Source" in all_text(reply, sink)


def test_status_question_marks_history_stale_instead_of_erasing_it():
    h = make_harness()
    stale = []
    h.assistant.orchestrator.mark_stale = stale.append
    run(h.say("Où en est mon dossier d'arrivée ?"))
    assert stale == [COLLABORATOR.object_id]
    run(h.say("Comment me connecter au wifi ?"))
    assert stale == [COLLABORATOR.object_id]


def test_generic_ticket_request_reuses_the_previous_documented_topic():
    h = make_harness()
    run(h.say("Mon VPN ne se connecte pas"))
    reply, _ = run(h.say("je veux créer un ticket"))
    data = action_data(reply.cards, "confirm_ticket")
    draft = h.assistant.drafts.get(data["draftId"], COLLABORATOR.object_id, "ticket")
    assert "VPN" in draft.payload["title"]
    assert "VPN" in draft.payload["description"]
    assert "Poste" in all_text(reply) or "WORKSTATION" in all_text(reply) or "logiciel" in all_text(reply).lower()


def test_support_topic_survives_a_restart_through_the_store():
    from agent.storage import MemoryConversationStore

    store = MemoryConversationStore()
    gate = SupportGate(store=store)
    gate.after_turn(OID, searched=True, found=True, drafted=False, text="Mon VPN ne se connecte pas", citation="Guide VPN")
    run(gate.save(OID))
    restarted = SupportGate(store=store)
    run(restarted.load(OID))
    assert restarted.state(OID) == KB_ANSWERED
    assert restarted.topic(OID) == {"text": "Mon VPN ne se connecte pas", "citation": "Guide VPN"}
    assert restarted.allows_draft(OID, "ça ne marche toujours pas")


def test_dialogue_history_survives_a_restart_and_reset_erases_it():
    from agent.af_orchestrator import AgentFrameworkOrchestrator
    from agent.storage import MemoryConversationStore

    store = MemoryConversationStore()
    first = AgentFrameworkOrchestrator("https://example.invalid", "model")
    first.attach_store(store)
    first._remember(OID, "Mon VPN ne se connecte pas", "Voici la procédure VPN.")
    run(first._save(OID))
    second = AgentFrameworkOrchestrator("https://example.invalid", "model")
    second.attach_store(store)
    run(second._load(OID))
    assert list(second._history[OID]) == [("user", "Mon VPN ne se connecte pas"), ("assistant", "Voici la procédure VPN.")]
    run(second.mark_stale(OID))
    assert OID in second._stale and second._history[OID]
    run(second.forget(OID))
    assert run(store.get(f"history:{OID}")) is None

