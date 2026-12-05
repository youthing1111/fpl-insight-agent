import time
import uuid
import warnings
from datetime import timedelta
from typing import Annotated

import httpx
import typer
from rich.console import Console
from rich.table import Table
from sqlmodel import Session, col, func, select

from fpl_agent.agent.limits import Budget, LimitReached, Limits
from fpl_agent.agent.loop import Turn, new_toolbox, run_agent
from fpl_agent.config import Settings, get_settings
from fpl_agent.db.models import Player, Source, StatusLabel, Team, utcnow
from fpl_agent.db.session import get_engine, init_db
from fpl_agent.doctor import Status, run_checks
from fpl_agent.fixtures import fetch_fixtures, match_context, schedule, window_start
from fpl_agent.http import PoliteClient
from fpl_agent.ingest import PresserConfig, ingest_club, ingest_clubs, last_run
from fpl_agent.kb.rerank import CrossEncoderReranker
from fpl_agent.kb.store import index_club, index_stats
from fpl_agent.llm import OllamaChat, OllamaEmbedder, agent_model
from fpl_agent.ollama_server import OllamaServer, OllamaUnavailable
from fpl_agent.roster import as_utc, get_team, roster_is_stale, sync_roster
from fpl_agent.status import club_status
from fpl_agent.tracing import chat_turn, langfuse_callbacks
from fpl_agent.ui import ChatStream, sources_view

# urllib3 warns at import when a SOCKS proxy is set in the environment; it's noise in a TUI.
warnings.filterwarnings("ignore", message="SOCKS support")

app = typer.Typer(help="FPL team-news agent (local, free).", no_args_is_help=True)
db_app = typer.Typer(help="Database commands.", no_args_is_help=True)
roster_app = typer.Typer(help="FPL roster (teams/players) commands.", no_args_is_help=True)
app.add_typer(db_app, name="db")
app.add_typer(roster_app, name="roster")
console = Console()

_STYLE = {Status.OK: "green", Status.WARN: "yellow", Status.FAIL: "red"}
_LABEL_STYLE = {
    StatusLabel.OUT: "red",
    StatusLabel.DOUBTFUL: "yellow",
    StatusLabel.AVAILABLE: "green",
}
Club = Annotated[str | None, typer.Argument(help="FPL short name, e.g. CHE. Default from config.")]


def _session(settings: Settings) -> Session:
    engine = get_engine(settings.db_path)
    init_db(engine)
    return Session(engine, expire_on_commit=False)


def _client(settings: Settings) -> PoliteClient:
    return PoliteClient(settings.user_agent, timeout=settings.http_timeout)


@app.command()
def doctor() -> None:
    """Check Ollama, models, FPL API, SQLite, Langfuse and ffmpeg."""
    results = run_checks(get_settings())
    table = Table(show_header=True, header_style="bold")
    for name in ("check", "status", "detail"):
        table.add_column(name)
    for r in results:
        table.add_row(r.name, f"[{_STYLE[r.status]}]{r.status}[/]", r.detail)
    console.print(table)
    if any(r.status is Status.FAIL for r in results):
        raise typer.Exit(code=1)


@db_app.command("init")
def db_init() -> None:
    """Create the SQLite database and tables."""
    settings = get_settings()
    init_db(get_engine(settings.db_path))
    console.print(f"[green]Initialised[/] {settings.db_path}")


@roster_app.command("sync")
def roster_sync() -> None:
    """Load teams, players and FPL status notes from FPL; shirt numbers from club pages."""
    settings = get_settings()
    with _session(settings) as session, _client(settings) as client:
        teams, players = sync_roster(session, client, settings.fpl_api_base)
    console.print(f"[green]Synced[/] {teams} teams, {players} players")


