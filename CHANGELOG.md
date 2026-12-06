# Changelog

All notable changes to this project are documented here.
Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versioning:
[SemVer](https://semver.org/) (0.x while the schema is unstable).

## [Unreleased]

### Added

- **Retrieval eval** (`evals/run_retrieval_eval.py`, `evals/retrieval_labels.json`): 30
  hand-labelled queries (22 player, 8 club-wide; 3 with no relevant article), precision,
  recall and MRR at k for the agent's `retrieve` path and search ablations.
- **Press-conference transcripts (M4)** (`sources/pl_video.py`): PL-hosted club pressers
  (content API video feed, tag `video-source:turnstile`, >= 3 min) → audio-only HLS
  rendition via ffmpeg → `mlx-whisper` large-v3-turbo → `[mm:ss]`-stamped transcript stored
  as a `PRESSER_VIDEO` source; the audio is deleted (owner decision). At most
  `FPL_PRESSER_MAX_VIDEOS` (2) per club per ingest, in the serial phase. `FPL_WHISPER_MODEL=""`
  turns it off. Measured: a 16.5 min Coventry presser in 127 s (download + transcription).
- **Training-photo captions (M6, POC scope)** (`sources/photos.py`): training galleries are
  recognised by title/URL and stored as `TRAINING_GALLERY`; figure captions and
  photo-agency file names that read as captions are appended as `Photo: ...` lines; stored
  galleries are enriched from cached HTML. Vision (`qwen2.5vl:7b`) is not used: most gallery
  photos load client-side and its shirt-number reading couldn't be verified.
- **Agent-triggered ingest** (`ingest` tool, `FPL_AGENT_INGEST`): `retrieve` says when a
  club's news was last fetched and whether a press-conference day (the UK day before a PL
  match) has ended since; the agent may then ingest that club once per question (owner
  rule). Its time is taken off the 90 s question limit. Not offered in evals.
- **`fpl ingest --all`**: clubs fetched in parallel threads (`--workers`, default 4; one
  rate limit per host across threads), then transcribed/indexed one at a time; per-step
  timings printed. 20 clubs in 208 s (one presser transcribed). `PoliteClient` is
  thread-safe; SQLite waits up to 60 s for the write lock.
- **`ingest_run` table**: one row per finished ingest (CLI or agent), so "checked, nothing
  new" is distinguishable from "never checked".
- **Project guide** (`docs/project-guide.md`): every component and decision explained.
- **Prompt fixes after the 2026-12-05 eval**: a club's list holds only its own players; a
  match named only for timing isn't a club to search; status word in the first sentence; a
  follow-up note to call retrieve; the shared-name hint also covers several partial matches.
- **Eval 2026-12-01 recommendations** (results: [docs/evaluation-2026-12-05.md](docs/evaluation-2026-12-05.md); release candidate 19 ✅ / 10 ⚠️ / 1 ❌, quick grade):
  - **Reply language named in code** (`agent/language.py`, `lingua-language-detector`,
    offline): player and club names removed, then a language other than English detected
    at >= 0.6 confidence replaces the generic note with "[Reply in Spanish, ...]".
  - **Unmarked copies verified** (`kb.answer._mark_copies`): a sentence or clause of 6+
    words right before `[n]`, word for word in source n, gains quote marks and counts as a
    verified quote. `QuoteStream` now holds text until its `[n]` or line end, so the reply
    streams sentence by sentence.
  - **A player's excerpts since the last match first** (`Toolbox._search`): the rest of k
    from the full search.
  - **Roster facts may start with `query_db`** (prompt rule 1 exception): shirt numbers and
    the squad; fitness and news still start with `retrieve`.
  - **Golden tests run the agent** (`run_agent`), not the old `answer_question` path.
  - **Shared surnames:** the names note asks the model to ask the user which player, unless
    the conversation settles it.
  - **Other clubs' players tagged** on an excerpt ("Also names other clubs' players:
    Semenyo (Man City): their news is not Arsenal's."): previews list the opponent's injuries.

- **Chat evaluation set** (`evals/chat_questions.json`, `evals/run_chat_eval.py`): 30
  questions in 27 chats across player status, names, club-wide questions, thin-data clubs,
  two clubs, follow-ups, another competition, a non-English question and out of scope, run as `fpl chat`
  runs them; outputs to `data/evals/<date>/` (local).
  [docs/evaluation-2026-12-01.md](docs/evaluation-2026-12-01.md): 9 ✅ / 12 ⚠️ / 9 ❌, then
  18 ✅ / 12 ⚠️ / 0 ❌ after the fixes below.
