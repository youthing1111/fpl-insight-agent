# fpl-insight-agent

A local, **zero-cost** agent that reads Premier League press conferences, official
club/league news and training-session photos, and turns them into **cited team news** for
Fantasy Premier League: who is available, doubtful or out, and why, with a quote and a link.

Everything runs on a laptop: local LLMs via Ollama, local speech-to-text, SQLite, and
self-hosted Langfuse for tracing. No paid APIs, no API keys.

> **Status:** early development. M0–M3 work: ingestion from the PL feed and each club's own
> site (all 20 clubs), men's-first-team filters, dedup (including PL retellings of club
> articles), FPL status notes, hybrid RAG with a reranker and checked quotes, a terminal chat and
> M5 agent chat with on-demand ingestion, M4 press-conference transcripts and M6
> training-photo captions are in (v0.1.0 POC). See
> [Roadmap](#roadmap).

## What it does

```
$ fpl ingest CHE
Window: since last match kickoff 2026-11-21 15:00 UTC
Chelsea: discovered 16 (7 from the club site), new 9, already stored 3, excluded 4 (not
first-team: women's/youth/promo), failed 0
  dropped PL retelling 'Player of the Month: …' ≈ club's '… wins Player of the Month' (0.871)

$ fpl status CHE
Caicedo   DOUBTFUL   Back injury - 75% chance of playing   (FPL's note, attributed)
...
```

Ask in a terminal chat session (`fpl chat`). The agent searches the club's news (each tool
call is shown) and a local model writes a normal answer with its sources listed at the end;
quoted words are checked against the sources in code (a real run, shortened):

```
$ fpl chat
you > Is Reece James fit?
  → retrieve(query='Reece James fit') · 6 excerpts, 6 new · 1.2s
Reece James is not fit and remains out for the match against Leeds United. He is still
recovering from a minor knee surgery and needs some weeks before he can return [5].

Sources
  [5] Xabi Alonso confirms Chelsea team news for Leeds · 20 Nov 2026
qwen3:8b · 16.2s · 2351 in / 37 out tokens · session 5.4k/200k tokens

```

## Architecture

```
`fpl chat`     (Rich terminal UI, streamed)
        │
        ▼
agent (M5): LangChain create_agent on qwen3:8b
        ├─ retrieve: hybrid search (BM25 + vector + recency, RRF) → cross-encoder rerank
        ├─ query_db: roster and FPL status notes (fixed queries, read-only)
        └─ no tool called → out of scope: its own reply, shown with no sources
        ▼
cited answer: qwen3:8b over the excerpts (tagged before/after the last match), a normal
        prose answer with [n] sources listed at the end; quoted words checked in code

Ingest (fpl ingest; on-demand from the agent is planned)
        ├─ news   (PL content API + club RSS / news sitemap → club page → men's-first-team
        │          filter → dedup → index → drop PL retellings of club articles)
        ├─ video  (PL-hosted club presser → audio → Whisper, M4)
        ├─ images (training gallery → photo captions, M6)
        └─ chunk → embed (sqlite-vec + FTS5)
```

Status labels: `available` · `doubtful` · `out` · `unknown`. A training photo alone never
sets a status.

Details: [docs/architecture.md](docs/architecture.md).

## Stack

