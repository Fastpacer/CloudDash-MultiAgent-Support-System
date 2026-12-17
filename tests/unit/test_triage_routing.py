from app.agents.escalation_agent import EscalationAgent
from app.agents.triage_agent import keyword_route, parse_triage_response
from app.orchestration.state import (
    AgentOutput,
    ConversationMessage,
    ConversationState,
    escalation_level_for,
)


def make_state(message, intent=""):
    return ConversationState(
        trace_id="test-trace",
        conversation_id="test-convo",
        intent=intent,
        messages=[
            ConversationMessage(role="user", content=message)
        ],
    )


# ---------------------------------------------------
# parse_triage_response
# ---------------------------------------------------


def test_parse_mixed_response_with_markdown_noise():
    raw = """
    ```
    **INTENT:** mixed
    **AGENTS:**
    - technical_agent
    - billing_agent
    **TASKS:**
    - technical_agent: Diagnose SSO login failure
    - billing_agent: Evaluate Enterprise upgrade pricing
    **CONFIDENCE:** 0.9
    **REASON:** User raised both an SSO issue and an upgrade.
    ```
    """
    decision = parse_triage_response(raw)

    assert decision["intent"] == "mixed"
    assert decision["agents"] == ["technical_agent", "billing_agent"]
    assert decision["tasks"]["technical_agent"] == (
        "Diagnose SSO login failure"
    )
    assert decision["tasks"]["billing_agent"] == (
        "Evaluate Enterprise upgrade pricing"
    )
    assert decision["confidence"] == 0.9


def test_parse_general_intent_has_no_agents():
    decision = parse_triage_response(
        "INTENT: general\nAGENTS: none\nCONFIDENCE: 0.95"
    )

    assert decision["intent"] == "general"
    assert decision["agents"] == []


def test_parse_unsupported_intent_has_no_agents():
    decision = parse_triage_response(
        "INTENT: unsupported\nAGENTS: none\nCONFIDENCE: 0.9"
    )

    assert decision["intent"] == "unsupported"
    assert decision["agents"] == []


def test_parse_dedupes_and_drops_unknown_agents():
    decision = parse_triage_response(
        "AGENTS: technical_agent, unknown_agent, technical_agent"
    )

    assert decision["agents"] == ["technical_agent"]
    assert decision["intent"] == "technical"


def test_parse_percent_confidence():
    decision = parse_triage_response(
        "INTENT: billing\nAGENTS: billing_agent\nCONFIDENCE: 85%"
    )

    assert decision["intent"] == "billing"
    assert decision["agents"] == ["billing_agent"]
    assert decision["confidence"] == 0.85


def test_parse_garbage_is_ambiguous_with_no_agents():
    decision = parse_triage_response("I do not know")

    assert decision["agents"] == []
    assert decision["intent"] == "ambiguous"


# ---------------------------------------------------
# keyword_route (deterministic fallback)
# ---------------------------------------------------


def test_keyword_route_billing():
    decision = keyword_route("I was charged twice for my subscription")

    assert decision["intent"] == "billing"
    assert decision["agents"] == ["billing_agent"]


def test_keyword_route_technical():
    decision = keyword_route(
        "CloudWatch metrics are not syncing, alerts and dashboards broken"
    )

    assert decision["intent"] == "technical"
    assert decision["agents"] == ["technical_agent"]


def test_keyword_route_mixed():
    decision = keyword_route(
        "My SSO dashboard is broken and I want upgrade pricing"
    )

    assert decision["intent"] == "mixed"
    assert decision["agents"] == ["technical_agent", "billing_agent"]
    assert set(decision["tasks"]) == {
        "technical_agent",
        "billing_agent",
    }


def test_keyword_route_escalation_only():
    decision = keyword_route("I want legal action against your company")

    assert decision["intent"] == "escalation"
    assert decision["agents"] == ["escalation_agent"]


def test_keyword_route_escalation_plus_domain():
    decision = keyword_route(
        "Production outage, alerts are down, get me a manager"
    )

    assert "technical_agent" in decision["agents"]
    assert "escalation_agent" in decision["agents"]


def test_keyword_route_general():
    decision = keyword_route("Hello, what can you do?")

    assert decision["intent"] == "general"
    assert decision["agents"] == []


