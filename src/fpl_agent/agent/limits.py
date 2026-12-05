"""Hard limits for the agent: time per question, tool calls per question, tokens per session.

One `Budget` lives for a chat session. The agent loop calls it at fixed points:

    start_question()   new question: resets the clock and tool count; refuses once the
                       session's token budget is spent
    check_time()       before each LLM call and on every streamed token, so a slow
                       generation is cut mid-stream (closing the stream stops Ollama)
    before_tool(name)  before each tool runs
    add_usage(result)  after each LLM call: prompt + generated tokens

A tripped limit raises `LimitReached`; the caller decides what to do (answer from the
evidence so far, or stop). Embedding calls aren't counted: they're small and not chat.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass, field

from fpl_agent.llm import ChatResult


class LimitReached(Exception):
    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind  # "time" | "tool_calls" | "session_tokens"


@dataclass(frozen=True)
class Limits:
    question_seconds: float = 90.0
    tool_calls_per_question: int = 6
    session_tokens: int = 200_000


@dataclass
class Budget:
    limits: Limits = field(default_factory=Limits)
    clock: Callable[[], float] = time.monotonic
    tokens_used: int = 0
    tool_calls: int = 0
    _started: float | None = None

    def start_question(self) -> None:
        if self.tokens_used >= self.limits.session_tokens:
            raise LimitReached(
                "session_tokens",
                f"Session token budget used ({self.tokens_used:,}/"
                f"{self.limits.session_tokens:,}). Start a new chat.",
            )
        self._started = self.clock()
        self.tool_calls = 0

    @property
    def elapsed(self) -> float:
        return 0.0 if self._started is None else self.clock() - self._started

    @property
    def seconds_left(self) -> float:
        return max(0.0, self.limits.question_seconds - self.elapsed)

    @property
    def tool_calls_left(self) -> int:
        return max(0, self.limits.tool_calls_per_question - self.tool_calls)

    def check_time(self) -> None:
        if self._started is not None and self.elapsed > self.limits.question_seconds:
            raise LimitReached(
                "time", f"Question took over {self.limits.question_seconds:.0f}s; stopped."
            )

    def before_tool(self, name: str) -> None:
        self.check_time()
        if self.tool_calls >= self.limits.tool_calls_per_question:
            raise LimitReached(
                "tool_calls",
                f"Tool limit reached ({self.limits.tool_calls_per_question} calls); "
                f"{name} not run.",
            )
        self.tool_calls += 1

    def exclude(self, seconds: float) -> None:
        """Take `seconds` (an agent-triggered ingest) off the question's clock: fetching
        news isn't the model being slow (owner decision, 2026-12-05)."""
        if self._started is not None:
            self._started += seconds

    def add_usage(self, result: ChatResult | None) -> None:
        if result is not None:
            self.tokens_used += result.prompt_eval_count + result.eval_count

    def summary(self) -> str:
        used, cap = self.tokens_used / 1000, self.limits.session_tokens / 1000
        return f"session {used:.1f}k/{cap:.0f}k tokens"
