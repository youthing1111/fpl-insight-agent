"""Agent limits: time per question, tool calls per question, tokens per session."""

import pytest

from fpl_agent.agent.limits import Budget, LimitReached, Limits
from fpl_agent.llm import ChatResult


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _budget(**limits) -> tuple[Budget, Clock]:
    clock = Clock()
    return Budget(Limits(**limits), clock=clock), clock


def _usage(prompt: int, out: int) -> ChatResult:
    return ChatResult("", "", "m", eval_count=out, prompt_eval_count=prompt)


def test_time_limit_per_question_resets_on_the_next():
    budget, clock = _budget(question_seconds=10)
    budget.start_question()
    clock.now = 9.9
    budget.check_time()
    clock.now = 10.1
    with pytest.raises(LimitReached) as exc:
        budget.check_time()
    assert exc.value.kind == "time"
    budget.start_question()
    budget.check_time()
    assert budget.seconds_left == pytest.approx(10)


def test_tool_call_limit_per_question():
    budget, _ = _budget(tool_calls_per_question=2)
    budget.start_question()
    budget.before_tool("retrieve")
    budget.before_tool("query_db")
    assert budget.tool_calls_left == 0
    with pytest.raises(LimitReached) as exc:
        budget.before_tool("retrieve")
    assert exc.value.kind == "tool_calls" and "retrieve not run" in str(exc.value)
    budget.start_question()
    budget.before_tool("retrieve")  # a new question gets a fresh count


def test_tool_call_also_checks_time():
    budget, clock = _budget(question_seconds=5)
    budget.start_question()
    clock.now = 6
    with pytest.raises(LimitReached) as exc:
        budget.before_tool("retrieve")
    assert exc.value.kind == "time" and budget.tool_calls == 0


def test_session_tokens_stop_new_questions_not_the_current_one():
    budget, _ = _budget(session_tokens=1000)
    budget.start_question()
    budget.add_usage(_usage(prompt=700, out=200))
    budget.add_usage(None)  # a call that produced no stats
    budget.start_question()  # 900 < 1000: still allowed
    budget.add_usage(_usage(prompt=150, out=50))
    assert budget.tokens_used == 1100
    with pytest.raises(LimitReached) as exc:
        budget.start_question()
    assert exc.value.kind == "session_tokens"
    assert budget.summary() == "session 1.1k/1k tokens"


def test_time_check_cuts_a_streaming_answer(monkeypatch):
    """Raising from on_event closes the Ollama stream (stops generation)."""
    import json

    import httpx

    from fpl_agent.llm import OllamaChat

    lines = [json.dumps({"message": {"content": "tok"}}) for _ in range(50)]
    body = ("\n".join(lines) + "\n").encode()
    real_client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kw: real_client(
            transport=httpx.MockTransport(lambda r: httpx.Response(200, content=body)), **kw
        ),
    )
    budget, clock = _budget(question_seconds=1)
    budget.start_question()
    seen = []

    def on_event(kind, text):
        seen.append(text)
        clock.now += 0.1
        budget.check_time()

    with pytest.raises(LimitReached):
        OllamaChat("http://ollama", "m").complete([], on_event=on_event)
    assert len(seen) == 11  # cut at the first token past 1s, not after all 50