- **FPL notes that fit the question** (`retrieve`): the `player` argument's note always, even
  with no excerpt (Mazraoui and Maguire had been "not reported"), then players the query
  names; a query naming none gets FPL's list of the club's players not fully available
  (Maguire's suspension had been missed). Staff are never on it ("Xabi Alonso" got a player
  status before). An intermediate version took every player the excerpts named and
  overflowed the evidence cap in 14 of 29 eval answers. FPL notes now have their own cap
  (12), so they never crowd out a second club's excerpts.
- **Excerpts tagged with the match they were written before** when that's an earlier match
  ("before Newcastle v Arsenal on 2026-11-21, an earlier match"; `fixtures.schedule`).
- **First names find players** ("Bruno" → Bruno G., Arsenal, and B.Fernandes, Man Utd): a
  first name alone had matched only a player whose `web_name` starts with it.
- **Agent prompt rules:** shirt numbers and roster facts only from `query_db`; women's,
  youth and academy questions are out of scope; copied words go in double quotes, never
  bold; every question ends with "[Reply in the language of the message above.]"
  (`LANGUAGE_NOTE`). The last two had no measurable effect in the eval.
- **Plain streaming chat.** `fpl chat` no longer redraws a live view (a reply taller than the terminal left copies behind): status lines, tool steps, then the reply streamed as it arrives. `kb.answer.QuoteStream` checks each quoted span while streaming (held until it and its `[n]` are complete), with the same result as `check_quotes`.
- **Langfuse: one `chat turn` trace per message**, input = the question, output = the answer, grouped by a session id per `fpl chat` run.
- **Club-website discovery (ADR 0016).** Every club except BHA is also read from its own
  site (`sources/club_sites.py`): full-text RSS for the nine clubs whose pages render in the
  browser (AVL, BOU, COV, EVE, FUL, HUL, IPS, NFO, SUN), links-only RSS (BRE, CRY) or a news
  sitemap (ARS, CHE, LEE, LIV, MCI, MUN, NEW, TOT). Merged with the PL feed by normalized
  URL; RSS categories feed the men's-first-team filter. Sitemap items take title and date
  from the page.
- **PL retellings dropped (ADR 0016).** After ingest indexes the club, a PL-written article
  with chunk-embedding similarity >= `FPL_REWRITE_SIMILARITY` (0.82) to a club article
  within `FPL_REWRITE_WINDOW_HOURS` (48) is deleted; each drop is printed with its score.
  Only club vs PL pairs are compared. Exact copies keep the club's page canonical.
- **`activate.sh`** (source it: `. ./activate.sh`): sets up a new macOS machine and starts
  a session. Installs missing Homebrew tools, `uv sync`, `.env`, database, Ollama models
  from `.env`, Langfuse on Colima (Homebrew `colima`/`docker`/`docker-compose`, never
  Docker Desktop) with its keys written into `.env`, then activates the venv and runs `fpl doctor`. Idempotent; never
  exits the calling shell. A background watcher (`infra/langfuse/idle-stop.sh`) stops
  Langfuse, then Colima (if nothing else runs on it), after `FPL_LANGFUSE_IDLE_SECONDS`
  (default 900) without an `fpl` process.
- **`down.sh`**: stops everything `activate.sh` and the app start, in order: `fpl`
  processes, the Langfuse idle watcher, Langfuse, Colima, then Ollama (quits Ollama.app,
  then stops every `ollama serve` and runner). Skips what isn't running; exits 1 and lists
  anything left.
- **Last-match context in answers.** The chat fetches the club's last kickoff once (FPL
  `/fixtures/`; skipped if unavailable) and the answer prompt states it and tags each
  excerpt "before/after the last match": a match-day preview and a post-match report share a
  publish date. Same chunks and model: "Is Caicedo fit?" went from `available` (from the
  pre-match "ready to start") to `doubtful` (the post-match "it's a knock"); James, Gittens
  and Hato unchanged.
