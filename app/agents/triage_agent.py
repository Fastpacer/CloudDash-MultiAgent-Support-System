import re

from langchain_core.prompts import ChatPromptTemplate

from app.agents.base_agent import BaseAgent
from app.config.config_loader import ROUTING_CONFIG
from app.observability.logger import logger
from app.orchestration.state import ConversationState
from app.utils.llm_factory import get_llm


VALID_AGENTS = ("technical_agent", "billing_agent", "escalation_agent")

VALID_INTENTS = {
    "technical",
    "billing",
    "mixed",
    "escalation",
    "general",
    "unsupported",
    "ambiguous",
}

_ROUTING = ROUTING_CONFIG.get("routing", {})

_GENERAL_RE = re.compile(
    r"(^\s*(hi|hello|hey|good morning|good afternoon|good evening)\b"
    r"|\b(who are you|what can you do|what do you do|how can you help"
    r"|your capabilities)\b"
    r"|^\s*(thanks|thank you|bye|goodbye)\b)",
    re.IGNORECASE,
)

_LOW_CONFIDENCE_THRESHOLD = 0.35


def _keyword_hits(keywords, text: str):
    hits = []
    for keyword in keywords or []:
        kw = str(keyword).strip().lower()
        if not kw:
            continue
        stem = kw[:-1] if kw.endswith("s") and len(kw) > 3 else kw
        if re.search(rf"\b{re.escape(stem)}", text):
            hits.append(kw)
    return hits


def _infer_intent(agents):
    domain = [a for a in agents if a != "escalation_agent"]
    if len(domain) > 1:
        return "mixed"
    if domain == ["technical_agent"]:
        return "technical"
    if domain == ["billing_agent"]:
        return "billing"
    if agents:
        return "escalation"
    return "ambiguous"


def _default_task(agent_name: str, message: str) -> str:
    purpose = {
        "technical_agent": "Diagnose and resolve the technical issue",
        "billing_agent": "Resolve the billing issue",
        "escalation_agent": "Escalate to a human specialist",
    }[agent_name]
    return f"{purpose}: {message}" if message else purpose


def keyword_route(message: str) -> dict:
    """Deterministic routing fallback, used when the LLM output
    is missing, unparseable, or low-confidence."""

    text = (message or "").lower().strip()
    tech_hits = _keyword_hits(_ROUTING.get("technical_keywords"), text)
    billing_hits = _keyword_hits(_ROUTING.get("billing_keywords"), text)
    escalation_hits = _keyword_hits(
        _ROUTING.get("escalation_keywords"), text
    )

    agents = []
    tasks = {}
    if tech_hits:
        agents.append("technical_agent")
        tasks["technical_agent"] = _default_task(
            "technical_agent", message
        )
    if billing_hits:
        agents.append("billing_agent")
        tasks["billing_agent"] = _default_task(
            "billing_agent", message
        )
    if escalation_hits:
        agents.append("escalation_agent")
        tasks["escalation_agent"] = _default_task(
            "escalation_agent", message
        )

    if not agents and _GENERAL_RE.search(text):
        return {
            "intent": "general",
            "agents": [],
            "tasks": {},
            "confidence": 0.9,
            "reason": "keyword_general",
        }

    if agents:
        domain_hits = len(tech_hits) + len(billing_hits)
        confidence = (
            min(0.95, 0.6 + 0.1 * domain_hits) if domain_hits else 0.8
        )
        return {
            "intent": _infer_intent(agents),
            "agents": agents,
            "tasks": tasks,
            "confidence": confidence,
            "reason": "keyword_routing",
        }

    return {
        "intent": "ambiguous",
        "agents": ["escalation_agent"],
        "tasks": {
            "escalation_agent": _default_task(
                "escalation_agent", message
            )
        },
        "confidence": 0.35,
        "reason": "no_routing_keywords_matched",
    }


