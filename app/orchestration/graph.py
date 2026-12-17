from datetime import (
    datetime,
)

from langchain_core.prompts import (
    ChatPromptTemplate,
)

from langgraph.graph import (
    StateGraph,
    END,
)

from app.orchestration.state import (
    ConversationState,
    HandoverEvent,
    ConversationMessage,
    escalation_level_for,
)

from app.agents.triage_agent import (
    TriageAgent,
)

from app.agents.technical_agent import (
    TechnicalAgent,
)

from app.agents.billing_agent import (
    BillingAgent,
)

from app.agents.escalation_agent import (
    EscalationAgent,
)

from app.utils.llm_factory import (
    get_llm,
)

from app.observability.logger import (
    logger,
)


# ---------------------------------------------------
# Agent Registry
# ---------------------------------------------------

triage_agent = TriageAgent()

technical_agent = (
    TechnicalAgent()
)

billing_agent = (
    BillingAgent()
)

escalation_agent = (
    EscalationAgent()
)

AGENT_REGISTRY = {

    "technical_agent": (
        technical_agent
    ),

    "billing_agent": (
        billing_agent
    ),

    "escalation_agent": (
        escalation_agent
    ),
}


# ---------------------------------------------------
# Synthesis LLM
# ---------------------------------------------------

synthesis_llm = get_llm()

synthesis_prompt = (
    ChatPromptTemplate.from_template(
        """
You are the CloudDash Workflow Synthesis Engine.

Your job is to combine multiple specialized
agent outputs into ONE unified enterprise
support response.

IMPORTANT:
- Remove redundancy
- Merge overlapping information
- Preserve technical accuracy
- Keep the response concise
- Produce ONE coherent answer
- Do NOT mention internal orchestration
- Do NOT label sections by agent names

The final answer should feel like:
ONE intelligent enterprise assistant.

Agent Outputs:
{agent_outputs}
"""
    )
)


GENERAL_RESPONSE = """Hello! I'm CloudDash AI Support. I can help with:

- Technical issues: alerts, CloudWatch and integrations, SSO,
  dashboards and metrics, API and sync failures
- Billing: subscriptions, invoices, duplicate charges and
  refunds, pricing and plan upgrades
- Account access: API keys, RBAC roles, teams and audit logs

Describe your issue in one of those areas and I'll look up the
verified answer. Anything that needs a human, I'll escalate.
"""


def _verified_outputs(outputs):
    return [output for output in outputs if output.citations]


def _combine_without_synthesis(outputs) -> str:
    """Join agent responses verbatim, without an LLM rewrite.

    Used when no output is KB-verified (escalation or
    low-relevance fallbacks): synthesizing over empty or
    unverified outputs is what produced out-of-context answers.
    """

    return "\n\n".join(
        output.response.strip()
        for output in outputs
        if output.response.strip()
    )


# ---------------------------------------------------
# Triage Node
# ---------------------------------------------------

def triage_node(
    state: ConversationState,
):

    return triage_agent.process(
        state
    )


# ---------------------------------------------------
# Workflow Executor Node
# ---------------------------------------------------