| Concern | Choice |
|---|---|
| Agent | LangChain `create_agent` + `ChatOllama`, limits as middleware (ADR 0014) |
| LLM / vision | `qwen3:8b` (thinking off), `qwen2.5vl:7b` via Ollama (native, Metal) |
| Speech-to-text | mlx-whisper (Apple Silicon), from M4 |
| Text extraction | trafilatura |
| Storage | SQLite + SQLModel |
| Retrieval | sqlite-vec + FTS5 in the same SQLite file, `qwen3-embedding:0.6b`; reranker `ms-marco-MiniLM-L-12-v2` (fastembed, ONNX on CPU, ADR 0010) |
| Terminal UI | Rich (live streaming status, panels, tables) |
| Tracing | Langfuse, self-hosted in Docker (optional; traces the agent's LangChain calls) |
| Roster | FPL `bootstrap-static` (names, ids, FPL status notes; no stats), club squad pages (shirt numbers) |
| Tooling | uv, ruff, pytest, respx, GitHub Actions |

## Quickstart (macOS, Apple Silicon)

Requires about 8 GB of free RAM (answer model + embedding model). `fpl ingest` also needs
Ollama (it embeds the new sources to find PL retellings). You don't need to start
Ollama yourself: the app runs `ollama serve` when needed and stops it after 15 minutes idle.
The first chat downloads the reranker (~130 MB) into `data/models/`.

One command sets up a new machine and starts everything (re-run it each session; finished
steps are skipped). It needs Homebrew, installs the missing tools (uv, ollama, ffmpeg),
syncs deps, creates `.env` and the database, pulls the models from `.env`, starts Langfuse
on Colima (Homebrew's `colima`, `docker`, `docker-compose`; Docker Desktop is never used),
writes the Langfuse keys into `.env`, activates the venv and runs `fpl doctor`. Langfuse and
Colima stop by themselves after `FPL_LANGFUSE_IDLE_SECONDS` (default 900) with no `fpl`
command running, like Ollama does:

```bash
. ./activate.sh              # source it: it activates the venv in your shell
fpl ingest CHE               # Chelsea news since their last match
fpl sources CHE              # inspect what was stored
fpl chat CHE                 # ask questions in the terminal
```

To stop everything at the end of a session:

```bash
./down.sh                    # fpl processes, idle watcher, Langfuse, Colima and Ollama
```

It also shuts down Ollama: it quits Ollama.app (which would otherwise restart the server)
and stops every `ollama serve` and runner, including ones the app didn't start. Whatever
isn't running is skipped; it exits 1 and lists anything still running.

Manual setup, without Langfuse:

```bash
brew install uv ollama ffmpeg
ollama pull qwen3:8b qwen3-embedding:0.6b   # mlx-whisper downloads its model on first use
uv sync
cp .env.example .env
uv run fpl doctor            # verify the environment
uv run fpl ingest CHE        # Chelsea news since their last match
uv run fpl sources CHE       # inspect what was stored
uv run fpl chat CHE          # ask questions in the terminal
```

Optional tracing (`activate.sh` does the first line for you):

```bash
infra/langfuse/up.sh         # first run prints the keys to paste into .env
DOCKER_HOST=unix://$HOME/.colima/default/docker.sock infra/langfuse/down.sh  # -v deletes data
colima stop
```

## Commands

| Command | Does |
|---|---|
| `fpl doctor` | Checks Ollama, models, FPL API, SQLite, Langfuse, ffmpeg |
| `fpl db init` | Creates the SQLite database |
| `fpl roster sync` | Loads teams, players and FPL status notes from FPL, shirt numbers from club squad pages (also runs automatically when older than `FPL_ROSTER_TTL_HOURS`) |
| `fpl ingest [CLUB] [--days N] [--all] [--workers 4]` | Fetches a club's news (PL feed + club site) since its last match, or the past N days (incremental); transcribes new PL-hosted press conferences (M4) and adds training-photo captions (M6); then indexes it and drops PL retellings of club articles (ADR 0016). `--all`: every club, fetched in parallel |
| `fpl status [CLUB] [--all]` | FPL's own availability note per current player (attributed to FPL) |
| `fpl sources [CLUB] [--limit N]` | Lists stored sources, newest first |
| `fpl index [CLUB]` | Chunks and embeds canonical sources into the knowledge base (incremental; `chat` runs it first) |
| `fpl chat [CLUB] [--think]` | Agent chat with follow-ups (Ctrl-D to quit). Limits: 90 s and 6 tool calls per question, 200k tokens per session |

`CLUB` is the FPL short name (`CHE`, `ARS`, `LIV`, …); the default comes from `FPL_DEFAULT_CLUB`.

## Configuration

All settings are environment variables (or `.env`); see [.env.example](.env.example).
App settings use the `FPL_` prefix; Langfuse uses its standard `LANGFUSE_*` names.

## Documentation

| Doc | Contents |
|---|---|
| [docs/architecture.md](docs/architecture.md) | Components, data flow, data model, design rules |
| [docs/data-sources.md](docs/data-sources.md) | Endpoints, API quirks, scraping policy |
| [docs/evaluation.md](docs/evaluation.md) | How retrieval and answer accuracy are checked |
| [docs/adr/](docs/adr/) | Architecture decision records |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Dev setup, conventions, testing rules |
| [CHANGELOG.md](CHANGELOG.md) | Release notes |

## Roadmap

- [x] **M0** Scaffold, config, schema, `fpl doctor`, CI
- [x] **M1** News ingestion: PL content API (all clubs) + club article pages; club RSS and
  news sitemaps for 19 clubs, PL retellings dropped (ADR 0016)
- [x] **M2** Relevance filters (women's, youth, promo), dedup, FPL status notes
- [x] **M2b** Knowledge base: hybrid RAG (sqlite-vec + FTS5) over article chunks, cited
  answers with a quote check, golden tests, terminal chat (ADR 0007: no structured
  extraction). Still open: FPL rules/glossary layer, retrieval recall@k eval
- [x] **M3** Cited per-club report (`fpl brief`; removed in 0.1.0, the chat covers it)
- [x] **M4** Press-conference video → transcript with timestamps (POC: PL-hosted club
  pressers, audio only, mlx-whisper)
- [x] **M5** Conversational agent: one tool-calling agent over the knowledge base
  (`retrieve`, `query_db`, `ingest`) that writes the cited answer itself, follow-ups with
  tool calls kept in history, FPL notes with every search, limits (ADR 0011, 0013, 0014),
  on-demand ingestion after press-conference days, a 30-question chat eval set
  ([2026-12-01](docs/evaluation-2026-12-01.md), [2026-12-05](docs/evaluation-2026-12-05.md)).
  Open: long-chat follow-ups, faster answers
- [x] **M6** Training images (POC: published photo captions; vision model not yet verified)
- [ ] **M7** More clubs, evals, demo

## Responsible use

A personal, non-commercial research project. The scrapers respect `robots.txt`, identify
themselves with a User-Agent, rate-limit requests (one per second per host) and cache
responses. Scraped content stays in `data/` and is never committed or redistributed. Output
is a short summary that cites the original source. See [docs/data-sources.md](docs/data-sources.md).

Not affiliated with the Premier League, Fantasy Premier League or any club.
