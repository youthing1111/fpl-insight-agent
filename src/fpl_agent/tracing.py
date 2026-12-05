"""Optional Langfuse tracing for the agent's LangChain calls (self-hosted, ADR 0001).

Off unless LANGFUSE_HOST and both keys are set, and off for the session when Langfuse
doesn't answer its health check at start (e.g. after the idle stop): otherwise its exporter
prints connection errors into the chat. `fpl brief` and embeddings use plain
httpx (`fpl_agent.llm`) and aren't traced.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager

import httpx

from fpl_agent.config import Settings
from fpl_agent.doctor import Status, check_langfuse

HEALTH_TIMEOUT = 2.0  # seconds; a local server answers at once


def langfuse_callbacks(settings: Settings, client: httpx.Client | None = None) -> tuple[list, str]:
    """([Langfuse's LangChain CallbackHandler], "") when configured and up; ([], why) when
    configured but not reachable; ([], "") when not configured."""
    if not (
        settings.langfuse_host and settings.langfuse_public_key and settings.langfuse_secret_key
    ):
        return [], ""
    with client or httpx.Client(timeout=HEALTH_TIMEOUT) as c:
        health = check_langfuse(settings, c)
    if health.status is not Status.OK:
        why = f"Langfuse not reachable at {settings.langfuse_host}; tracing off"
        return [], f"{why} (. ./activate.sh starts it)"
    from langfuse import Langfuse
    from langfuse.langchain import CallbackHandler

    Langfuse(  # the handler uses this client; it flushes in the background and at exit
        public_key=settings.langfuse_public_key,
        secret_key=settings.langfuse_secret_key,
        host=settings.langfuse_host,
    )
    return [CallbackHandler(public_key=settings.langfuse_public_key)], ""


@contextmanager
def chat_turn(on: bool, session_id: str, question: str) -> Iterator[Callable[[str], None]]:
    """One Langfuse trace per chat turn, grouped by `session_id`: the trace's input is the
    question and its output the answer (set with the yielded function), not the agent's
    whole message list, which starts with the oldest kept turn. The agent's LangChain
    spans nest under it. A no-op when tracing is off."""
    if not on:
        yield lambda _answer: None
        return
    from langfuse import get_client, propagate_attributes

    with (
        get_client().start_as_current_observation(
            name="chat turn", as_type="agent", input=question
        ) as span,
        propagate_attributes(session_id=session_id, trace_name="chat turn"),
    ):
        yield lambda answer: span.update(output=answer)