def workflow_node(
    state: ConversationState,
):

    logger.info(
        "workflow_execution_started",
        workflow=(
            state.pending_agents
        ),
        trace_id=(
            state.trace_id
        ),
    )

    # General conversation (greetings, capabilities, thanks)
    # needs no retrieval agents and no synthesis.
    if getattr(state, "intent", "") == "general":
        state.messages.append(
            ConversationMessage(
                role="assistant",
                content=GENERAL_RESPONSE,
            )
        )
        state.current_agent = "triage_agent"
        state.escalation_required = False
        state.escalation_level = "none"
        state.workflow_completed_at = datetime.utcnow()
        state.total_handovers = 0
        state.total_agents_invoked = 0
        logger.info(
            "workflow_general_completed",
            trace_id=state.trace_id,
        )
        return state

    if (
        getattr(state, "intent", "") == "unsupported"
        and "escalation_agent" not in state.pending_agents
    ):
        state.pending_agents = ["escalation_agent"]
        state.agent_tasks.setdefault(
            "escalation_agent",
            "Explain the scope limitation and offer human help",
        )

    previous_agent = (
        "triage_agent"
    )

    aggregated_citations = (
        set()
    )

    # Escalation severity is derived at the end from intent,
    # completed agents, and which outputs are KB-cited; agents
    # do not set the global flag themselves any more.

    # -----------------------------------------------
    # Sequential Workflow Execution
    # -----------------------------------------------

    for agent_name in (
        state.pending_agents
    ):

        agent = (
            AGENT_REGISTRY.get(
                agent_name
            )
        )

        # -------------------------------------------
        # Missing Agent Fallback
        # -------------------------------------------

        if not agent:

            logger.warning(
                "unknown_agent_detected",
                target_agent=(
                    agent_name
                ),
            )

            continue

        # -------------------------------------------
        # Handover Tracking
        # -------------------------------------------

        assigned_task = state.agent_tasks.get(
            agent_name, ""
        ).strip()

        handover_event = (
            HandoverEvent(
                source_agent=(
                    previous_agent
                ),

                target_agent=(
                    agent_name
                ),

                reason=(
                    f"assigned_task: {assigned_task}"
                    if assigned_task
                    else "workflow_transition"
                ),

                context_snapshot=(
                    state.messages[-1]
                    .content[:500]
                    if state.messages
                    else ""
                ),
            )
        )

        state.handover_history.append(
            handover_event
        )

        logger.info(
            "handover_completed",
            source_agent=(
                previous_agent
            ),
            target_agent=(
                agent_name
            ),
            task=assigned_task,
            intent=getattr(state, "intent", ""),
            trace_id=(
                state.trace_id
            ),
        )

        # -------------------------------------------
        # Execute Agent
        # -------------------------------------------

        state.current_agent = (
            agent_name
        )

        state = agent.process(
            state
        )

        # -------------------------------------------
        # Track Workflow Completion
        # -------------------------------------------

        if (
            agent_name
            not in state.completed_agents
        ):

            state.completed_agents.append(
                agent_name
            )

        previous_agent = (
            agent_name
        )

    # -----------------------------------------------
    # Aggregate Citations
    # -----------------------------------------------

    for output in (
        state.agent_outputs
    ):

        for citation in (
            output.citations
        ):

            aggregated_citations.add(
                citation
            )

    # -----------------------------------------------
    # Escalation Classification
    # -----------------------------------------------
    # "full": explicit human routing or nothing verified.
    # "partial": some agents answered from the KB, others
    # could not - the unverified part is still surfaced, it
    # is not silently dropped from the reply.

    escalation_level = escalation_level_for(
        getattr(state, "intent", ""),
        state.completed_agents,
        state.agent_outputs,
    )
    escalation_required = escalation_level != "none"

    # -----------------------------------------------
    # Final Response Assembly
    # -----------------------------------------------
    # Synthesize ONLY KB-verified outputs. Escalation and
    # low-relevance outputs are passed through verbatim so
    # their caveats cannot be rewritten into confident,
    # out-of-context answers.

    verified_outputs = _verified_outputs(
        state.agent_outputs
    )
    unverified_outputs = [
        output
        for output in state.agent_outputs
        if not output.citations
    ]

    if verified_outputs:
        combined_outputs = "\n\n".join(
            f"{output.agent_name}:\n{output.response}"
            for output in verified_outputs
        )
        synthesis_chain = synthesis_prompt | synthesis_llm
        synthesized_response = synthesis_chain.invoke(
            {"agent_outputs": combined_outputs}
        ).content.strip()
        if unverified_outputs:
            synthesized_response += (
                "\n\n"
                + _combine_without_synthesis(
                    unverified_outputs
                )
            )
    elif state.agent_outputs:
        synthesized_response = _combine_without_synthesis(
            state.agent_outputs
        )
    else:
        synthesized_response = (
            "I couldn't process this request. A human support "
            "specialist can review it further."
        )

    # -----------------------------------------------
    # Agents Invoked Section
    # -----------------------------------------------

    agents_section = (
        "\n\nAgents Invoked:\n"
    )

    for agent_name in (
        state.completed_agents
    ):

        cleaned_agent = (
            agent_name
            .replace(
                "_agent",
                ""
            )
            .replace(
                "_",
                " "
            )
            .title()
        )

        agents_section += (
            f"- {cleaned_agent}\n"
        )

    # -----------------------------------------------
    # Sources Section
    # -----------------------------------------------

    citations_section = ""

    if aggregated_citations:
        citations_section = "\n\nSources:\n" + "".join(
            f"- {citation}\n"
            for citation in sorted(aggregated_citations)
        )

    # -----------------------------------------------
    # Final Combined Response
    # -----------------------------------------------

    final_response = (
        synthesized_response
        + agents_section
        + citations_section
    )

    # -----------------------------------------------
    # Final Assistant Message
    # -----------------------------------------------

    state.messages.append(
        ConversationMessage(
            role="assistant",
            content=final_response,
        )
    )

    # -----------------------------------------------
    # Workflow Metadata
    # -----------------------------------------------

    state.escalation_required = (
        escalation_required
    )

    state.escalation_level = escalation_level

    state.workflow_completed_at = (
        datetime.utcnow()
    )

    state.total_handovers = len(
        state.handover_history
    )

    state.total_agents_invoked = len(
        state.completed_agents
    )

    logger.info(
        "workflow_synthesis_completed",
        escalation_level=escalation_level,
        agents_invoked=(
            state.completed_agents
        ),
        total_handovers=(
            state.total_handovers
        ),
        trace_id=(
            state.trace_id
        ),
    )

    return state


# ---------------------------------------------------
# Build Workflow Graph
# ---------------------------------------------------

workflow = StateGraph(
    ConversationState
)

workflow.add_node(
    "triage",
    triage_node,
)

workflow.add_node(
    "workflow_executor",
    workflow_node,
)

workflow.set_entry_point(
    "triage"
)

workflow.add_edge(
    "triage",
    "workflow_executor",
)

workflow.add_edge(
    "workflow_executor",
    END,
)

graph = workflow.compile()