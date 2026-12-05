"""Offline stand-ins for Ollama: a deterministic bag-of-words embedder and a scripted chat."""

import hashlib
import json
import math
import re

from fpl_agent.llm import ChatResult

DIM = 64


class FakeEmbedder:
    model = "fake-embed"

    def __init__(self) -> None:
        self.calls = 0

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        out = []
        for t in texts:
            v = [0.0] * DIM
            for w in re.findall(r"\w+", t.lower()):
                v[int(hashlib.md5(w.encode()).hexdigest(), 16) % DIM] += 1.0
            norm = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append([x / norm for x in v])
        return out


def as_text(reply: dict) -> str:
    """A reply dict written the way CHAT_FORMAT asks: quote lines, label lines, answer."""
    lines = [f'"{c["quote"]}" [{c["source"]}]' for c in reply.get("citations", [])]
    lines += [f"{p['player']}: {p['label']}" for p in reply.get("players", [])]
    return "\n".join([*lines, reply.get("answer", "")]).strip()


class FakeChat:
    model = "fake-llm"
    think = False

    def __init__(self, reply: dict) -> None:
        self.reply = reply
        self.messages: list[dict] = []

    def complete(self, messages, schema=None, on_event=None, tools=None) -> ChatResult:
        self.messages = messages
        # Brief calls pass a JSON schema; chat answers are plain text (CHAT_FORMAT).
        content = json.dumps(self.reply) if schema else as_text(self.reply)
        if on_event:
            on_event("content", content)
        return ChatResult(content=content, thinking="", model=self.model)


class FakeReranker:
    """Scores a passage by how many of the given keywords it contains."""

    model = "fake-rerank"

    def __init__(self, keywords: list[str]) -> None:
        self.keywords = [k.lower() for k in keywords]
        self.seen: list[str] = []

    def score(self, query: str, passages: list[str]) -> list[float]:
        self.seen = passages
        return [float(sum(k in p.lower() for k in self.keywords)) for p in passages]
