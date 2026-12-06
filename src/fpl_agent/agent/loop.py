"""The agent: LangChain's `create_agent` whose final reply is the answer (ADR 0014).

    message
      → qwen3:8b (`ChatOllama`) with `retrieve` / `query_db`, until it stops calling tools
        (its reply is the answer), the tool budget is spent, or half the question's time is
        used (then the next model call gets no tools, so it answers from what it has)
      → no tool called at all: the model judged the message out of scope (its prompt says
        to reply directly then); its own reply is shown (`direct`), with no sources
      → otherwise the quote check on the reply, against the [n] evidence the tools returned
        (unverified spans lose their quote marks; the reply is shown either way)

Limits, context fitting and the step report live in one middleware (`_Limits`): no graph of
our own, no sub-agents and no separate answer call.
"""

import json
import logging
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.tools import StructuredTool

from fpl_agent.agent.language import name_words, reply_language
from fpl_agent.agent.limits import Budget, LimitReached
from fpl_agent.agent.resolve import names_note
from fpl_agent.agent.tools import Evidence, Toolbox, ToolError
from fpl_agent.kb.answer import Answer, QuoteStream, check_quotes, cited_sources
from fpl_agent.kb.prompts import (
    AGENT_SYSTEM,
    AGENT_TOOLS,
    FOLLOW_UP_NOTE,
    INGEST_TOOL,
    LANGUAGE_NAMED,
    LANGUAGE_NOTE,
)
from fpl_agent.llm import ChatResult

HISTORY_TURNS = 10  # earlier turns sent to the agent, for follow-ups (fewer if they don't fit)
HISTORY_CHARS = 600  # per earlier answer
# Context fitting: the oldest whole turns are dropped until the prompt fits `num_ctx` minus
# room for the reply. Tokens are estimated from characters (no tokenizer call): qwen3 measures
# ~3.85 chars/token on this news text and ~3.25 on the system prompt; 3.5 errs on the safe
# side for a prompt that is mostly excerpts. Replies measure 170-400 tokens.
CHARS_PER_TOKEN = 3.5
REPLY_TOKENS = 512
RESEARCH_SHARE = 0.5  # tool use stops after this share of the question's time limit
RECURSION_LIMIT = 50  # graph steps; the tool budget ends research long before this
# A time limit cut mid-stream is raised from a callback; LangChain also logs it as a
# warning, which would print into the chat. The exception still reaches the caller.
logging.getLogger("langchain_core.callbacks.manager").setLevel(logging.ERROR)


@dataclass
class Turn:
    # As the agent saw it, with code's names note (`Answer.question`): the same text in
    # history keeps Ollama's prompt cache prefix and shows which names code found then.
    question: str
    answer: str
    # This turn's tool calls and tool results: in history they show the model that earlier
    # answers came from a search, so it searches for follow-ups too instead of answering
    # from memory (which, with answers alone, it did: invented quotes included).
    trace: list[BaseMessage] = field(default_factory=list)

    def messages(self, switch: str = "") -> list[BaseMessage]:
        return [
            HumanMessage(self.question + switch),
            *self.trace,
            AIMessage(self.answer[:HISTORY_CHARS]),
        ]


def think_switch(chat) -> str:
    """What qwen3's Ollama template appends to the newest user message when `think` is set
    (" /no_think" or " /think"), and only to that one. Added to earlier questions, history
    renders as first sent, so Ollama's prompt cache covers it."""
    think = getattr(chat, "reasoning", None)
    return "" if think is None else (" /think" if think else " /no_think")


def _tokens(messages: list[BaseMessage]) -> int:
    chars = sum(
        len(m.text) + len(json.dumps(getattr(m, "tool_calls", None) or "")) + 16 for m in messages
    )
    return int(chars / CHARS_PER_TOKEN)