@app.command()
def ingest(
    club: Club = None,
    days: Annotated[
        int | None,
        typer.Option(help="Look-back window in days. Default: since the club's last match."),
    ] = None,
    all_clubs: Annotated[
        bool, typer.Option("--all", help="Every club, fetched in parallel, indexed in turn.")
    ] = False,
    workers: Annotated[int, typer.Option(help="Clubs fetched at once with --all.")] = 4,
) -> None:
    """Discover and fetch a club's news since its last match kicked off (incremental)."""
    settings = get_settings()
    engine = get_engine(settings.db_path)
    init_db(engine)
    with Session(engine, expire_on_commit=False) as session, _client(settings) as client:
        if roster_is_stale(session, timedelta(hours=settings.roster_ttl_hours)):
            teams, players = sync_roster(session, client, settings.fpl_api_base)
            console.print(f"Roster refreshed: {teams} teams, {players} players")
        if all_clubs:
            teams = list(session.exec(select(Team).order_by(Team.short_name)).all())
        else:
            team = get_team(session, (club or settings.default_club).upper())
            if team is None:
                console.print(f"[red]Unknown club[/] {club!r}")
                raise typer.Exit(code=1)
            teams = [team]
        now = utcnow()
        windows = []
        for team in teams:
            if days:
                since, reason = now - timedelta(days=days), f"last {days} days"
            else:
                since, reason = window_start(
                    client, settings.fpl_api_base, team.id, now, settings.lookback_days
                )
            windows.append((team, since))
            console.print(f"[dim]{team.short_name} window: {reason}[/]")
        started = time.monotonic()
        with console.status(f"Ingesting {len(teams)} club(s)..."):
            ingest_clubs(
                engine,
                client,
                windows,
                settings.data_dir / "raw",
                _embedder(settings),
                workers=workers if all_clubs else 1,
                rewrite_similarity=settings.rewrite_similarity,
                rewrite_window=timedelta(hours=settings.rewrite_window_hours),
                on_done=_print_report,
                pressers=lambda team, since: _pressers(settings, client, since),
            )
    console.print(f"[dim]{len(teams)} club(s) in {time.monotonic() - started:.0f}s[/]")


def _pressers(settings: Settings, client: PoliteClient, since) -> PresserConfig | None:
    """M4 settings for one club's ingest; None when `FPL_WHISPER_MODEL` is ""."""
    if not settings.whisper_model:
        return None
    return PresserConfig(
        client,
        since,
        settings.data_dir / "audio",  # temporary: each file is deleted once transcribed
        settings.user_agent,
        settings.whisper_model,
        settings.presser_max_videos,
    )


def _print_report(team: Team, report) -> None:
    steps = " · ".join(f"{k} {v:.0f}s" for k, v in report.timings.items())
    console.print(
        f"{team.name}: discovered {report.discovered} ({report.club_site} from the club site), "
        f"new {report.new}, already stored {report.skipped}, excluded {report.excluded} "
        f"(not first-team: women's/youth/promo), failed {len(report.failed)}"
        + (f", {report.pressers} presser(s) transcribed" if report.pressers else "")
        + (f" [dim]({steps})[/]" if steps else "")
    )
    for pl_title, club_title, score in report.rewrites:
        console.print(
            f"  [dim]dropped PL retelling[/] {pl_title!r} [dim]≈ club's[/] {club_title!r} "
            f"[dim]({score:.3f})[/]"
        )
    for url, err in report.failed:
        console.print(f"  [yellow]failed[/] {url}: {err}")


@app.command()
def status(
    club: Club = None,
    all_players: Annotated[bool, typer.Option("--all", help="Include available players.")] = False,
) -> None:
    """FPL's own availability note per current player (attributed to FPL)."""
    settings = get_settings()
    club = (club or settings.default_club).upper()
    with _session(settings) as session, _client(settings) as client:
        if roster_is_stale(session, timedelta(hours=settings.roster_ttl_hours)):
            sync_roster(session, client, settings.fpl_api_base)
        team = get_team(session, club)
        if team is None:
            console.print(f"[red]Unknown club[/] {club!r}")
            raise typer.Exit(code=1)
        rows = club_status(session, team, include_available=all_players)
        synced = session.exec(select(func.max(Player.updated_at))).one()
    table = Table(show_header=True, header_style="bold", title=f"{team.name} availability")
    for name in ("player", "FPL", "FPL note", "FPL updated", "since"):
        table.add_column(name)
    for r in rows:
        if not r.fpl:
            fpl_label, note, updated, since = "-", "", "-", "-"
        else:
            fpl_label = f"[{_LABEL_STYLE.get(r.fpl.label, 'white')}]{r.fpl.label.name}[/]"
            note = r.fpl.news
            updated = r.fpl.news_added.strftime("%Y-%m-%d") if r.fpl.news_added else "-"
            since = r.fpl.synced_at.strftime("%Y-%m-%d %H:%M")
        table.add_row(r.player.web_name, fpl_label, note, updated, since)
    console.print(table)
    console.print(
        "[dim]FPL columns: fantasy.premierleague.com (FPL editors), not a club quote. "
        f"'since' = first sync showing this note (UTC). Roster synced {synced:%Y-%m-%d %H:%M}.[/]"
    )


