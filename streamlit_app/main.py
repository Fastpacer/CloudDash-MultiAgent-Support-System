import os
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent

if str(ROOT_DIR) not in sys.path:
    sys.path.append(str(ROOT_DIR))


import streamlit as st

# app.utils.config_loader instantiates Settings() at import time
# and requires GROQ_API_KEY. On Streamlit Cloud the local .env is
# not deployed, so mirror flat top-level secrets into the process
# environment BEFORE importing the graph (which triggers it).
try:
    for _secret_key, _secret_value in st.secrets.items():
        if isinstance(_secret_value, str) and _secret_value:
            os.environ.setdefault(_secret_key, _secret_value)
except Exception:
    pass  # local dev without secrets.toml: .env file is used

from app.orchestration.graph import (
    graph,
)

from app.orchestration.state import (
    ConversationState,
    ConversationMessage,
)

from streamlit_app.session_manager import (
    initialize_session,
    load_user_conversations_to_session,
)

from streamlit_app.components import (
    render_header,
    render_sidebar,
)

from streamlit_app.chat_ui import (
    render_chat_history,
)

from app.memory.session_manager import (
    authenticate_user,
    register_user,
    load_user_conversations,
)

from app.memory.conversation_store import (
    save_message,
)

from app.guardrails.input_guard import (
    validate_input,
)

from app.observability.logger import (
    logger,
)

from app.observability.metrics import (
    increment_metric,
)

from app.observability.tracing import (
    start_trace,
    end_trace,
)


# ---------------------------------------------------
# Streamlit Page Config
# ---------------------------------------------------

st.set_page_config(
    page_title="CloudDash AI Support",
    page_icon="☁️",
    layout="wide",
)


# ---------------------------------------------------
# Initialize Session
# ---------------------------------------------------

initialize_session()


# ---------------------------------------------------
# Authentication State
# ---------------------------------------------------

if not st.session_state.get(
    "authenticated",
    False,
):

    st.title(
        "☁️ CloudDash AI Support"
    )

    st.subheader(
        "Login / Signup"
    )

    username = st.text_input(
        "Username"
    )

    password = st.text_input(
        "Password",
        type="password",
    )

    col1, col2 = st.columns(2)

    # -----------------------------------------------
    # Login Button
    # -----------------------------------------------

    with col1:

        if st.button(
            "Login"
        ):

            if username and password:

                user_data = authenticate_user(
                    username,
                    password,
                )

                if user_data:

                    st.session_state.authenticated = True

                    st.session_state.username = (
                        username
                    )

                    st.session_state.user_id = (
                        user_data["user_id"]
                    )

                    load_user_conversations_to_session(
                        username
                    )

                    st.success(
                        "Login successful!"
                    )

                    st.rerun()

                else:

                    st.error(
                        "Invalid username or password"
                    )

            else:

                st.warning(
                    "Please enter username and password"
                )

    # -----------------------------------------------
    # Signup Button
    # -----------------------------------------------

    with col2:

        if st.button(
            "Signup"
        ):

            if username and password:

                success = register_user(
                    username,
                    password,
                )

                if success:

                    st.session_state.authenticated = True

                    st.session_state.username = (
                        username
                    )

                    user_data = authenticate_user(
                        username,
                        password,
                    )

                    st.session_state.user_id = (
                        user_data["user_id"]
                    )

                    st.success(
                        "Account created successfully!"
                    )

                    st.rerun()

                else:

                    st.error(
                        "Username already exists"
                    )

            else:

                st.warning(
                    "Please enter username and password"
                )

    st.stop()


# ---------------------------------------------------
# Sidebar
# ---------------------------------------------------

render_sidebar()

with st.sidebar:

    st.success(
        (
            "Logged in as: "
            f"{st.session_state.username}"
        )
    )

    if st.button(
        "Logout"
    ):

        st.session_state.clear()

        st.rerun()


# ---------------------------------------------------
# Header
# ---------------------------------------------------

render_header()


# ---------------------------------------------------
# Conversation Header
# ---------------------------------------------------

st.caption(
    (
        "Conversation ID: "
        f"{st.session_state.conversation_id}"
    )
)


# ---------------------------------------------------
# Render Chat History
# ---------------------------------------------------

