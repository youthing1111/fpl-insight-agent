"""Start `ollama serve` on demand and stop it after an idle period.

Only a server this process started is ever stopped. When Ollama is already running (the
macOS app, a brew service), it's left alone; `keep_alive` on each request still unloads the
models from memory after the same idle period.
"""

import atexit
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlparse

import httpx


class OllamaUnavailable(RuntimeError):
    pass


class OllamaServer:
    def __init__(
        self,
        base_url: str,
        *,
        idle_seconds: float = 60.0,
        autostart: bool = True,
        log_path: Path | None = None,
        start_timeout: float = 30.0,
    ) -> None:
        self.base_url = base_url
        self.idle_seconds = idle_seconds
        self.autostart = autostart
        self.log_path = log_path
        self.start_timeout = start_timeout
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._start_lock = threading.Lock()
        self._active = 0
        self._timer: threading.Timer | None = None
        atexit.register(self.stop)

    @property
    def keep_alive(self) -> str:
        """Sent with every request: Ollama unloads the model after this much idle time."""
        return f"{max(1, round(self.idle_seconds))}s"  # 0 would unload at once

    @property
    def owned(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def is_up(self) -> bool:
        try:
            return httpx.get(f"{self.base_url}/api/version", timeout=1.0).status_code == 200
        except httpx.HTTPError:
            return False

    @contextmanager
    def use(self) -> Iterator[None]:
        """Wrap each Ollama request: start the server if needed, hold off the idle stop
        while the request runs, re-arm it after."""
        with self._lock:
            self._cancel_timer()
            self._active += 1
        try:
            self.ensure()
            yield
        finally:
            with self._lock:
                self._active -= 1
                if self._active == 0 and self.owned:
                    self._timer = threading.Timer(self.idle_seconds, self._idle_stop)
                    self._timer.daemon = True
                    self._timer.start()

    def ensure(self) -> None:
        # One start at a time: the chat's background warm-up and the first question both
        # land here, and a second `ollama serve` fails to bind the port.
        with self._start_lock:
            self._ensure()

    def _ensure(self) -> None:
        if self.is_up():
            return
        if not self.autostart:
            raise OllamaUnavailable(f"Ollama is not running at {self.base_url} (`ollama serve`)")
        binary = shutil.which("ollama")
        if binary is None:
            raise OllamaUnavailable("`ollama` not found on PATH; install it from ollama.com")
        url = urlparse(self.base_url)
        env = {**os.environ, "OLLAMA_HOST": f"{url.hostname}:{url.port or 11434}"}
        log = subprocess.DEVNULL
        if self.log_path is not None:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            log = self.log_path.open("ab")
        # New session: Ctrl-C in the chat cancels an answer, it doesn't kill the server.
        self._proc = subprocess.Popen(
            [binary, "serve"], env=env, stdout=log, stderr=log, start_new_session=True
        )
        deadline = time.monotonic() + self.start_timeout
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                self._proc = None
                if self.is_up():  # another process started it first: use that one
                    return
                raise OllamaUnavailable(f"`ollama serve` exited early; see {self.log_path}")
            if self.is_up():
                return
            time.sleep(0.2)
        self.stop()
        raise OllamaUnavailable(f"`ollama serve` not ready after {self.start_timeout:.0f}s")

    def _idle_stop(self) -> None:
        with self._lock:
            if self._active == 0:
                self._stop_proc()

    def stop(self) -> None:
        with self._lock:
            self._cancel_timer()
            self._stop_proc()

    def _cancel_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _stop_proc(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None or proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