@app.command()
def sources(
    club: Club = None,
    limit: Annotated[int, typer.Option(help="Rows to show.")] = 30,
) -> None:
    """List stored sources for a club, newest first."""
    settings = get_settings()
    club = (club or settings.default_club).upper()
    with _session(settings) as session:
        rows = session.exec(
            select(Source)
            .where(Source.club == club)
            .order_by(col(Source.published_at).desc())
            .limit(limit)
        ).all()
    table = Table(show_header=True, header_style="bold")
    for name in ("published", "kind", "chars", "title"):
        table.add_column(name)
    for s in rows:
        chars = f"[red]{s.error}[/]" if s.error else str(len(s.text or ""))
        published = s.published_at.strftime("%Y-%m-%d %H:%M") if s.published_at else "?"
        table.add_row(published, s.kind, chars, s.title or s.url)
    console.print(table)


# --- M2b knowledge base --------------------------------------------------------------


_server: OllamaServer | None = None


def _ollama(settings: Settings) -> OllamaServer:
    """One per process: started on the first LLM call, stopped after idle or at exit."""
    global _server
    if _server is None:
        _server = OllamaServer(
            settings.ollama_base_url,
            idle_seconds=settings.ollama_idle_seconds,
            autostart=settings.ollama_autostart,
            log_path=settings.data_dir / "ollama.log",
        )
    return _server


_rerankers: dict[str, CrossEncoderReranker] = {}


def _reranker(settings: Settings) -> CrossEncoderReranker | None:
    """One per process, so the ONNX model loads once."""
    if not settings.rerank_model:
        return None
    if settings.rerank_model not in _rerankers:
        _rerankers[settings.rerank_model] = CrossEncoderReranker(
            settings.rerank_model, cache_dir=settings.model_cache
        )
    return _rerankers[settings.rerank_model]


def _embedder(settings: Settings) -> OllamaEmbedder:
    return OllamaEmbedder(settings.ollama_base_url, settings.embed_model, server=_ollama(settings))


def _chat(settings: Settings, think: bool | None = None) -> OllamaChat:
    return OllamaChat(
        settings.ollama_base_url,
        settings.llm_model,
        temperature=settings.llm_temperature,
        num_ctx=settings.llm_num_ctx,
        think=settings.llm_think if think is None else think,
        timeout=settings.llm_timeout,
        server=_ollama(settings),
    )


def _ready_team(session: Session, client: PoliteClient, settings: Settings, club: str) -> Team:
    """Roster fresh, club known, index in line with the stored sources."""
    _ready_roster(session, client, settings)
    team = get_team(session, club)
    if team is None:
        console.print(f"[red]Unknown club[/] {club!r}")
        raise typer.Exit(code=1)
    _ready_index(session, settings, [team])
    return team


def _ready_roster(session: Session, client: PoliteClient, settings: Settings) -> None:
    if roster_is_stale(session, timedelta(hours=settings.roster_ttl_hours)):
        with console.status("Refreshing roster from FPL..."):
            sync_roster(session, client, settings.fpl_api_base)


def _ready_index(session: Session, settings: Settings, teams: list[Team]) -> None:
    """Index in line with the stored sources, per club; exits when Ollama can't embed."""
    embedder = _embedder(settings)
    try:
        for team in teams:
            with console.status(f"Indexing {team.name} sources ({settings.embed_model})..."):
                report = index_club(session, team.short_name, embedder)
            if report.indexed or report.removed:
                console.print(
                    f"[dim]{team.short_name} index: +{report.indexed} sources "
                    f"({report.chunks} chunks), -{report.removed} stale[/]"
                )
    except OllamaUnavailable as exc:
        console.print(f"[red]Ollama unavailable:[/] {exc}")
        raise typer.Exit(code=1) from exc
    except httpx.HTTPError as exc:
        console.print(
            f"[red]Embedding failed[/] ({exc}). Is Ollama running and "
            f"`{settings.embed_model}` pulled? (`fpl doctor`)"
        )
        raise typer.Exit(code=1) from exc


Think = Annotated[
    bool | None, typer.Option("--think/--no-think", help="qwen3 thinking mode (slower).")
]


@app.command()
def index(club: Club = None) -> None:
    """Chunk and embed a club's canonical sources into the knowledge base (incremental)."""
    settings = get_settings()
    club = (club or settings.default_club).upper()
    with _session(settings) as session, _client(settings) as client:
        team = _ready_team(session, client, settings, club)
        chunks, n_sources, model = index_stats(session, team.short_name)
    console.print(f"[green]{team.name}[/]: {chunks} chunks from {n_sources} sources ({model})")


