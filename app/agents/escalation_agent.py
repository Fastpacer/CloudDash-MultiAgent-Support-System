from app.agents.base_agent import BaseAgent
from app.observability.logger import logger
from app.orchestration.state import AgentOutput, ConversationState


class EscalationAgent(BaseAgent):
    """Human-handover agent.

    Like every other agent it appends an AgentOutput only; the
    workflow executor is solely responsible for creating the
    final assistant message, so escalation text is never
    overwritten by synthesis over empty agent outputs.
    """

    SUPPORTED_TOPICS = (
        "CloudDash product and support topics: infrastructure, "
        "alerts and monitoring, integrations and SSO, dashboards, "
        "APIs, account access, and billing, subscriptions, "
        "invoices, refunds and plan upgrades"
    )

    def __init__(self):
        super().__init__(agent_name="escalation_agent")

    def _message_for(self, state: ConversationState) -> str:
        if state.intent == "unsupported":
            return (
                "That question is outside what I can help with "
                "as CloudDash support, and I don't have verified "
                f"information on it. I can help with {self.SUPPORTED_TOPICS}. "
                "If this relates to your CloudDash account, a human "
                "support specialist can review it further."
            )
        if state.intent == "ambiguous":
            return (
                "I couldn't confidently classify that request, so "
                "I'm handing it to a human support specialist "
                "rather than guessing. Could you share a bit more "
                "detail about the CloudDash issue (for example, "
                "alerts, SSO, dashboard, or billing)?"
            )
        return (
            "Your issue requires escalation to a human support "
            "specialist. Our escalation team will review your "
            "account activity, technical diagnostics, and relevant "
            "billing history, and follow up with you shortly."
        )

    def process(
        self,
        state: ConversationState,
    ) -> ConversationState:
        logger.info(
            "escalation_triggered",
            intent=state.intent,
            trace_id=state.trace_id,
        )

        state.escalation_required = True
        state.agent_outputs.append(
            AgentOutput(
                agent_name=self.agent_name,
                response=self._message_for(state),
                citations=[],
            )
        )

        return state