def fit_context(
    system: BaseMessage, older: list[list[BaseMessage]], current: list[BaseMessage], num_ctx: int
) -> list[BaseMessage]:
    """Earlier turns + this turn (without the system message), dropping the oldest whole
    turns (question, tool calls, results and answer together) while the prompt wouldn't
    leave room for the reply. This turn is never cut; `Evidence.max_chunks` bounds it."""
    limit = num_ctx - REPLY_TOKENS - _tokens([system, *current])
    while older and sum(map(_tokens, older)) > limit:
        older.pop(0)
    return [*(m for turn in older for m in turn), *current]


def this_turn(messages: list[BaseMessage], question_id: str, keep_question=False) -> list:
    """This question's messages: from the question (by id) on. Found by id, not by counting:
    the graph's message reducer merges messages that share an id."""
    i = next(i for i, m in enumerate(messages) if m.id == question_id)
    return messages[i if keep_question else i + 1 :]


def _fmt_args(args: dict) -> str:
    return ", ".join(f"{k}={v!r}" for k, v in args.items())


def _result(msg: AIMessage, model: str) -> ChatResult:
    """Ollama's stats for one model call, in the shape `Budget` and `Answer` use."""
    meta, usage = msg.response_metadata or {}, msg.usage_metadata or {}
    return ChatResult(
        content=msg.text,
        thinking=msg.additional_kwargs.get("reasoning_content", ""),
        model=meta.get("model", model),
        eval_count=usage.get("output_tokens", 0),
        prompt_eval_count=usage.get("input_tokens", 0),
        seconds=meta.get("total_duration", 0) / 1e9,
        tool_calls=[{"name": c["name"], "arguments": c["args"]} for c in msg.tool_calls],
    )


class _Stream(BaseCallbackHandler):
    """Streamed tokens to the live view. Runs in the model's thread; `raise_error` lets the
    caller's time check cut a slow generation mid-stream (closing Ollama's stream)."""

    raise_error = True

    def __init__(self, on_event: Callable[[str, str], None]) -> None:
        self.on_event = on_event

    def on_llm_new_token(self, token, *, chunk=None, **_kw: Any) -> None:
        msg = getattr(chunk, "message", None)
        thinking = msg.additional_kwargs.get("reasoning_content") if msg is not None else None
        if thinking:
            self.on_event("thinking", thinking)
        if token:
            self.on_event("content", token if isinstance(token, str) else str(token))