- **Agent chat (M5, ADR 0011, 0014).** `fpl chat` is one tool-calling agent on `qwen3:8b`
  (`agent/loop.py`, LangChain `create_agent`; no graph of our own, no multi-agent) with two read-only tools (`agent/tools.py`):
  `retrieve(query, player?)` (hybrid search + reranker, `FPL_RETRIEVE_K` excerpts; a word
  that starts exactly one current player's name is expanded, "cai" → Caicedo) and
  `query_db(kind)` (`player`, `injuries`, `squad`, `recent_sources`). The prompt has no
  output templates or examples and a mandatory rule to call `retrieve` before `query_db`. A
  message answered without tools is out of scope: the model's own reply is shown. Otherwise
  the agent's final reply is the cited answer (ADR 0013). Every tool call is shown live.
- **Safety guardrail (M5).** `agent/guards.py`: one short `qwen3:8b` call on every message
  stops threats, abuse, hate, private details, self-harm, sexual or illegal requests (fixed
  refusal). It doesn't judge scope.
- **FPL notes with every search (ADR 0013, superseding 0012).** `retrieve` returns FPL's
  current status for each player the query names, numbered and citable like an excerpt; the
  prompt prefers club quotes and asks for both views when they differ.
- **Tool calls in chat history (ADR 0013).** The last 10 turns go to the agent as messages
  with their tool calls and results, so follow-ups search like first questions did. Before
  every call the oldest whole turns are dropped while the prompt wouldn't fit `num_ctx`
  minus 512 reply tokens.
- **Last and next match by name (ADR 0013).** The agent prompt names the last match (score,
  already played) and the next one, from FPL `/fixtures/`: "our next fixture against Leeds"
  in a pre-match article is no longer read as the next match.
- **Answers in the question's language**; searches are always in English.
- **Normal prose chat answers.** The answer is normal prose, shown as written, with sources
  cited as `[n]` and listed at the end (title, date, link); no JSON, no panel, no footer.
  It must quote at least one sentence from an excerpt: `kb.answer.check_quotes` checks
  quoted spans silently (a span not found word for word loses its quote marks); the reply
  is shown even with no verified quote (ADR 0015). The live view turns into the final
  answer in place. `fpl brief` keeps its JSON schema.
- **Agent limits (M5).** `agent/limits.py`: a per-session `Budget` with time per question
  (`FPL_AGENT_QUESTION_SECONDS`, 90; checked on every streamed token, so a slow answer is cut
  mid-stream), tool calls per question (`FPL_AGENT_TOOL_CALLS`, 6) and tokens per session
  (`FPL_AGENT_SESSION_TOKENS`, 200k; then new questions are refused).
- **Reranker (ADR 0010).** Hybrid candidates (top `FPL_RERANK_POOL`, default 20) are
  re-ordered by a cross-encoder (`Xenova/ms-marco-MiniLM-L-12-v2`, ONNX on CPU via
  fastembed) and fused with recency before the cut to k; about 1.1 s per question.
  `FPL_RERANK_MODEL=""` turns it off.
- **Ollama on demand.** LLM and embedding calls start `ollama serve` when it isn't up
  (log in `data/ollama.log`) and stop it after `FPL_OLLAMA_IDLE_SECONDS` (default 900; a cold
  `qwen3:8b` load is ~30s on 16GB) without a request, or at exit. `fpl chat` loads the
  answer model in the background while the first question is typed. A server already running (the macOS app, brew services) is never
  stopped; `keep_alive` unloads its models after the same idle time instead.
  `FPL_OLLAMA_AUTOSTART=false` turns it off.
- **News ingestion (M1).** `fpl ingest [CLUB] [--days N]` discovers a club's articles through
  the Premier League content API, fetches club pages through `PoliteClient`, extracts text
  with trafilatura and stores them incrementally. By default the window starts at the
  club's last kickoff (FPL `/fixtures/`), falling back to `FPL_LOOKBACK_DAYS`.
  `fpl sources [CLUB]` lists what was stored.
- **Men's first team only (M2).** `filters.py` excludes promotional items (PL feed tags
  `Giveaways`/`Gaming`/`Competitions`), youth/academy (club page tag or title, e.g.
  `Under-18s`, `Academy`, `U18 - FA Youth Cup`) and women's-team content (page tag, title or
  competition phrase, unless a current player is named). First-team page tags (`Men`,
  `Premier League`, ...) win over youth and women's signals. Nothing of an excluded page is
  kept; items excluded by title or feed tags are never fetched, and each ingest re-checks
  stored rows against the current rules. Club page tags are kept as `page:<tag>`.
- **Dedup (M2).** `source.content_hash` (normalised text); copies of a story (e.g. a
  `link.chelseafc.com` redirect) point at the canonical row via `duplicate_of_id`.
- **Roster.** `fpl roster sync` loads teams and players from FPL bootstrap-static; it also
  runs automatically when older than `FPL_ROSTER_TTL_HOURS` (6). Players gone from FPL are
  marked `active=False`; players FPL marks as left or on loan (`status = u`) are excluded
  by `roster.current_players`.
- **FPL status notes.** `fpl_status` records FPL's own availability note per player, one
  row per change (`synced_at` → `expires_at`; `expires_at IS NULL` is current), and
  `fpl status [CLUB] [--all]` shows it, attributed to FPL (ADR 0006).