def _budget(settings: Settings) -> Budget:
    return Budget(
        Limits(
            question_seconds=settings.agent_question_seconds,
            tool_calls_per_question=settings.agent_tool_calls,
            session_tokens=settings.agent_session_tokens,
        )
    )


def _ask(
    session,
    teams,
    settings,
    question,
    chat,
    budget: Budget,
    history: list[Turn],
    matches: dict | None = None,
    model=None,
    callbacks: list | None = None,
    session_id: str = "",
    schedules: dict | None = None,
    refresher=None,
) -> None:
    out = ChatStream(console)
    try:
        budget.start_question()

        def on_event(_kind: str, _text: str) -> None:
            budget.check_time()  # every streamed token: a slow answer is cut mid-stream

        toolbox = new_toolbox(
            session,
            teams,
            _embedder(settings),
            _reranker(settings),
            settings.rerank_pool,
            k=settings.retrieve_k,
            matches=matches,
            schedules=schedules,
            refresher=refresher,
        )
        with chat_turn(bool(callbacks), session_id, question) as set_output:
            ans = run_agent(
                toolbox,
                question,
                history,
                model if model is not None else agent_model(chat),
                budget,
                on_step=out.line,
                on_phase=out.status,
                on_event=on_event,
                callbacks=callbacks,
                server=chat.server,
                on_text=out.text,
            )
            set_output(ans.text)
        history.append(Turn(ans.question, ans.text, ans.trace))
        out.end_text()
        console.print(sources_view(ans))
    except LimitReached as exc:
        out.end_text()
        console.print(f"[yellow]Limit:[/] {exc}")
        return
    except (httpx.HTTPError, RuntimeError) as exc:
        out.end_text()
        console.print(f"[red]LLM call failed:[/] {exc}")
    finally:
        out.end_text()  # also on Ctrl-C: the next line starts on its own line


def _refresher(session, client, settings):
    """The agent's `ingest` tool: one club, from a day before its last ingest (date-only
    sources are stored at 23:59:59, stored articles are skipped), else since its last match."""

    def refresh(team: Team):
        run = last_run(session, team.short_name)
        if run:
            since = as_utc(run.finished_at) - timedelta(days=1)
        else:
            since, _ = window_start(
                client, settings.fpl_api_base, team.id, utcnow(), settings.lookback_days
            )
        return ingest_club(
            session,
            client,
            team,
            since,
            settings.data_dir / "raw",
            embedder=_embedder(settings),
            rewrite_similarity=settings.rewrite_similarity,
            rewrite_window=timedelta(hours=settings.rewrite_window_hours),
            trigger="agent",
            pressers=_pressers(settings, client, since),
        )

    return refresh


@app.command()
def chat(think: Think = None) -> None:
    """Interactive team-news chat for every club, in the terminal (local qwen3 via Ollama)."""
    import readline  # noqa: F401  (line editing and history for input())

    settings = get_settings()
    with _session(settings) as session, _client(settings) as client:
        _ready_roster(session, client, settings)
        teams = list(session.exec(select(Team).order_by(Team.name)).all())
        _ready_index(session, settings, teams)
        llm = _chat(settings, think)
        budget = _budget(settings)
        llm.warm_in_background()  # load the answer model while the first question is typed
        if reranker := _reranker(settings):
            reranker.warm_in_background()
        history: list[Turn] = []
        # Per club: the last/next match, shown with its excerpts, each tagged before/after
        # the last one.
        fixtures, now = fetch_fixtures(client, settings.fpl_api_base), utcnow()
        names = {t.id: t.name for t in teams}
        matches = {t.id: match_context(fixtures, t.id, now, names) for t in teams}
        schedules = {t.id: schedule(fixtures, t.id, names) for t in teams}
        model = agent_model(llm)
        callbacks, tracing_off = langfuse_callbacks(settings)
        if tracing_off:
            console.print(f"[dim]{tracing_off}[/]")
        session_id = str(uuid.uuid4())  # one Langfuse session per chat
        refresher = _refresher(session, client, settings) if settings.agent_ingest else None
        while True:
            try:
                question = input(
                    "you > "
                ).strip()  # readline owns the prompt: backspace stops at it
            except (EOFError, KeyboardInterrupt):
                console.print()
                break
            if not question:
                continue
            try:
                _ask(
                    session,
                    teams,
                    settings,
                    question,
                    llm,
                    budget,
                    history,
                    matches,
                    model,
                    callbacks,
                    session_id,
                    schedules,
                    refresher,
                )
            except KeyboardInterrupt:
                console.print("[dim]cancelled[/]")