def parse_triage_response(raw_response) -> dict:
    """Parse the triage LLM's text output tolerantly.

    Handles markdown fences/bold/bullets and casing drift, drops
    unknown agents, dedupes agent names, and infers a missing or
    invalid INTENT from the validated agent list.
    """

    text = str(raw_response or "")
    lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            continue
        stripped = stripped.replace("**", "")
        stripped = re.sub(r"^[-*•#]+\s*", "", stripped)
        lines.append(stripped)
    clean = "\n".join(lines)

    def section(name, following):
        pattern = (
            rf"(?im)^{name}\s*:\s*(.*?)(?=^\s*(?:{'|'.join(following)})"
            r"\s*:|\Z)"
        )
        match = re.search(pattern, clean, re.DOTALL)
        return match.group(1) if match else ""

    headings = ["INTENT", "AGENTS", "TASKS", "CONFIDENCE", "REASON"]

    intent = ""
    intent_match = re.search(
        r"\b(" + "|".join(sorted(VALID_INTENTS)) + r")\b",
        section("INTENT", headings[1:]).lower(),
    )
    if intent_match:
        intent = intent_match.group(1)

    agents_section = section(
        "AGENTS", ["TASKS", "CONFIDENCE", "REASON"]
    )
    agents = []
    if not re.search(r"\b(none|no agents?)\b", agents_section.lower()):
        for name in re.findall(
            r"\b(technical_agent|billing_agent|escalation_agent)\b",
            agents_section.lower(),
        ):
            if name not in agents:
                agents.append(name)

    tasks = {}
    for line in section("TASKS", ["CONFIDENCE", "REASON"]).splitlines():
        match = re.match(
            r"\s*(technical_agent|billing_agent|escalation_agent)"
            r"\s*:\s*(.+?)\s*$",
            line.strip(),
            re.IGNORECASE,
        )
        if match:
            tasks[match.group(1).lower()] = match.group(2).strip()

    confidence = 0.5
    conf_match = re.search(
        r"(\d+(?:\.\d+)?)",
        section("CONFIDENCE", ["REASON"]),
    )
    if conf_match:
        confidence = float(conf_match.group(1))
        if confidence > 1.0:
            confidence = confidence / 100.0 if confidence <= 100 else 1.0
        confidence = max(0.0, min(1.0, confidence))

    reason = " ".join(section("REASON", []).split())[:200]

    if intent in {"general", "unsupported"}:
        agents = []
        tasks = {}
    elif not agents:
        agents = {
            "technical": ["technical_agent"],
            "billing": ["billing_agent"],
            "mixed": ["technical_agent", "billing_agent"],
            "escalation": ["escalation_agent"],
        }.get(intent, [])
    if not intent or intent == "ambiguous" and agents != ["escalation_agent"]:
        if intent not in VALID_INTENTS or (
            intent == "ambiguous"
            and agents
            and agents != ["escalation_agent"]
        ):
            intent = _infer_intent(agents)
    if intent in {"general", "unsupported"}:
        agents = []
        tasks = {}

    tasks = {a: t for a, t in tasks.items() if a in agents}

    return {
        "intent": intent,
        "agents": agents,
        "tasks": tasks,
        "confidence": confidence,
        "reason": reason,
    }


