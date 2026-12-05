"""Thin client for the local Ollama server: embeddings and streamed chat.

Plain httpx for embeddings and the old `kb.answer` path, for direct control over `format`
(JSON schema), `think` and streaming. The agent uses LangChain's `ChatOllama`, built from the
same settings by `agent_model` (ADR 0014). Ollama is local, so this is not a scraping client
(no PoliteClient).
"""

import json
import threading
from collections.abc import Callable, Iterator
from contextlib import nullcontext, suppress
from dataclasses import dataclass, field
from typing import Protocol

import httpx
from langchain_ollama import ChatOllama

from fpl_agent.ollama_server import OllamaServer


def _using(server: OllamaServer | None):
    return server.use() if server is not None else nullcontext()


def _keep_alive(server: OllamaServer | None) -> dict:
    return {"keep_alive": server.keep_alive} if server is not None else {}


class Embedder(Protocol):
    model: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


# qwen3-embedding is instruction-aware: queries get a task prefix, documents don't.
QUERY_INSTRUCTION = (
    "Instruct: Given a question about a football player's fitness or team news, retrieve "
    "passages from club news that answer it\nQuery: "
)


@dataclass
class OllamaEmbedder:
    base_url: str
    model: str
    timeout: float = 120.0
    batch_size: int = 16
    server: OllamaServer | None = None  # starts Ollama on demand, stops it when idle

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        with _using(self.server), httpx.Client(timeout=self.timeout) as client:
            for i in range(0, len(texts), self.batch_size):
                resp = client.post(
                    f"{self.base_url}/api/embed",
                    json={
                        "model": self.model,
                        "input": texts[i : i + self.batch_size],
                        **_keep_alive(self.server),
                    },
                )
                resp.raise_for_status()
                out.extend(resp.json()["embeddings"])
        return out


@dataclass
class ChatResult:
    content: str
    thinking: str
    model: str
    eval_count: int = 0  # generated tokens
    prompt_eval_count: int = 0
    seconds: float = 0.0
    # [{"name": ..., "arguments": {...}}] when the model called tools (requests with `tools`)
    tool_calls: list[dict] = field(default_factory=list)


@dataclass
class OllamaChat:
    base_url: str
    model: str
    temperature: float = 0.0
    num_ctx: int = 8192
    think: bool = False
    timeout: float = 300.0
    options: dict = field(default_factory=dict)
    server: OllamaServer | None = None  # starts Ollama on demand, stops it when idle

    def warm(self) -> None:
        """Load the model into memory without generating (an empty generate request), so the
        first real question doesn't wait for a cold load (~30s for qwen3:8b on 16GB).
        `num_ctx` must match the chat calls, or Ollama reloads the model for them."""
        with _using(self.server), httpx.Client(timeout=self.timeout) as client:
            client.post(
                f"{self.base_url}/api/generate",
                json={
                    "model": self.model,
                    "options": {"num_ctx": self.num_ctx, **self.options},
                    **_keep_alive(self.server),
                },
            ).raise_for_status()

    def warm_in_background(self) -> threading.Thread:
        """`warm()` on a daemon thread; errors are left for the first real call to report."""

        def run() -> None:
            with suppress(httpx.HTTPError, RuntimeError):
                self.warm()

        thread = threading.Thread(target=run, name="ollama-warm", daemon=True)
        thread.start()
        return thread

    def stream(
        self, messages: list[dict], schema: dict | None = None, tools: list[dict] | None = None
    ) -> Iterator[tuple[str, str]]:
        """Yield ("thinking" | "content" | "tool_calls" | "done", text) as the model generates.
        "tool_calls" carries a JSON list of {name, arguments}; the final "done" event carries
        the JSON stats line."""
        body = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            "options": {"temperature": self.temperature, "num_ctx": self.num_ctx, **self.options},
            **_keep_alive(self.server),
        }
        # Always sent: hybrid models (qwen3:8b) think when it's omitted, which is ~10x slower.
        # Instruct-only models accept false and reject true.
        body["think"] = self.think
        if schema is not None:
            body["format"] = schema
        if tools:
            body["tools"] = tools
        with (
            _using(self.server),
            httpx.Client(timeout=self.timeout) as client,
            client.stream("POST", f"{self.base_url}/api/chat", json=body) as resp,
        ):
            if resp.status_code >= 400:
                resp.read()
                raise httpx.HTTPStatusError(
                    f"Ollama {resp.status_code}: {resp.text}", request=resp.request, response=resp
                )
            for line in resp.iter_lines():
                if not line:
                    continue
                event = json.loads(line)
                if "error" in event:
                    raise RuntimeError(f"Ollama: {event['error']}")
                msg = event.get("message") or {}
                if msg.get("thinking"):
                    yield "thinking", msg["thinking"]
                if msg.get("content"):
                    yield "content", msg["content"]
                if msg.get("tool_calls"):
                    calls = [c.get("function") or {} for c in msg["tool_calls"]]
                    yield "tool_calls", json.dumps(calls)
                if event.get("done"):
                    yield "done", line

    def complete(
        self,
        messages: list[dict],
        schema: dict | None = None,
        on_event: Callable[[str, str], None] | None = None,
        tools: list[dict] | None = None,
    ) -> ChatResult:
        """Run a chat to completion, reporting each streamed event to `on_event` (for a UI)."""
        content, thinking, calls, stats = [], [], [], {}
        for kind, text in self.stream(messages, schema, tools):
            if kind == "content":
                content.append(text)
            elif kind == "thinking":
                thinking.append(text)
            elif kind == "tool_calls":
                calls.extend(json.loads(text))
            else:
                stats = json.loads(text)
            if on_event:
                on_event(kind, text)
        return ChatResult(
            content="".join(content),
            thinking="".join(thinking),
            model=self.model,
            eval_count=stats.get("eval_count", 0),
            prompt_eval_count=stats.get("prompt_eval_count", 0),
            seconds=stats.get("total_duration", 0) / 1e9,
            tool_calls=calls,
        )


def agent_model(chat: OllamaChat) -> ChatOllama:
    """The agent's LangChain model, with the same model, `num_ctx`, `think` and keep-alive as
    `chat` (the plain httpx client): a different `num_ctx` would make Ollama reload the model.
    `reasoning` must be a bool: None leaves `think` out, and qwen3:8b then thinks (~10x
    slower)."""
    return ChatOllama(
        model=chat.model,
        base_url=chat.base_url,
        temperature=chat.temperature,
        num_ctx=chat.num_ctx,
        reasoning=bool(chat.think),
        keep_alive=chat.server.keep_alive if chat.server is not None else None,
        client_kwargs={"timeout": chat.timeout},
        **chat.options,
    )
