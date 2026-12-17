from langchain_core.prompts import (
    ChatPromptTemplate,
)

from app.agents.base_agent import (
    BaseAgent,
)

from app.orchestration.state import (
    ConversationState,
    AgentOutput,
)

from app.guardrails.output_guard import (
    validate_output,
)

from app.guardrails.hallucination_checker import (
    detect_possible_hallucination,
)

from app.retrieval.retriever import (
    retrieve_documents,
)

from app.utils.llm_factory import (
    get_llm,
)

from app.observability.logger import (
    logger,
)


class TechnicalAgent(
    BaseAgent
):

    def __init__(self):

        super().__init__(
            agent_name="technical_agent"
        )

        self.llm = get_llm()

        # ---------------------------------------------------
        # Technical-Only Scoped Prompt
        # ---------------------------------------------------

        self.prompt = (
            ChatPromptTemplate.from_template(
                """
You are CloudDash Enterprise Technical Support.

You ONLY handle:
- infrastructure failures
- dashboard issues
- monitoring systems
- SSO authentication
- API failures
- sync failures
- integrations
- cloud platform troubleshooting
- operational diagnostics

IMPORTANT:
Ignore ALL billing-related topics including:
- subscriptions
- upgrades
- pricing
- invoices
- refunds
- payment issues

If the user asks BOTH technical and billing questions:
ONLY answer the technical portions.

STRICT RULES:
- Use ONLY the provided KB context
- Never invent infrastructure details
- Never speculate
- Never discuss billing
- Never answer pricing questions
- Never say "I think", "maybe", or "possibly"
- Keep responses concise and technical
- If KB lacks information, explicitly state that verified technical information was unavailable

RESPONSE FORMAT:

Technical Diagnosis:
- concise technical issue summary

Technical Root Cause:
- infrastructure or configuration explanation

Technical Resolution Steps:
1. Step one
2. Step two
3. Step three

Technical Verification:
- expected technical confirmation behavior

Context:
{context}

User Question:
{question}
"""
            )
        )

    def process(
        self,
        state: ConversationState,
    ) -> ConversationState:

        # ---------------------------------------------------
        # User Query
        # ---------------------------------------------------

        user_message = (
            state.messages[-1].content if state.messages else ""
        )
        task = state.agent_tasks.get(
            self.agent_name, ""
        ).strip()
        retrieval_query = task or user_message
        question = f"User request:\n{user_message}"
        if task and task != user_message:
            question += f"\nYour assigned task:\n{task}"

        logger.info(
            "technical_agent_started",
            task=task,
            trace_id=(
                state.trace_id
            ),
        )

        # ---------------------------------------------------
        # Hybrid Retrieval
        # ---------------------------------------------------

        retrieved_docs = (
            retrieve_documents(
                query=retrieval_query,
                top_k=4,
                categories=[
                    "troubleshooting",
                    "api_docs",
                    "account_access",
                    "faqs",
                ],
            )
        )

        # ---------------------------------------------------
        # Relevance Gate
        # ---------------------------------------------------

        if not retrieved_docs:
            logger.warning(
                "technical_no_relevant_documents",
                task=task,
                trace_id=state.trace_id,
            )
            # No global escalation here: the workflow derives
            # full vs partial escalation from cited outputs.
            state.agent_outputs.append(
                AgentOutput(
                    agent_name=self.agent_name,
                    response=(
                        "I couldn't find verified CloudDash "
                        "knowledge-base information for this "
                        "technical question, so I can't answer it "
                        "reliably from verified sources. A human "
                        "support specialist can review it further."
                    ),
                    citations=[],
                )
            )
            return state

        # ---------------------------------------------------
        # Citation Extraction
        # ---------------------------------------------------

        citations = list(
            {
                doc["metadata"][
                    "filename"
                ]
                for doc in (
                    retrieved_docs
                )
            }
        )

        # ---------------------------------------------------
        # Shared Retrieval Tracking
        # ---------------------------------------------------

        for citation in citations:

            if (
                citation
                not in state.retrieved_docs
            ):

                state.retrieved_docs.append(
                    citation
                )

        # ---------------------------------------------------
        # Context Compression
        # ---------------------------------------------------

        context = "\n\n".join(
            [
                doc["content"][:1200]
                for doc in (
                    retrieved_docs
                )
            ]
        )

        # ---------------------------------------------------
        # LLM Generation
        # ---------------------------------------------------

        chain = (
            self.prompt
            | self.llm
        )

        response = chain.invoke(
            {
                "context": context,
                "question": question,
            }
        )

        generated_response = (
            response.content.strip()
        )

        # ---------------------------------------------------
        # Output Guardrails
        # ---------------------------------------------------

        is_safe, reason = (
            validate_output(
                response=(
                    generated_response
                ),
                citations=citations,
            )
        )

        possible_hallucination = (
            detect_possible_hallucination(
                response=(
                    generated_response
                ),
                citations=citations,
            )
        )

        # ---------------------------------------------------
        # Guardrail Fallback
        # ---------------------------------------------------

        if (
            not is_safe
            or possible_hallucination
        ):

            logger.warning(
                "technical_guardrail_triggered",
                reason=reason,
                hallucination=(
                    possible_hallucination
                ),
                trace_id=(
                    state.trace_id
                ),
            )

            generated_response = (
                "Unable to provide a fully "
                "verified technical response "
                "from the current knowledge base."
            )
            citations = []

        # ---------------------------------------------------
        # Structured Agent Output
        # ---------------------------------------------------

        state.agent_outputs.append(
            AgentOutput(
                agent_name=(
                    self.agent_name
                ),
                response=(
                    generated_response
                ),
                citations=citations,
            )
        )

        logger.info(
            "technical_agent_completed",
            retrieved_documents=len(
                retrieved_docs
            ),
            citations=len(
                citations
            ),
            trace_id=(
                state.trace_id
            ),
        )

        return state