render_chat_history()


# ---------------------------------------------------
# Chat Input
# ---------------------------------------------------

user_input = st.chat_input(
    "Describe your issue..."
)


# ---------------------------------------------------
# Process User Message
# ---------------------------------------------------

if user_input:

    trace_start = start_trace()

    increment_metric(
        "total_requests"
    )

    # -----------------------------------------------
    # Display User Message
    # -----------------------------------------------

    st.chat_message(
        "user"
    ).markdown(user_input)

    st.session_state.chat_history.append(
        {
            "role": "user",
            "content": user_input,
        }
    )

    # -----------------------------------------------
    # Persist User Message
    # -----------------------------------------------

    save_message(
        st.session_state.conversation_id,
        ConversationMessage(
            role="user",
            content=user_input,
        ),
    )

    # -----------------------------------------------
    # Input Guardrails
    # -----------------------------------------------

    is_valid, reason = validate_input(
        user_input
    )

    if not is_valid:

        increment_metric(
            "blocked_requests"
        )

        blocked_response = (
            "Request blocked by "
            "security guardrails."
        )

        st.chat_message(
            "assistant"
        ).markdown(blocked_response)

        st.session_state.chat_history.append(
            {
                "role": "assistant",
                "content": blocked_response,
                "citations": [],
                "trace_id": "BLOCKED",
                "escalation_required": False,
            }
        )

        st.stop()

    # -----------------------------------------------
    # Build Conversation State
    # -----------------------------------------------

    conversation_messages = []

    for message in st.session_state.chat_history:

        conversation_messages.append(
            ConversationMessage(
                role=message["role"],
                content=message["content"],
            )
        )

    conversation_state = (
        ConversationState(
            trace_id=(
                st.session_state
                .conversation_id
            ),
            conversation_id=(
                st.session_state
                .conversation_id
            ),
            messages=conversation_messages,
        )
    )

    # -----------------------------------------------
    # Execute Workflow
    # -----------------------------------------------

    with st.spinner(
        "Analyzing request..."
    ):

        result = graph.invoke(
            conversation_state
        )

    # -----------------------------------------------
    # Escalation Metrics
    # -----------------------------------------------

    if result[
        "escalation_required"
    ]:

        increment_metric(
            "escalation_requests"
        )

    # -----------------------------------------------
    # Extract Final Response
    # -----------------------------------------------

    assistant_response = (
        result["messages"][-1]
        .content
    )

    citations = result.get(
        "retrieved_docs",
        [],
    )

    trace_id = result.get(
        "trace_id",
        "N/A",
    )

    escalation_required = (
        result.get(
            "escalation_required",
            False,
        )
    )

    escalation_level = (
        result.get(
            "escalation_level", ""
        )
        or ("full" if escalation_required else "none")
    )

    # -----------------------------------------------
    # Render Assistant Response
    # -----------------------------------------------

    with st.chat_message(
        "assistant"
    ):

        st.markdown(
            assistant_response
        )

        if citations:

            with st.expander(
                "Sources"
            ):

                for citation in citations:

                    st.markdown(
                        f"- {citation}"
                    )

        st.caption(
            f"Trace ID: {trace_id}"
        )

        if escalation_level == "partial":

            st.warning(
                "⚠️ Partial escalation: part of this "
                "question couldn't be verified and "
                "may need human follow-up"
            )

        elif escalation_required:

            st.error(
                "⚠️ Escalation Required"
            )

    # -----------------------------------------------
    # Persist Assistant Response
    # -----------------------------------------------

    st.session_state.chat_history.append(
        {
            "role": "assistant",
            "content": assistant_response,
            "citations": citations,
            "trace_id": trace_id,
            "escalation_required": (
                escalation_required
            ),
            "escalation_level": escalation_level,
        }
    )

    save_message(
        st.session_state.conversation_id,
        ConversationMessage(
            role="assistant",
            content=assistant_response,
        ),
    )

    # -----------------------------------------------
    # Workflow Timing
    # -----------------------------------------------

    duration = end_trace(
        trace_start
    )

    logger.info(
        "streamlit_workflow_completed",
        username=(
            st.session_state.username
        ),
        duration_seconds=duration,
    )