- **Shirt numbers.** `player.squad_number` is filled from the official club squad page
  (Chelsea so far), because FPL's is always null. Names are matched only when exactly one
  player fits; numbers survive a sync when the club page is down.
- **Knowledge base (M2b).** `fpl index` chunks canonical sources on paragraphs (verbatim
  char spans) and embeds them with `qwen3-embedding:0.6b` into sqlite-vec (`chunk_vec`), with
  an FTS5 index (`chunk_fts`), inside `fpl.db`. Incremental; follows dedup and ingest drops.
- **Cited answers (M2b).** `kb.answer.answer_question`: hybrid retrieval (BM25 + k-NN +
  recency, RRF), an answer from the local model, and a quote check in code. Quotes not found
  verbatim in the cited source lose their quote marks. FPL's note is shown attributed for players named in the
  question.
- **Brief (M3).** `fpl brief [CLUB] [--days N]`: per current player, sentence excerpts
  around their name since the kickoff two matches ago; an LLM call only when an excerpt has
  availability news; a short label + quotes schema; a quote must be verbatim and about the
  player (`brief.quote_about`), otherwise the label is `unknown`. FPL's note on each row.
- **Terminal UI.** Rich: live LLM progress, the brief table and a chat REPL (Ctrl-D quits)
  whose live view turns into the answer.
- `fpl doctor` checks the embedding model and that sqlite-vec loads. Golden answer tests
  (`pytest -m llm`, synthetic articles).
- `PoliteClient`: robots.txt checks, a per-host rate limit (1 request/second) and retries
  on 429/5xx. SQLite foreign keys are enforced.
- Docs: architecture, data sources, evaluation (incl. the 2026-11-25 all-clubs run),
  contributing guide, ADRs 0001-0016.

### Changed