class _Limits(AgentMiddleware):
    """The question's limits around every model and tool call, plus context fitting."""

    def __init__(
        self,
        toolbox: Toolbox,
        budget: Budget,
        system: BaseMessage,
        older: list[list[BaseMessage]],
        question_id: str,
        num_ctx: int,
        model: str,
        on_step: Callable[[str], None],
        on_phase: Callable[[str], None] | None,
    ) -> None:
        super().__init__()
        self.toolbox, self.budget, self.system = toolbox, budget, system
        self.older, self.question_id = older, question_id
        self.num_ctx, self.model = num_ctx, model
        self.on_step, self.on_phase = on_step, on_phase
        self.tools_run = 0  # tool calls this turn (each one becomes a ToolMessage)
        self.research_seconds = budget.limits.question_seconds * RESEARCH_SHARE
        self.answering = False  # set once tools are over: the next call gets none
        self.last: ChatResult | None = None
        self._lock = threading.Lock()  # tool calls of one reply run in parallel threads

    def _stop_research(self, why: str) -> None:
        if not self.answering:
            self.answering = True
            self.on_step(f"⚠ {why}; answering")

    def wrap_model_call(self, request: ModelRequest, handler) -> ModelResponse:
        self.budget.check_time()
        if not self.answering and self.budget.elapsed > self.research_seconds:
            self._stop_research(f"research time ({self.research_seconds:.0f}s) used")
        current = this_turn(request.messages, self.question_id, keep_question=True)
        overrides: dict = {
            "messages": fit_context(self.system, list(self.older), current, self.num_ctx)
        }
        if self.answering:
            overrides["tools"] = []
        if self.on_phase:
            # The model hasn't chosen yet between a tool and a reply: "researching" is
            # set only once a tool actually runs (wrap_tool_call).
            self.on_phase("answering" if self.answering else "thinking")
        response = handler(request.override(**overrides))
        ai = next(m for m in reversed(response.result) if isinstance(m, AIMessage))
        self.last = _result(ai, self.model)
        self.budget.add_usage(self.last)
        return response

    def wrap_tool_call(self, request, handler) -> ToolMessage:
        call = request.tool_call
        name, args = str(call["name"]), call.get("args") or {}
        self.tools_run += 1
        with self._lock:
            try:
                self.budget.before_tool(name)
            except LimitReached as exc:
                if exc.kind != "tool_calls":
                    raise
                self._stop_research(str(exc))
                return ToolMessage(f"Not run: {exc}", tool_call_id=call["id"], name=name)
            if self.on_phase:
                self.on_phase("researching")
            started = time.monotonic()
            if name == "ingest" and self.on_phase:
                self.on_phase("fetching news")
            try:
                if request.tool is None:  # not one of ours: Toolbox names the valid ones
                    self.toolbox.run(name, args)
                msg = handler(request)
                summary = msg.artifact
            except ToolError as exc:
                msg = ToolMessage(f"Error: {exc}", tool_call_id=call["id"], name=name)
                summary = f"error: {exc}"
            took = time.monotonic() - started
            if name == "ingest":
                self.budget.exclude(took)
            self.on_step(f"→ {name}({_fmt_args(args)}) · {summary} · {took:.1f}s")
            return msg


def _tools(toolbox: Toolbox) -> list[StructuredTool]:
    """The agent's tools: schemas and descriptions from `AGENT_TOOLS`, run by `Toolbox`."""
    return _tool_list(bool(toolbox.refresher), toolbox.run)


def _tool_list(
    with_ingest: bool, run: Callable[[str, dict], tuple[str, str]]
) -> list[StructuredTool]:
    def make(name: str) -> Callable[..., tuple[str, str]]:
        return lambda **args: run(name, args)

    return [
        StructuredTool(
            name=spec["function"]["name"],
            description=spec["function"]["description"],
            args_schema=spec["function"]["parameters"],
            func=make(spec["function"]["name"]),
            response_format="content_and_artifact",  # (text for the model, UI summary)
        )
        for spec in [*AGENT_TOOLS, *([INGEST_TOOL] if with_ingest else [])]
    ]


def warm_agent(chat: BaseChatModel, with_ingest: bool, now: datetime | None = None) -> None:
    """Load the model and let Ollama cache the agent's fixed prompt prefix (system prompt +
    tool schemas, ~1,800 tokens, ~10 s to read on an M2) before the first question, which
    then reads only its own tokens. Same system text and tools as `run_agent`, or the cache
    misses; one output token. Not traced."""
    today = (now or datetime.now(UTC)).strftime("%Y-%m-%d")
    model = chat.model_copy(update={"num_predict": 1}) if hasattr(chat, "num_predict") else chat
    tools = _tool_list(with_ingest, lambda _name, _args: ("", ""))
    model.bind_tools(tools).invoke(
        [SystemMessage(AGENT_SYSTEM.format(today=today)), HumanMessage("warm-up")]
    )