def test_keyword_route_ambiguous_has_no_domain_keywords():
    decision = keyword_route("Tell me something interesting")

    assert decision["intent"] == "ambiguous"
    assert decision["agents"] == ["escalation_agent"]


# ---------------------------------------------------
# EscalationAgent output invariant
# ---------------------------------------------------


def test_escalation_agent_appends_output_not_message():
    state = make_state(
        "What is the capital of France?", intent="unsupported"
    )
    messages_before = len(state.messages)

    result = EscalationAgent().process(state)

    assert len(result.messages) == messages_before
    assert len(result.agent_outputs) == 1
    assert result.agent_outputs[0].agent_name == "escalation_agent"
    assert result.agent_outputs[0].citations == []
    assert "outside what I can help with" in (
        result.agent_outputs[0].response
    )
    assert result.escalation_required is True


def test_escalation_agent_human_message_for_escalation_intent():
    state = make_state(
        "I want legal action", intent="escalation"
    )

    result = EscalationAgent().process(state)

    assert "human support specialist" in (
        result.agent_outputs[0].response
    )


# ---------------------------------------------------
# Retrieval relevance gate
# ---------------------------------------------------


def test_filter_relevant_documents_drops_low_scores():
    from app.retrieval.retriever import filter_relevant_documents

    docs = [
        {"rerank_score": 3.9, "content": "relevant"},
        {"rerank_score": 0.0, "content": "boundary"},
        {"rerank_score": -3.9, "content": "weak_relevant"},
        {"rerank_score": -11.2, "content": "off topic"},
        {"content": "no score"},
    ]

    kept = filter_relevant_documents(docs)

    assert [doc["content"] for doc in kept] == [
        "relevant",
        "boundary",
        "weak_relevant",
    ]


def test_bm25_category_filter():
    from app.retrieval.hybrid_search import bm25_retriever

    results = bm25_retriever.retrieve(
        "upgrade Enterprise pricing steps",
        top_k=2,
        categories=["billing"],
    )

    assert results
    assert all(
        doc["metadata"]["category"] == "billing"
        for doc in results
    )


def test_dense_category_filter():
    from app.retrieval.retriever import dense_retrieve

    billing_results = dense_retrieve(
        "upgrade from Pro to Enterprise pricing",
        top_k=2,
        categories=["billing"],
    )
    assert billing_results
    assert all(
        doc["metadata"]["category"] == "billing"
        for doc in billing_results
    )

    tech_results = dense_retrieve(
        "AWS alerts not firing credentials",
        top_k=2,
        categories=["troubleshooting", "api_docs"],
    )
    assert tech_results
    assert all(
        doc["metadata"]["category"]
        in {"troubleshooting", "api_docs"}
        for doc in tech_results
    )


# ---------------------------------------------------
# Escalation level classification
# ---------------------------------------------------


def _output(agent_name, citations):
    return AgentOutput(
        agent_name=agent_name,
        response="answer",
        citations=citations,
    )


def test_escalation_level_none_when_all_verified():
    level = escalation_level_for(
        "technical",
        ["technical_agent"],
        [_output("technical_agent", ["aws_alerts.md"])],
    )

    assert level == "none"


def test_escalation_level_partial_when_some_unverified():
    level = escalation_level_for(
        "mixed",
        ["technical_agent", "billing_agent"],
        [
            _output("technical_agent", ["aws_alerts.md"]),
            _output("billing_agent", []),
        ],
    )

    assert level == "partial"


def test_escalation_level_full_when_nothing_verified():
    level = escalation_level_for(
        "billing",
        ["billing_agent"],
        [_output("billing_agent", [])],
    )

    assert level == "full"


def test_escalation_level_full_when_escalation_agent_ran():
    level = escalation_level_for(
        "mixed",
        ["technical_agent", "escalation_agent"],
        [
            _output("technical_agent", ["aws_alerts.md"]),
            _output("escalation_agent", []),
        ],
    )

    assert level == "full"


def test_escalation_level_full_for_unsupported_and_empty():
    assert (
        escalation_level_for(
            "unsupported",
            ["escalation_agent"],
            [_output("escalation_agent", [])],
        )
        == "full"
    )
    assert escalation_level_for("technical", [], []) == "full"