- **Retrieval, measured with the new retrieval eval** (2026-12-06; precision / recall of the
  agent's `retrieve`, 30 queries): 0.64 / 0.84 before.
  - One excerpt per article (`search`, and the player path's top-up): 0.92 recall.
  - FTS5 with Porter stemming ("suspended" finds "suspension"); an older index is rebuilt
    from the stored chunks, no re-embedding. Keyword-only recall 0.71 -> 0.77; final
    unchanged.
  - A player's post-last-match excerpts go first only when the reranker scores them >= 0
    (an award vote or quiz naming the player had pushed injury updates out).
  - Result after the Man Utd fix below: 0.67 / 0.93.
  - Tried and not kept: a relevance cut-off on the reranker score (`MIN_RERANK`, off;
    -6: 0.73 / 0.82), a code-written context line per chunk (club, date, players; no change
    at 0.67 / 0.93, worse when given to the reranker), `BAAI/bge-reranker-v2-m3-int8`
    (0.66 / 0.92, 4x slower on CPU).

- **`retrieve` needs a `query`** (required in the schema and checked in code: a call
  without one is an error back to the model). qwen3:8b had answered an injury question
  from the club's newest articles (a shop ad and an under-21 item among them).
  Supersedes the Fixed entry below that made `query` optional; `kb.retrieve.latest` removed.
  Costs a retry when the model leaves it out (about 1 call in 4 before).
- **Premier League named in the match line**: "Last/Next Premier League match", and an
  agent rule that a match in another competition (Champions League, a cup) is not the next
  match. A 22 Nov "will miss Tuesday's Champions League game" had been reported as current.
- **Date-only sources on the last match day** are shown as "time not given, the day of the
  last match: before or after it is unknown" instead of "after the last match": they're
  stored as 23:59:59, which tagged every match-day preview as post-match.

- **Langfuse fits a 2 GB Colima VM** (was 4 GB): `infra/langfuse/docker-compose.override.yml`
  turns off ClickHouse's system logs, shrinks its caches and caps it at 600 MB, caps the web
  and worker Node heaps (512 / 320 MB) and doesn't start the unused AI gateway. Measured
  ~1.6 GB used after chats; `FPL_COLIMA_MEMORY` (default 2) sets the VM size.
- **Chat no longer withholds answers (ADR 0015, owner decision).** A reply with sources but
  no verified quote is shown as written instead of "The model's answer couldn't be
  verified…"; unverified spans still lose their quote marks. `answer_question` does the
  same, and with nothing retrieved the model says so in its own words (the fixed
  `NO_SOURCES` and `WITHHELD` texts are gone). `fpl brief` keeps its label checks. The agent prompt asks the model to quote nothing and say in its own
  words that no source states it directly when no excerpt backs the answer word for word.
- **Agent on LangChain (ADR 0014).** `agent/loop.py` uses `langchain.agents.create_agent`
  with `ChatOllama` (built from the guard's client by `llm.agent_model`: same `num_ctx`,
  `think: false`). Limits, context fitting and the step report are one middleware. Same
  tool calls, answers and timings on the measured questions. The SQLite engine allows
  cross-thread use (`check_same_thread=False`): LangGraph runs tools on worker threads.
- **Langfuse tracing** of the agent's LangChain calls (`tracing.py`), on when
  `LANGFUSE_HOST` and both keys are set and Langfuse answers its health check at chat
  start; otherwise tracing is off for the session with one dim note (no exporter errors
  in the chat).
- The answer step can run over given chunks (`kb.answer.answer_from_hits`), used by the
  agent; `answer_question` = search + that.
- The quote check ignores accents ("Tomás" in a quote matches "Tomas" in the source).
- The agent writes the answer itself (ADR 0013): no separate answer call, so the answer no
  longer streams twice. The answer rules (status word, quotes, hedges, last vs next match)
  are in the agent prompt; `out` no longer means "injured with no return date" (a knock with
  no verdict yet is `doubtful`). No sentence limit.
- `retrieve` shows the agent full chunks (not 500 characters), numbered `[n]` with publish
  time tagged before/after the last match.
- `fpl chat` starts at a plain prompt: no banner, no slash commands (earlier `/think`,
  `/sources`, `/k`, `/new`, `/brief`, `/quit` are gone; Ctrl-D quits), no answer footer, no
  "no tools" or "safety check" indicators. Backspace no longer erases the prompt.
- RAG only, no structured extraction (ADR 0007). Status questions are answered by
  hybrid RAG over the sources (ADR 0005, M2b). An LLM extraction prototype was built, tried
  on real articles and removed before release.

### Removed

- **`fpl roster sync`, `fpl status`, `fpl sources`, `fpl index`** (owner decision,
  2026-12-06): the roster still syncs and the index still builds automatically (`ingest`,
  `chat`); FPL's notes reach the user through the agent. `kb.store.index_stats` is gone.
- Chat no longer prints tool steps (`→ retrieve(...)`); warnings still show.

- **`fpl brief`** (owner decision, 2026-12-05): `brief.py`, the command, its table renderer,
  the `BRIEF_*` prompts and tests. The chat answers the same questions.

- **Safety guardrail.** `agent/guards.py`, `SAFETY_SYSTEM` and the one qwen3:8b call per chat
  message are gone (owner decision); messages go straight to the agent.
- `fpl ask`: questions go through `fpl chat` (owner decision, M5).
- Direct `langgraph` dependency (ADR 0011); the agent uses `langchain` + `langchain-ollama`
  instead (ADR 0014).
- The `player_signal` table from 0.1.0 (ADR 0007).

### Fixed

- **Man Utd article text** (`sources/club_pages.py`): manutd.com bodies are read from the
  page's Next.js payload (Contentful rich text); trafilatura had stored navigation text for
  34 of 134 articles. Re-ingest MUN (delete its sources first) to repair an existing database.

- **`retrieve` without `query`** (qwen3:8b left it out in ~1 in 4 calls, costing a retry):
  with only `player`, the player's name is searched; with only `club`, its newest articles
  are returned (`kb.retrieve.latest`). `query` is no longer required in the tool schema.
  Reverted on 2026-12-01 (see Changed).
- **Follow-ups reuse Ollama's prompt cache.** History questions are stored as sent (with
  code's names note) plus the " /no_think" qwen3's template adds only to the newest user
  message; the follow-up's first call went from 11.7 s (1,619 tokens re-read) to 2.8 s (139).
- `query_db(player='pedro')` found no one: a single word of a multi-word name ("João
  Pedro") now matches like it does in `retrieve`.
- Two concurrent first calls (the chat's background warm-up and the first question) both
  started `ollama serve`; the second failed with "address already in use". Startup is now
  serialized, and losing the race to another server counts as success.
- Dropping a canonical source failed the foreign-key check while duplicates still pointed at
  it; they're now unlinked first and re-linked by dedup.
- Feed paging stopped early: the API caps `pageSize` at 30 and isn't strictly date-ordered.
- Feed items with `plapp://` app links were stored as failed sources; they're now skipped.

## [0.1.0] - 2026-11-19

### Added

- **M0 scaffold.** uv project, config via pydantic-settings, SQLite schema (`source`,
  `player_signal`), `fpl doctor` health checks, `fpl db init`, ruff + pytest + GitHub Actions,
  and a self-hosted Langfuse helper (`infra/langfuse/up.sh`).
