# CLAUDE.md

Guidance for AI coding assistants working in this repo.

## Hard constraints

- **$0 budget.** Only free/OSS, local tools. Never add paid APIs, hosted LLMs or paid
  services. LLMs run via Ollama.
- **Sources:** premierleague.com (content API, FPL API at fantasy.premierleague.com) and
  official club websites only (club RSS/sitemaps for discovery, ADR 0016; never the
  `*.cms.admin.*` APIs, robots 403). No YouTube, no social media.
- **Never commit scraped content.** Test fixtures are synthetic.
- **Store men's first-team content only** (owner decision): no women's, youth/academy or
  promotional (giveaway) items. Rules in `filters.py`. Nothing of an excluded page is kept,
  not even a record (owner decision), so the rules simply re-run on every ingest.
- Ollama and the app run natively on macOS (Metal). Docker is only for `infra/` (ADR 0003).

## Commands

```bash
. ./activate.sh                        # new machine / new session: setup, Langfuse, venv
uv run pytest                          # offline tests
uv run ruff format && uv run ruff check --fix
uv run fpl doctor                      # environment check
uv run fpl ingest CHE
uv run fpl ingest --all                # every club, fetched in parallel; pressers transcribed
uv run fpl chat                        # agent chat, cited answers (indexes first)
uv run pytest -m llm                   # golden tests against local Ollama
./down.sh                              # stop all: fpl, Langfuse, Colima, Ollama (incl. Ollama.app)
```

## Where things are

- Architecture and data model: `docs/architecture.md`
- API quirks: `docs/data-sources.md`. Read it before touching `sources/`.
- Decisions: `docs/adr/`
- Conventions and testing rules: `CONTRIBUTING.md`

## Owner preferences

- Be concise, skip basics, explain trade-offs.
- This is a public repo.
- Insight scope: team news and injuries for all players, not one user's squad. Use labels,
  not probabilities. Always cite the source. Accuracy is checked by hand for now.
- Interfaces: CLI and conversational chat. Email is deferred.
- Commit only when asked.

## Current status (update when a milestone finishes)

- **v0.1.0 POC (2026-12-05)**: M0–M6 at POC scope. Full explanation of every component and
  decision: `docs/project-guide.md`. 130 offline tests + 3 golden `llm` tests (2 pass on the
  agent path). **Not committed yet.** Release = commits + tag v0.1.0 + GitHub release + eval
  report; blocked on a GitHub remote (`gh` not installed) and the owner's commit-split choice.
- **`fpl brief` removed** (owner decision, 2026-12-05).
- **M4 (POC):** PL-hosted club pressers only (content API video feed, tag
  `video-source:turnstile`), audio-only HLS via ffmpeg (robots + master playlist through
  PoliteClient), mlx-whisper large-v3-turbo, `[mm:ss]` paragraphs, `PRESSER_VIDEO` source;
  audio deleted (owner decision). ≤ 2 per club per ingest, serial phase.
