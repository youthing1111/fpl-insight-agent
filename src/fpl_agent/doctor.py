"""Environment health checks behind `fpl doctor`."""

import shutil
from dataclasses import dataclass
from enum import StrEnum

import httpx
from sqlalchemy import text

from fpl_agent.config import Settings
from fpl_agent.db.session import get_engine, init_db


class Status(StrEnum):
    OK = "ok"
    WARN = "warn"
    FAIL = "fail"


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: Status
    detail: str


def check_ollama(settings: Settings, client: httpx.Client) -> list[CheckResult]:
    try:
        resp = client.get(f"{settings.ollama_base_url}/api/tags")
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        return [
            CheckResult("ollama", Status.FAIL, f"unreachable at {settings.ollama_base_url}: {exc}")
        ]

    installed = {m["name"] for m in resp.json().get("models", [])}
    results = [
        CheckResult("ollama", Status.OK, f"{len(installed)} models at {settings.ollama_base_url}")
    ]

    def has(model: str) -> bool:
        return model in installed or f"{model}:latest" in installed

    results.append(
        CheckResult("llm model", Status.OK, settings.llm_model)
        if has(settings.llm_model)
        else CheckResult(
            "llm model", Status.FAIL, f"missing; run `ollama pull {settings.llm_model}`"
        )
    )
    results.append(
        CheckResult("embed model", Status.OK, settings.embed_model)
        if has(settings.embed_model)
        else CheckResult(
            "embed model", Status.FAIL, f"missing; run `ollama pull {settings.embed_model}`"
        )
    )
    results.append(
        CheckResult("vision model", Status.OK, settings.vision_model)
        if has(settings.vision_model)
        else CheckResult(
            "vision model",
            Status.WARN,
            f"missing (needed from M6); `ollama pull {settings.vision_model}`",
        )
    )
    return results


def check_fpl_api(settings: Settings, client: httpx.Client) -> CheckResult:
    try:
        resp = client.get(f"{settings.fpl_api_base}/bootstrap-static/")
        resp.raise_for_status()
        data = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        return CheckResult("fpl api", Status.FAIL, f"bootstrap-static failed: {exc}")

    team = next(
        (t for t in data.get("teams", []) if t["short_name"] == settings.default_club), None
    )
    if team is None:
        return CheckResult("fpl api", Status.FAIL, f"club {settings.default_club!r} not in teams")
    squad = sum(1 for p in data.get("elements", []) if p["team"] == team["id"])
    return CheckResult(
        "fpl api", Status.OK, f"{team['name']} (team id {team['id']}, {squad} players)"
    )


def check_db(settings: Settings) -> CheckResult:
    try:
        engine = get_engine(settings.db_path)
        init_db(engine)
        with engine.connect() as conn:
            vec = conn.execute(text("select vec_version()")).scalar()
    except Exception as exc:
        return CheckResult("sqlite", Status.FAIL, f"{exc} (sqlite-vec must load as an extension)")
    return CheckResult("sqlite", Status.OK, f"{settings.db_path}, sqlite-vec {vec}")


def check_langfuse(settings: Settings, client: httpx.Client) -> CheckResult:
    if not settings.langfuse_host:
        return CheckResult("langfuse", Status.WARN, "LANGFUSE_HOST not set; tracing disabled")
    try:
        client.get(f"{settings.langfuse_host}/api/public/health").raise_for_status()
    except httpx.HTTPError as exc:
        return CheckResult(
            "langfuse", Status.WARN, f"unreachable ({exc}); start with `infra/langfuse/up.sh`"
        )
    if not (settings.langfuse_public_key and settings.langfuse_secret_key):
        return CheckResult("langfuse", Status.WARN, "reachable, but API keys not set")
    return CheckResult("langfuse", Status.OK, settings.langfuse_host)


def check_ffmpeg() -> CheckResult:
    if shutil.which("ffmpeg"):
        return CheckResult("ffmpeg", Status.OK, "found")
    return CheckResult("ffmpeg", Status.WARN, "missing (needed from M4); `brew install ffmpeg`")


def run_checks(settings: Settings, client: httpx.Client | None = None) -> list[CheckResult]:
    owns_client = client is None
    client = client or httpx.Client(
        timeout=settings.http_timeout, headers={"User-Agent": settings.user_agent}
    )
    try:
        return [
            *check_ollama(settings, client),
            check_fpl_api(settings, client),
            check_db(settings),
            check_langfuse(settings, client),
            check_ffmpeg(),
        ]
    finally:
        if owns_client:
            client.close()