class TriageAgent(BaseAgent):
    def __init__(self):
        super().__init__(agent_name="triage_agent")
        self.llm = get_llm()

        routing = _ROUTING
        tech_kw = ", ".join(routing.get("technical_keywords", []))
        billing_kw = ", ".join(routing.get("billing_keywords", []))
        escalation_kw = ", ".join(
            routing.get("escalation_keywords", [])
        )

        self.prompt = ChatPromptTemplate.from_template(
            f"""
You are the CloudDash Workflow Triage Agent. Classify the user
message into exactly one intent and assign agents with focused,
non-overlapping tasks.

INTENTS:
- technical: CloudDash infrastructure, APIs, SSO, dashboards,
  monitoring, sync, integrations -> technical_agent
- billing: subscriptions, pricing, invoices, refunds, payments,
  upgrades, licensing -> billing_agent
- mixed: both technical and billing parts -> both agents, separate
  tasks. Add escalation_agent only if also legal/outage/data-loss/
  manager/severe frustration.
- escalation: legal, production outage, data loss, severe
  frustration, or a request a human must handle -> escalation_agent
- general: greeting, thanks, goodbye, identity, or "what can you
  do" help questions needing no product lookup -> AGENTS: none
- unsupported: clearly NOT about CloudDash product/support/
  billing/account (general knowledge, personal topics, unrelated
  coding) -> AGENTS: none
- ambiguous: possibly CloudDash-related but too vague to classify
  -> escalation_agent

AVAILABLE AGENTS:
technical_agent - infrastructure, APIs, SSO, dashboards, monitoring
billing_agent - subscriptions, pricing, invoices, upgrades, licensing
escalation_agent - human handover for escalation/ambiguous requests

ROUTING KEYWORD HINTS (classify by meaning, not keywords alone):
Technical: {tech_kw}
Billing: {billing_kw}
Escalation: {escalation_kw}

IMPORTANT:
- Do NOT let billing agents diagnose infrastructure
- Do NOT let technical agents discuss pricing
- If UNSUPPORTED, do not force-fit a domain agent
- In TASKS, preserve exact names and values from the user
  message verbatim (plan names such as Pro/Enterprise, product
  names, error terms); do not paraphrase away source or
  target details, retrieval depends on them

OUTPUT FORMAT EXACTLY:
INTENT: <one intent above>
AGENTS: <comma-separated agent names, or none>
TASKS:
technical_agent: <task, omit if not assigned>
CONFIDENCE: <0.0 to 1.0>
REASON: <one short sentence>

User Message:
{{message}}
"""
        )

    def process(
        self,
        state: ConversationState,
    ) -> ConversationState:
        latest_message = (
            state.messages[-1].content if state.messages else ""
        )

        logger.info(
            "triage_started",
            trace_id=state.trace_id,
        )

        decision = None
        try:
            chain = self.prompt | self.llm
            response = chain.invoke({"message": latest_message})
            raw_response = str(
                getattr(response, "content", response)
            ).strip()
            logger.info(
                "triage_raw_response",
                response=raw_response[:1000],
            )
            decision = parse_triage_response(raw_response)
        except Exception as error:
            logger.warning(
                "triage_llm_call_failed",
                error=str(error),
                trace_id=state.trace_id,
            )

        needs_fallback = (
            decision is None
            or (
                not decision["agents"]
                and decision["intent"]
                not in {"general", "unsupported"}
            )
            or decision["confidence"] < _LOW_CONFIDENCE_THRESHOLD
        )

        if needs_fallback:
            fallback = keyword_route(latest_message)
            use_fallback = (
                decision is None
                or fallback["intent"] in {"general", "unsupported"}
                or not decision["agents"]
                or fallback["intent"] != "ambiguous"
            )
            if use_fallback:
                logger.warning(
                    "triage_fallback_used",
                    parsed_intent=(
                        decision["intent"] if decision else None
                    ),
                    parsed_agents=(
                        decision["agents"] if decision else []
                    ),
                    fallback_intent=fallback["intent"],
                    fallback_agents=fallback["agents"],
                    trace_id=state.trace_id,
                )
                decision = fallback

        intent = decision["intent"]
        agents = list(decision["agents"])
        tasks = dict(decision["tasks"])

        if intent == "unsupported" and "escalation_agent" not in agents:
            agents = ["escalation_agent"]
        if intent == "general":
            agents = []

        tasks = {
            agent: (
                tasks.get(agent, "").strip()
                or _default_task(agent, latest_message)
            )
            for agent in agents
        }

        state.intent = intent
        state.triage_confidence = float(decision["confidence"])
        state.triage_reason = decision.get("reason", "")
        state.pending_agents = agents
        state.agent_tasks = tasks
        state.current_agent = agents[0] if agents else "triage_agent"

        logger.info(
            "triage_completed",
            intent=intent,
            confidence=state.triage_confidence,
            workflow=agents,
            tasks=tasks,
            reason=state.triage_reason,
            trace_id=state.trace_id,
        )

        return state
