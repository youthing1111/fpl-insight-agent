"""OllamaServer lifecycle against a fake `ollama` binary (a shell script that sleeps)."""

import json
import time

import pytest

from fpl_agent import ollama_server
from fpl_agent.ollama_server import OllamaServer, OllamaUnavailable


@pytest.fixture
def fake_ollama(tmp_path, monkeypatch):
    script = tmp_path / "ollama"
    script.write_text("#!/bin/sh\nexec sleep 30\n")
    script.chmod(0o755)
    monkeypatch.setattr(ollama_server.shutil, "which", lambda _: str(script))


def _server(monkeypatch, *, up_before: bool, idle: float = 0.2, **kw) -> OllamaServer:
    server = OllamaServer("http://localhost:11434", idle_seconds=idle, **kw)
    # Up when it was already running, or once we've spawned our own.
    monkeypatch.setattr(server, "is_up", lambda: up_before or server.owned)
    return server


def test_leaves_a_running_server_alone(monkeypatch, fake_ollama):
    server = _server(monkeypatch, up_before=True)
    with server.use():
        pass
    assert not server.owned
    assert server.keep_alive == "1s"  # never 0: that unloads at once


def test_starts_then_stops_after_idle(monkeypatch, fake_ollama):
    server = _server(monkeypatch, up_before=False)
    with server.use():
        proc = server._proc
        assert server.owned
        time.sleep(0.4)  # idle timer isn't armed while a request is running
        assert server.owned
    time.sleep(0.5)
    assert not server.owned
    assert proc.poll() is not None


def test_new_request_cancels_the_idle_stop(monkeypatch, fake_ollama):
    server = _server(monkeypatch, up_before=False, idle=0.3)
    with server.use():
        pass
    time.sleep(0.15)
    with server.use():
        pass
    time.sleep(0.2)  # 0.35s since the first request, 0.2s since the second
    assert server.owned
    server.stop()
    assert not server.owned


def test_autostart_off_raises(monkeypatch, fake_ollama):
    server = _server(monkeypatch, up_before=False, autostart=False)
    with pytest.raises(OllamaUnavailable), server.use():
        pass


def test_missing_binary_raises(monkeypatch):
    monkeypatch.setattr(ollama_server.shutil, "which", lambda _: None)
    server = _server(monkeypatch, up_before=False)
    with pytest.raises(OllamaUnavailable, match="not found"), server.use():
        pass


def test_warm_loads_with_the_chat_num_ctx(monkeypatch):
    """A warm-up with another num_ctx would make Ollama reload the model on the first question."""
    import httpx

    from fpl_agent.llm import OllamaChat

    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"done": True})

    real_client = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw)
    )
    OllamaChat("http://ollama", "qwen3:8b", num_ctx=8192).warm_in_background().join(5)
    assert sent == [("/api/generate", {"model": "qwen3:8b", "options": {"num_ctx": 8192}})]


def test_concurrent_first_calls_start_one_server(monkeypatch, fake_ollama):
    import threading

    server = _server(monkeypatch, up_before=False)
    spawned = []
    real_popen = ollama_server.subprocess.Popen

    def popen(*a, **kw):
        spawned.append(a)
        time.sleep(0.1)  # widen the race window
        return real_popen(*a, **kw)

    monkeypatch.setattr(ollama_server.subprocess, "Popen", popen)

    def use() -> None:
        with server.use():
            pass

    threads = [threading.Thread(target=use) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(spawned) == 1
    server.stop()