- **M6 (POC):** published photo captions only (figcaptions; agency file names from the
  page's `og:image`), appended as `Photo:` lines to `TRAINING_GALLERY` text; shop images
  excluded. Vision off: photos mostly load client-side, qwen2.5vl's shirt numbers unverified.
- **Ingest:** `fpl ingest --all` (threads per club, PoliteClient thread-safe, then serial
  pressers/index), `ingest_run` table. **Agent `ingest` tool** (owner rule): allowed once per
  question when a press-conference day (UK day before a PL match) has fully ended since the
  club's last ingest; `retrieve` states it; mandatory prompt rule 2; time not counted in the
  90 s limit; never offered in evals.
- **No structured extraction** (ADR 0007, owner decision): no `player_signal`, no per-article
  LLM pass. Every question is answered by RAG over the sources, with FPL notes as context.
- **Answer model `qwen3:8b`, thinking off, for everything** (ADR 0009, owner decision).
  `qwen3:4b-instruct` was tried (ADR 0008) and mislabelled long-term injuries as
  `doubtful`.
- `think` is always sent to Ollama: omitted means a hybrid model thinks (~10x slower).
  qwen3's Ollama template then appends " /no_think" to the newest user message only, so
  history questions get it added in code (`loop.think_switch`), or the prompt cache breaks
  at the first earlier question (seen: 1,619 tokens re-read, +9 s per follow-up).
- Open from M2b: FPL rules/glossary layer (check robots.txt and rendering first), a per-quote check that the quote names or follows the player.
- **M5 in progress (ADR 0011, 0013, 0014):** `agent/` = LangChain `create_agent` (`loop.py`, ADR 0014;
  no multi-agent) whose final reply IS the answer (no separate answer call), tools
  `retrieve` / `query_db` (`tools.py`), limits (`limits.py`) applied in the `_Limits`
  middleware. Reranker (ADR 0010). Langfuse traces the agent when `LANGFUSE_*` is set. `retrieve` returns
  full chunks + FPL's status for the `player` argument (always, even with no excerpt) and
  players the query names, else FPL's not-fully-available list for the club; never everyone
  the excerpts name (overflowed the cap). Excerpts and FPL notes have separate caps (12 each).
  Excerpts before an earlier PL match are tagged with it (`fixtures.schedule`). First names
  are partial name keys (all numbered [n], citable). `retrieve` needs a `query` (owner decision,
  2026-12-01): required in the schema and enforced in code (ToolError), since Ollama doesn't
  enforce schemas; no newest-articles mode. The prompt names the last and next Premier
  League match (`fixtures.match_note`); other competitions aren't the next match. Date-only
  sources (stored 23:59:59) on the match day are "before or after unknown". `fpl ask` removed;
  `langchain`/`langchain-ollama` back (owner decision, ADR 0014). Owner decisions: no output templates or examples in the agent prompt; out-of-scope = the model replies
  without tools, in its own words; mandatory prompt rule "retrieve before query_db"; **no
  forced retrieval in code** and no code check/flag on replies that used no tools; `k` is
  config (`FPL_RETRIEVE_K`), not a tool argument; chat answers are normal prose, "clear and
  concise" (no sentence limit), at least one verbatim quote with [n], sources listed at the
  end, in the question's language; chat output is plain append-only streaming (no live view or redraw; owner decision): one dim line per status change (thinking/researching/answering), warnings (tool steps not shown), then the reply streamed raw, quotes checked span by span as it streams (`kb.answer.QuoteStream`, same result as `check_quotes`), sources printed after; no
  banner, slash commands or footer in chat; thinking off (thinking
  on one call was tried and rejected).
  History: last 10 turns as messages WITH tool calls and results (old turns as a context
  block or Q&A only both let follow-ups skip the search); oldest whole turns dropped to fit
  `num_ctx` − 512. Still open: once turns are dropped
  in long chats, follow-ups answer from old tool results without searching.
- **Chat eval set** (`evals/chat_questions.json`, `uv run python evals/run_chat_eval.py
  [--only A1,D1]`, outputs in `data/evals/<date>/`, graded by hand). 2026-12-01 run:
  `docs/evaluation-2026-12-01.md`: run 1 9 ✅ / 12 ⚠️ / 9 ❌, run 2 (after its fixes) 18 ✅ /
  12 ⚠️ / 0 ❌. 2026-12-05 (`docs/evaluation-2026-12-05.md`): its six recommendations
  applied (language named in code, unmarked copies verified, a player's post-match excerpts
  first, roster facts may start with `query_db`, shared-surname hint, other clubs' players
  tagged). Then (runs 5-7, targeted): own-club-only lists, match-for-timing rule,
  status word first, follow-up note, partial-name hint; final full run stopped at 14/30.
- **Retrieval eval** (`evals/retrieval_labels.json`: 30 queries, articles labelled by hand by URL
  on the 2026-12-06 database; `uv run python evals/run_retrieval_eval.py [--only P1]`):
  precision / recall / MRR at k for the agent's `retrieve` and search ablations. 2026-12-06:
  `retrieve` 0.64 / 0.84 / 0.84, then 0.67 / 0.93 / 0.88 after one-excerpt-per-article, the
  manutd.com extractor, Porter stemming and the recent-player-excerpt gate (CHANGELOG lists
  what was tried and dropped). Articles ingested later are unlabelled (count as not relevant).
- **Golden tests** (`tests/test_golden.py`) run the agent (`run_agent`); 2 of 3 pass
  (2026-12-05); `negation-not-yet-fit` fails: the reply quotes but gives no status word. All-clubs evaluation: `docs/evaluation-2026-11-25.md`.
- **Speed** (16 GB M2, warm): ~18–20 s first question, ~31 s follow-up, ~43 s when a turn is
  dropped (prompt cache prefix changes). `fpl ingest --all`: 20 clubs in 69-208 s; a
  presser transcript ~2 min.
- **Club-site discovery done (ADR 0016):** RSS / news sitemaps for every club but BHA
  (`sources/club_sites.py`), merged with the PL feed by `dedup.normalize_url`. Ingest now
  indexes the club and drops PL retellings of club articles (`dedup.find_pl_rewrites`,
  cosine >= 0.82 within 48 h), so `fpl ingest` needs Ollama. RSS clubs keep only the newest
  20 items: ingest every couple of days.
- **No safety guardrail** (owner decision, 2026-11-29): `guards.py` and its per-message
  LLM call are removed; every message goes straight to the agent.
- Seen in M1: the week of 2026-11-19 was an international break, and most Chelsea items
  were Women's, ticketing or internationals content, with no men's press conference yet.

## Rules of thumb

- All HTTP goes through `fpl_agent.http.PoliteClient`.
- All config comes from `fpl_agent.config.Settings`.
- Every answer must cite `Source` rows and verbatim quotes, checked in code
  (`kb.answer.quote_in_source`). Chat answers are a normal prose answer shown as written,
  sources cited as [n] and listed at the end (owner decision). `kb.answer.check_quotes`
  checks quoted spans silently: a span not word for word in a source loses its quote marks;
  chat and `answer_question` show the reply even with no verified quote (owner decision,
  ADR 0015); no fixed "no sources" / "withheld" texts (owner decision). Labels are not
  parsed or checked in chat. A sentence of 6+ words right before `[n]`, word for word in
  source n, gains quote marks (unmarked copies, 2026-12-05); `QuoteStream` holds text until
  its `[n]` or line end.
- The KB is derived: `index_club` re-syncs it from canonical sources. Delete a source's
  chunks (`kb.store.delete_chunks`) before deleting the source.
- LLM calls go through `fpl_agent.llm`: plain httpx for embeddings and `kb.answer.answer_question`;
  the agent's `ChatOllama` only via `llm.agent_model` (same settings as the httpx client, `reasoning`
  always a bool). Prompts in `kb/prompts.py` (including the agent's tool descriptions). The app starts Ollama itself
  (`ollama_server.py`); never stop a server it didn't start.
- Same model + same `num_ctx` for every qwen3:8b call: a different
  `num_ctx` makes Ollama reload the model (~2–30 s).
- Match names against `roster.current_players(team)`, never a raw `Player` query: it drops
  players FPL marks as left or on loan (`status = u`), who stay listed under their old club.
- FPL's status notes live in `fpl_status` (ADR 0006): always attributed to FPL, never
  presented as a club quote. The current row is `expires_at IS NULL`; it's set only when a
  sync finds a different note.
- A roster sync also writes `fpl_status` changes and shirt numbers from club squad pages
  (`sources/club_squads.py`); FPL's own `squad_number` is always null.
- No migrations yet: after a schema change, delete `data/fpl.db` and re-ingest.
- Enums are stored by name in SQLite (e.g. `TRAINING_GALLERY`).
- Update `CHANGELOG.md` (Unreleased) and the README roadmap when finishing a milestone.
