"""A polite HTTP client: robots.txt aware, per-host rate limited, retries transient errors."""

import threading
import time
from collections.abc import Callable
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

RETRY_STATUSES = {429, 500, 502, 503, 504}


class RobotsDisallowed(Exception):
    pass


class PoliteClient:
    def __init__(
        self,
        user_agent: str,
        timeout: float = 20.0,
        min_interval_s: float = 1.0,
        max_retries: int = 3,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._client = httpx.Client(
            headers={"User-Agent": user_agent},
            timeout=timeout,
            follow_redirects=True,
            transport=transport,
        )
        self._ua = user_agent
        self._min_interval = min_interval_s
        self._max_retries = max_retries
        self._sleep = sleep
        self._last_hit: dict[str, float] = {}
        self._robots: dict[str, RobotFileParser] = {}
        # Shared by `fpl ingest --all`'s threads: one host's limit holds across all of them.
        self._lock = threading.Lock()
        self._robots_lock = threading.Lock()

    def __enter__(self) -> "PoliteClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def get(self, url: str, **kwargs) -> httpx.Response:
        if not self.allowed(url):
            raise RobotsDisallowed(url)
        for attempt in range(self._max_retries + 1):
            self._throttle(url)
            try:
                resp = self._client.get(url, **kwargs)
            except httpx.TransportError:
                if attempt == self._max_retries:
                    raise
            else:
                if resp.status_code not in RETRY_STATUSES or attempt == self._max_retries:
                    resp.raise_for_status()
                    return resp
            self._sleep(2**attempt)
        raise AssertionError("unreachable")

    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        with self._robots_lock:  # one robots.txt fetch per origin, whichever thread asks first
            return self._robots_for(origin).can_fetch(self._ua, url)

    def _robots_for(self, origin: str) -> RobotFileParser:
        parser = self._robots.get(origin)
        if parser is None:
            parser = RobotFileParser()
            try:
                self._throttle(origin)
                resp = self._client.get(f"{origin}/robots.txt")
                if resp.status_code in (401, 403):
                    parser.disallow_all = True
                elif resp.status_code >= 400:
                    parser.allow_all = True
                else:
                    parser.parse(resp.text.splitlines())
            except httpx.HTTPError:
                parser.allow_all = True  # robots unreachable: treat as no restrictions
            self._robots[origin] = parser
        return parser

    def _throttle(self, url: str) -> None:
        """Reserve the host's next slot under the lock, then wait outside it, so threads
        fetching other hosts never queue behind this one."""
        host = urlsplit(url).netloc
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._last_hit.get(host, -1e9) + self._min_interval)
            self._last_hit[host] = slot
        if slot > now:
            self._sleep(slot - now)