def run_agent(
    toolbox: Toolbox,
    question: str,
    history: list[Turn],
    chat: BaseChatModel,
    budget: Budget,
    on_step: Callable[[str], None] = lambda _s: None,
    on_phase: Callable[[str], None] | None = None,
    on_event: Callable[[str, str], None] | None = None,
    now: datetime | None = None,
    callbacks: list | None = None,
    server=None,
    on_text: Callable[[str], None] | None = None,
) -> Answer:
    """Raises LimitReached for time or session tokens; a spent tool budget only ends
    tool use. `callbacks` go to every LangChain call (Langfuse tracing); `server` is the
    `OllamaServer` kept running for the question. `on_text` gets the reply as it streams,
    quote-checked span by span (`QuoteStream`): it's the same text as the Answer's."""
    today = (now or datetime.now(UTC)).strftime("%Y-%m-%d")
    system = AGENT_SYSTEM.format(today=today)
    older = [t.messages(think_switch(chat)) for t in history[-HISTORY_TURNS:]]
    # Names found in code go at the end of the prompt (the cached prefix stays the same).
    # The language rule again, last: with English prompt and tool results, qwen3:8b answered
    # a non-English question in English (eval 2026-12-01), so a detected language is named.
    language = reply_language(question, name_words(toolbox))
    lang_note = LANGUAGE_NAMED.format(language=language) if language else LANGUAGE_NOTE
    note = f"{names_note(question, toolbox)}\n{lang_note}"
    if history:
        note += f"\n{FOLLOW_UP_NOTE}"
    asked = HumanMessage(f"{question}\n\n{note}", id=str(uuid.uuid4()))
    limits = _Limits(
        toolbox,
        budget,
        HumanMessage(system),  # only measured, for fitting; the agent sends it as system
        older,
        asked.id,
        getattr(chat, "num_ctx", None) or 8192,
        getattr(chat, "model", "?"),
        on_step,
        on_phase,
    )
    agent = create_agent(chat, _tools(toolbox), system_prompt=system, middleware=[limits])
    # A reply with no tool call this turn is shown as written (direct), so it isn't checked.
    quotes = QuoteStream(lambda: list(toolbox.evidence.hits.values()) if limits.tools_run else None)

    def on_token(kind: str, text: str) -> None:
        if on_event:
            on_event(kind, text)
        if kind == "content" and on_text and (shown := quotes.feed(text)):
            on_text(shown)

    streaming = on_event is not None or on_text is not None
    config: dict = {
        "recursion_limit": RECURSION_LIMIT,
        "callbacks": [*(callbacks or []), *([_Stream(on_token)] if streaming else [])],
    }
    with server.use() if server is not None else nullcontext():
        state = agent.invoke(
            {"messages": [m for turn in older for m in turn] + [asked]},
            config=config,
        )
    if on_text and (rest := quotes.close()):
        on_text(rest)
    current = this_turn(state["messages"], asked.id)
    reply = current[-1].text if current and isinstance(current[-1], AIMessage) else ""
    result = limits.last

    if not any(isinstance(m, ToolMessage) for m in current):
        return Answer(question=asked.text, text=reply.strip(), direct=True, llm=result)
    if toolbox.evidence.dropped:
        on_step(f"⚠ {toolbox.evidence.dropped} excerpts over the {toolbox.evidence.max_chunks} cap")

    hits = list(toolbox.evidence.hits.values())  # numbered [n] in this order
    text, citations = check_quotes(reply.strip(), hits)
    # Shown even with no verified quote (owner decision, ADR 0015): unverified spans have
    # already lost their quote marks.
    return Answer(
        question=asked.text,  # with the names note, as sent: history reuses it as is
        text=text,
        citations=citations,
        hits=hits,
        llm=result,
        cited=cited_sources(text, hits),
        trace=current[:-1],
    )


def new_toolbox(
    session,
    teams,
    embedder,
    reranker=None,
    rerank_pool=20,
    k=6,
    matches=None,
    schedules=None,
    refresher=None,
):
    """`matches`: team id -> (last kickoff, match note), from `fixtures.match_context`;
    `schedules`: team id -> [(kickoff, "Home v Away")], from `fixtures.schedule`;
    `refresher`: Team -> IngestReport, turns on the `ingest` tool."""
    return Toolbox(
        session,
        list(teams),
        embedder,
        Evidence(),
        reranker,
        rerank_pool,
        k,
        matches or {},
        schedules or {},
        refresher,
    )
