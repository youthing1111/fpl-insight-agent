# Project guide: how fpl-insight-agent works, and why

This is the long-form explanation of the whole project: what it does, every component, the
data it keeps, how a question becomes a cited answer, and the reason behind each decision.
Decisions with an ADR link to it (`docs/adr/`); owner decisions that have no ADR are marked
**(owner)** with their date where known. Short references: `docs/architecture.md` (layout and
data model), `docs/data-sources.md` (API quirks), `CONTRIBUTING.md` (conventions).

State described: 2026-12-05, release candidate v0.1.0.

---

## 1. What it is

A local, free assistant for Fantasy Premier League (FPL) managers. It answers questions
like "Is Saka fit for Arsenal's next game?" or "Chelsea team news" for all 20 Premier
League clubs, from:

- official club news and press conferences (club websites and the Premier League's own
  content feed),
- press-conference **videos**, transcribed locally (M4),
- training-gallery **photo captions** (M6, POC scope),
- FPL's own editorial status notes, always attributed to FPL.

Every answer cites its sources as `[n]` and lists them at the end; quoted words are checked
in code against the source text.

It is a public repo; accuracy is checked by hand.

### Hard constraints (and why)

| Constraint | Why |
|---|---|
| **$0 budget**: only free/OSS, local tools; LLMs via Ollama (ADR 0001) | Portfolio project with no running costs; shows what a local stack can do |
| **Sources: premierleague.com and official club websites only** | Official, attributable news; no YouTube, no social media (rumours, rights, ToS) |
| Never the clubs' `*.cms.admin.*` APIs | robots.txt forbids them (403) |
| **Never commit scraped content** | Rights; test fixtures are synthetic |
| **Men's first team only** (owner) | FPL covers only the men's first team; nothing of an excluded page is kept, not even a record, so filters simply re-run every ingest |
| Ollama and the app run natively on macOS (Metal); Docker only for `infra/` (ADR 0003) | Containers on macOS have no GPU: LLMs and Whisper would be 5-10x slower |
| Docker for infra = Colima + brew docker, never Docker Desktop (owner) | Free, light |

### Output rules

- **Labels, not probabilities** (ADR 0004): a player's status for the next match is one word:
  `available`, `doubtful`, `out` or `unknown`. A model's "70%" would be invented precision;
  a label backed by a quote can be checked.
- **Always cite.** Answers cite `Source` rows as `[n]`; quoted spans are verified verbatim.
- **FPL notes are attributed to FPL**, never presented as a club or manager quote (ADR 0006).

---

## 2. The big picture

```
 discovery ──► fetch ──► filter ──► dedup ──► store (SQLite) ──► chunk + embed (KB)
 PL feed        page      men's      URL,       source rows        FTS5 + sqlite-vec
 club RSS/      HTML or   first      hash,                          (hybrid search)
 sitemaps       RSS text  team only  PL rewrite
 PL videos ──► audio ──► Whisper transcript ──┘ (M4)
 galleries ──► photo captions appended ───────┘ (M6)
 FPL API ──► roster, fpl_status notes, fixtures

 question ──► names found in code ──► agent (qwen3:8b, LangChain create_agent)
                                        tools: retrieve, query_db, ingest
                                        └► reply streamed, quotes checked in code ──► answer + sources
```

Commands (`uv run fpl ...`):

| Command | What |
|---|---|
| `fpl doctor` | environment checks (Ollama, models, FPL API, SQLite, Langfuse, ffmpeg) |
| `fpl ingest CHE` / `fpl ingest --all [--workers 4] [--days N]` | fetch, filter, store, transcribe pressers, index |
| `fpl chat` | the agent chat, every club |
| `./down.sh` | stop everything (fpl, Langfuse, Colima, Ollama) |

`fpl brief` (a per-player table) was removed on 2026-12-05 (owner): the chat covers it and
it kept a second answer path alive.

---

## 3. Stack and models

| Part | Choice | Why |
|---|---|---|
| Language / tooling | Python 3.12, `uv`, `ruff`, `pytest`, Typer CLI, Rich UI | Standard, fast, reproducible (`uv.lock`) |
| Storage | One SQLite file `data/fpl.db` via SQLModel | No server; enough for 20 clubs; vectors live in it too (ADR 0005) |
| Vector + keyword index | `sqlite-vec` (`vec0`) + FTS5 in the same DB | No separate vector server; hybrid search in one place (ADR 0005) |
| Answer/agent model | `qwen3:8b`, **thinking off**, temperature 0, `num_ctx` 8192 (ADR 0009) | Best labels of the local models tried; `qwen3:4b-instruct` (ADR 0008) mislabelled long-term injuries as `doubtful`. Thinking on was ~7-10x slower and didn't fix labels |
| Embeddings | `qwen3-embedding:0.6b` (Ollama) | Small, instruction-aware (queries get a task prefix, documents don't) |
| Reranker | `Xenova/ms-marco-MiniLM-L-12-v2` cross-encoder, ONNX on CPU via fastembed (ADR 0010) | Ollama has no rerank endpoint; GGUF rerankers lose the LM head the yes/no trick needs. A broken `Qwen3-Reranker` GGUF was tried and dropped |
| Agent framework | LangChain 1.x `create_agent` + `ChatOllama` (ADR 0014) | Standard tool loop with middleware hooks, Langfuse tracing; behaviour kept identical to the earlier hand-written loop |
| Speech-to-text | `mlx-whisper`, `mlx-community/whisper-large-v3-turbo` (M4) | Free, runs on Apple Silicon's GPU |
| Vision | `qwen2.5vl:7b` (installed; not used for status, see M6) | ADR 0001's choice; its shirt-number reading couldn't be verified |
| Language detection | `lingua-language-detector` (offline) | Names the reply language in code (see §8.4) |
| Tracing | self-hosted Langfuse in Docker (Colima) | Free, local (ADR 0001); optional |

**One model and one `num_ctx` for every qwen3:8b call**: Ollama reloads the model when
`num_ctx` differs (2-30 s), so `llm.agent_model` builds the agent's `ChatOllama` from the
same settings as the plain httpx client.

**`think` is always sent**: qwen3 is a hybrid model and thinks when `think` is omitted
(~10x slower). With `think=false`, qwen3's Ollama template appends " /no_think" to the
newest user message only, so earlier questions in history get it added in code
(`loop.think_switch`); otherwise the prompt cache breaks at the first earlier question
(measured: 1,619 tokens re-read, +9 s per follow-up).

**The app starts Ollama itself** (`ollama_server.py`) when it isn't running and stops it
after an idle period, but never stops a server it didn't start (e.g. Ollama.app).

---

## 4. Sources and discovery

Detailed quirks: `docs/data-sources.md` (read before touching `sources/`).

### 4.1 Premier League content API (ADR 0002)

`api.premierleague.com/content/premierleague/text/EN/?references=SDP_FOOTBALL_TEAM:<opta
code>` gives one club's stream for all 20 clubs: PL-written articles (body included) and
club articles syndicated from club sites (`hotlinkUrl` → fetch the club page).

- Page size is silently capped at 30. The feed is only roughly newest-first (re-published old
  items appear mid-page), so out-of-window items are skipped and paging stops only when a
  whole page is outside the window.
- **Why one feed, not 20 scrapers:** one adapter covers every club; per-club code only where
  generic extraction fails.

### 4.2 Official club websites (ADR 0016)

The PL feed syndicates only part of some clubs' news (1-7 articles a fortnight for COV, HUL,
LEE, NEW, SUN), so 19 clubs' own sites are read too (`sources/club_sites.py`):

| Kind | Clubs | How |
|---|---|---|
| `rss_full` | AVL, BOU, COV, EVE, FUL, HUL, IPS, NFO, SUN | `/rss.xml` carries the whole article HTML; their pages render in the browser, so the feed is the only way to the text. Newest 20 items only: ingest every couple of days |
| `rss` | BRE, CRY | links + summaries; the page is fetched |
| `sitemap` | ARS, CHE, LEE, LIV, MCI, MUN, NEW, TOT | news sitemap; page fetched; `lastmod` can be an update time, so the page's own date wins |
| none | BHA | PL feed only |

RSS categories (`/men`, `/women`, `/academy`) become `page:` tags for the filter.

### 4.3 FPL API

- `bootstrap-static`: teams, players, `status`, `news`, chance of playing. Re-synced when
  older than 6 h (`FPL_ROSTER_TTL_HOURS`), automatically before ingest and chat.
- `/fixtures/`: kickoff times, for the ingest window, the last/next match line and the
  match each excerpt was written before.
- FPL's `squad_number` is always null, so shirt numbers come from club squad pages
  (`sources/club_squads.py`).

### 4.4 Press-conference videos (M4, 2026-12-05)

`sources/pl_video.py`. The PL content API's **video** feed carries club-supplied press
conferences and interviews tagged `video-source:turnstile` (seen: 21 of the 300 newest
videos; not every club every week). Each has a public HLS stream whose master playlist names
a separate **audio-only** rendition.

Pipeline, per club, newest first, at most `FPL_PRESSER_MAX_VIDEOS` (2) per ingest:

1. Discover: turnstile tag, ≥ 180 s (shorter = trailers), not "PL Stories" / "The Big
   Interview" (documentaries).
2. Men's-first-team filter on title + description.
3. Master playlist via `PoliteClient` → audio playlist URL → robots check → `ffmpeg` writes
   16 kHz mono WAV (audio only; reading the video too took 173 s vs 119 s for a 16.5 min
   presser).
4. `mlx-whisper` (large-v3-turbo) → segments → paragraphs of ~45 s, each starting with
   `[mm:ss]`, so an excerpt says where in the video a sentence is.
5. Stored as a `PRESSER_VIDEO` source (url = the PL video page), the WAV deleted.

Decisions: **PL streams only, audio kept only until transcribed, quotes + link kept, never
media** (owner, 2026-12-05). ffmpeg fetches the ~500 two-second segments itself: through
`PoliteClient`'s 1 s per-host limit a presser would take 8+ minutes; robots.txt and the
master playlist still go through `PoliteClient`, and ffmpeg sends the same User-Agent.
Transcription runs in the serial phase of ingest, one at a time (GPU).

In the agent, a transcript excerpt is labelled "transcript of a press-conference video: the
manager's spoken words, reporters' questions included", and the prompt says its answers are
the manager's own words (normally only words in quote marks are).

### 4.5 Training photos (M6, POC scope, 2026-12-05)

Spike findings: gallery photos are mostly loaded client-side (Chelsea, Spurs; Arsenal's HTML
has only the cover photo), and `qwen2.5vl:7b` read a shirt number that couldn't be verified
(a number the roster couldn't confirm). A vision model can't
yet tell who trained, and image evidence must never set a status (architecture principle 5).

What clubs **do** publish is text about the photos, so M6 is (`sources/photos.py`):

- training galleries are recognised by title/URL (`gallery|snaps|photos` + `training|session|set for|ready for`)
  and stored as `TRAINING_GALLERY`;
- figure captions ("<Player A> and <Player B> on the way to training", Man City)
  and photo-agency file names that are captions ("dec-4-<player>-during-a-training-session",
  Arsenal/Getty; only the page's own `og:image`, since pages also show other articles'
  photos) are appended as `Photo: ...` lines, skipping any already in the article text;
  shop images (kit product shots) are excluded;
- galleries stored before M6 are enriched from their cached HTML at the next ingest (no
  refetch); the changed `content_hash` makes the index re-embed them.

Vision stays off until it can be checked against roster shirt numbers.

### 4.6 HTTP politeness

All HTTP goes through `fpl_agent.http.PoliteClient`: robots.txt-aware (401/403 → disallow
all; unreachable → allow), at least 1 s between requests to the same host, retries on
429/5xx with backoff 1-2-4 s, one User-Agent naming the project as personal research. It is
thread-safe (2026-12-05): a lock reserves each host's next slot, then the thread waits
outside the lock, so threads fetching other hosts never queue.

---

## 5. Ingest

`fpl_agent/ingest.py`, `fpl ingest`.

**Window.** By default, since the club's last match kicked off (`fixtures.window_start`):
team news for the next match starts after the previous one. It's per club, not per
gameweek (a gameweek spans Friday-Monday). `--days N` overrides; no match yet or fixtures
down → `FPL_LOOKBACK_DAYS` (7).

**Per club:**

1. Re-run the filters on stored sources (`refilter_club`): rules change, nothing excluded is
   kept.
2. Enrich stored training galleries with photo captions (M6).
3. Discover (PL feed + club site), merged by `dedup.normalize_url` (https, no `www.`, no
   query, no trailing slash) into one row per page.
4. Skip stored URLs without an error (failed ones are retried).
5. Cheap filter on feed data (title, tags) so obvious exclusions are never fetched.
6. Fetch the page (cached in `data/raw/<club>/`), extract text with trafilatura, read page
   tags, filter again with the full text, store.
7. Mark exact duplicates (same `content_hash`).
8. Serial phase: transcribe new pressers (M4), index the club (chunks + embeddings), drop PL
   retellings of club articles, record an `IngestRun`.

**`fpl ingest --all`** (2026-12-05): step 1-7 for several clubs at once in threads
(`--workers`, default 4; each club's own site is its own host; the shared client keeps one
rate limit per host, so premierleague.com still gets ≤ 1 request/s), then step 8 one club
at a time as each fetch finishes (Whisper, Ollama embeddings and sqlite-vec writes are not
parallelised). SQLite waits up to 60 s for the write lock. Per-step timings
(discover/fetch/pressers/index) are printed per club.

**`IngestRun`** (table, 2026-12-05): club, window start, start/finish time, new, failed,
trigger (`cli` or `agent`). Needed because `Source.fetched_at` changes only for new or
failed items: a run that finds nothing new would otherwise look like no run at all.

### 5.1 Filters (`filters.py`): men's first team only (owner)

Rules, first match wins:

0. Promotional PL feed tag (`franchise:Giveaways`, `label:Gaming`) → exclude, even when it
   names a player ("Win boots signed by ...").
1. First-team page tag (`Men`, `Premier League`, `FA Cup`) → keep.
2. Youth tag or title (`Under-18s`, `Academy`) → exclude. Names can't override: FPL lists
   academy players too.
3. Full name of an active rostered player → keep. Full names, because surnames collide
   (Reece James vs Lauren James).
4. Women's tag, title or phrase → exclude.
5. Youth phrase in the text ("FA Youth Cup", "Premier League 2") → exclude.
6. Otherwise keep.

Nothing of an excluded page is stored (owner): the rules re-run on every ingest instead of
remembering exclusions.

### 5.2 Dedup (`dedup.py`), three ways

- **Same page, two URL spellings** → `normalize_url`, one row.
- **Same text, two URLs** (a redirect and the canonical article) → same `content_hash`; one
  canonical row, the others point at it (`duplicate_of_id`) and aren't indexed. The club's
  page is canonical.
- **A PL article retelling a club article** (ADR 0016) → deleted entirely (owner: the club's
  copy always wins) when its mean chunk embedding has cosine ≥ 0.82 with a club article
  published within 48 h. **Only club-vs-PL pairs are compared**: measured on 4,064 same-club
  pairs, different club articles score 0.88-0.99 (a pre- vs post-match presser 0.876), while
  real club/PL duplicates scored 0.854-0.882; word overlap separated nothing.

---

## 6. Data model (SQLite, `db/models.py`)

| Table | Key fields | Notes |
|---|---|---|
| `team` | id (FPL), code (opta), short_name, name | |
| `player` | id, team_id, web_name, first/second name, squad_number, status | `roster.current_players(team)` drops players FPL marks `u` (left/on loan), who stay listed under their old club. **Always match names against it, never a raw query** |
| `fpl_status` | player_id, status, label, news, chances, news_added, synced_at, expires_at | One row per change (ADR 0006); current = `expires_at IS NULL`, set only when a sync finds a different note. History shows when news broke |
| `source` | url (unique), club, kind (`NEWS`/`PRESSER_VIDEO`/`TRAINING_GALLERY`), published_at, text, raw_path, tags, error, content_hash, duplicate_of_id | One row per article/video/gallery; only canonical rows are indexed |
| `chunk` | source_id, club, ord, start/end (char offsets), text, embed model, source_hash | Verbatim slices of `source.text` |
| `chunk_fts` | FTS5 over title + chunk text | BM25 |
| `chunk_vec` | `vec0`, one embedding per chunk, `club` metadata column | cosine k-NN per club |
| `ingest_run` | club, since, started/finished, new, failed, trigger | freshness for the agent's `ingest` tool |

Enums are stored **by name** (`TRAINING_GALLERY`). No migrations: after a schema change,
delete `data/fpl.db` and re-ingest (new tables, like `ingest_run`, are created on start).
Date-only sources are stored at 23:59:59 that day.

---

## 7. Knowledge base and retrieval (`kb/`, ADR 0005, 0007, 0010)

**RAG only, no structured extraction** (ADR 0007, owner): there is no per-article LLM pass
and no `player_signal` table. An earlier extraction step cost an LLM call per article, went
stale when news changed, and its labels still needed the sources to be trusted. Every
question is answered from the sources at question time.

**Chunking** (`kb/chunk.py`): paragraphs packed up to 1,200 chars, ~300 chars of overlap,
each chunk a verbatim slice with char offsets, so a quote can be checked against the source.

**Indexing** (`kb/store.py`): `index_club` re-syncs a club's chunks from canonical sources:
new, changed (hash differs) or other-model chunks are (re)embedded; the KB is derived and
rebuildable. Delete a source's chunks (`delete_chunks`) before deleting the source.

**Search** (`kb/retrieve.search`), per club:

1. BM25 over FTS5 (top 30) and k-NN over `chunk_vec` (top 30), the query embedded with
   qwen3-embedding's instruction.
2. **RRF** (k = 60) fuses the two rankings plus a **recency** ranking at weight 0.5. Why
   hybrid: dense-only misses exact names ("Lacroix"), BM25-only misses paraphrase ("knock"
   vs "injury"); RRF needs no score calibration.
3. The top 20 (`FPL_RERANK_POOL`) are rescored by the cross-encoder on title + chunk, fused
   again with recency, cut to k (`FPL_RETRIEVE_K`, 6). Why: RRF never reads the passage
   against the question; "Caicedo scored" outranked "Caicedo has a knock".

**For a player** (`Toolbox._search`, 2026-12-05): excerpts naming the player published since
the club's last match are searched first; the rest of k comes from the full search. Ranking
alone put a 20 Nov update above a 27 Nov one.

---

## 8. The agent (`agent/`, ADR 0011, 0013, 0014)

### 8.1 Shape

One tool-calling agent, **no multi-agent graph** (ADR 0011): an 8B model does better with
one loop and two-three tools than with a planner/worker split, and each extra call costs
seconds. Built with LangChain `create_agent` (ADR 0014); the **final reply is the answer**,
no separate answer call (ADR 0013): a second call re-read all the evidence (+10-20 s) and
lost the reasoning context.

**`_Limits` middleware** around every call:

- `wrap_model_call`: checks the time limit; fits the context (drops oldest whole turns while
  the prompt would exceed `num_ctx` − 512); once half the question's time or the tool budget
  is used, sends the next call with no tools so the model answers.
- `wrap_tool_call`: tool budget, step lines for the UI ("→ retrieve(...) · CHE · 6 excerpts ·
  1.2s"), tool errors back to the model as tool messages; the time of an `ingest` call is
  taken off the question's clock.

**Limits** (`agent/limits.py`): 90 s per question (checked on every streamed token, so a
slow reply is cut mid-stream), 6 tool calls per question, 200k LLM tokens per session.
Agent-triggered ingest time doesn't count (owner, 2026-12-05).

### 8.2 Tools (`agent/tools.py`; schemas and descriptions in `kb/prompts.py`)

**`retrieve(query, player?, club?)`**: one club per call (the club passed, or the club of the
players the call names; a name at several clubs is an error back to the model, never a
guess). `query` is required: in the schema and enforced in code (Ollama doesn't enforce
schemas; without a query qwen3 got a shop ad for an injury question) (owner, 2026-12-01).
`k` is config, not the model's choice (owner). Returns:

- the club's last and next Premier League match (`fixtures.match_note`);
- **freshness**: when the club's news was last fetched and whether a press-conference day
  has ended since (when the `ingest` tool is on);
- numbered excerpts `[n]` (full chunks, numbered for the whole question) with title and
  publish time, tagged "after the last match", "before the last match", or "before <earlier
  match> on <date>" (`fixtures.schedule`); a date-only source on a match day is "before or
  after it is unknown"; transcripts are labelled as such;
- an excerpt naming other clubs' players is tagged "Also names other clubs' players:
  Semenyo (Man City): their news is not Arsenal's." (a preview lists the opponent's injuries;
  eval B1) (2026-12-05);
- **FPL's current status**: the `player` argument's note always (even with no excerpt), then
  players the query names; a query naming nobody gets FPL's list of the club's players not
  fully available. Never everyone the excerpts name: a match report names 20 and overflowed
  the evidence cap. FPL notes are numbered `[n]` (citable) and capped separately (12) from
  excerpts (12).

Name handling: a word that starts exactly one player's name is expanded ("cai" → Caicedo);
first names are partial keys listing every match ("Bruno" → Bruno G., Arsenal; B.Fernandes,
Man Utd) so the model picks by the conversation's club.

**`query_db(kind, player?, club?, days?)`**: fixed queries, never SQL: `player` (shirt number
+ FPL note), `injuries` (FPL's not-available list), `squad`, `recent_sources`.

**`ingest(club)`** (2026-12-05, only when the app can fetch; off in evals so every run sees
the same data): fetches and indexes one club now. Allowed only when a **press-conference
day** (the UK day before one of the club's Premier League matches) **has fully ended since
the club's last ingest**, or it was never ingested (owner rule, 2026-12-05); at most once per
question. Code states the facts in `retrieve`'s output; the model decides to call it, then
calls `retrieve` again. The window starts a day before the last ingest (date-only sources
are stored at 23:59:59; stored articles are skipped). New pressers are transcribed too.

### 8.3 Names found in code (`agent/resolve.py`)

Before the agent runs, the question is matched against every club's current players and
club names/aliases ("Spurs", "Man City", "Forest"): exact, close (typos ≥ 5 letters, ratio
≥ 0.85: "brenford" → Brentford) and partial ("cai" → Caicedo, Cairney). The findings are
appended to the question ("[Names found by code in this message, best match first: ...]")
and the model picks its tool arguments from them; nothing is enforced. Why: the 8B model
guessed clubs on its own (Caicedo searched at Spurs). A surname shared by several players
adds "unless the conversation settles which one, ask the user" (2026-12-05).

### 8.4 Language

The prompt and every tool result are English; qwen3:8b answered a non-English question in
English. Since 2026-12-05 the language is detected in code (`agent/language.py`, lingua,
offline): player and club names are removed first ("Tarkowski news" reads as Polish 0.74),
and a non-English language at ≥ 0.6 confidence is named in the note the model reads last:
"[Reply in Spanish, the language of the message above.]". Otherwise the generic note
stays. Searches are always in English (the sources are English).

### 8.5 Prompt rules (`kb/prompts.AGENT_SYSTEM`)

Owner decisions: **no output templates or examples** in the prompt; answers are "clear and
concise" plain prose (no sentence limit), at least one verbatim quote with `[n]`, sources
listed at the end by the UI, in the question's language.

Mandatory order: 1. the first call is `retrieve` (exception, 2026-12-05: a roster-only
question - shirt number, squad - may start with `query_db`, since those come only from it);
2. if `retrieve` says to call `ingest` for a club, do it once, then `retrieve` again (added
2026-12-05: with the instruction only in the tool result, qwen3 ignored it; as a numbered
rule it followed it); 3. then `query_db` for roster/FPL context; 4. retrieve again with
other words if needed; 5. stop when answered. **No forced retrieval in code** and no code check on replies without
tools (owner): out-of-scope messages are answered without tools, in the model's own words.

Answer rules: start from the newest relevant excerpt; later statements override earlier
ones; a statement written before an earlier match is about that match; the next match is
the next **Premier League** match; one-word status with definitions (out = ruled out,
long-term, suspended...; doubtful = short-term knock, being assessed, partial training...);
compare with FPL's status and say both when they differ; keep hedges as hedges; cite FPL
notes only when no club excerpt covers it, attributed to FPL; quote one sentence in double
quotes, never bold; only words in quote marks are the manager's (transcripts excepted).
Scope: Fantasy Premier League and Premier League men's first-team football; women's, youth
and academy questions are out of scope.

### 8.6 History (ADR 0013)

The last 10 turns are sent as real messages **with their tool calls and results**: user →
tool call → tool result → answer. Old turns as a summary block or Q&A only both let
follow-ups skip the search. Before every model call the oldest whole turns are dropped to
fit `num_ctx` − 512 tokens (3.5 chars/token estimate).

### 8.7 Quote checking and streaming (`kb/answer.py`, ADR 0015)

- `quote_in_source`: a quote counts if it is a verbatim span (3+ words) of the cited source,
  after normalising quote marks, dashes, whitespace, case and accents.
- `check_quotes`: every quoted span (3+ words) is checked against its `[n]` (or any source
  if none). A span not word for word **loses its quote marks** (nothing unverified is shown
  as a quote); nothing else is marked (owner). Then (2026-12-05) an **unmarked copy** - a
  sentence or clause of 6+ words right before `[n]`, word for word in source n - gains quote
  marks and counts as verified: qwen3 copies sentences as bold or plain text despite the
  prompt.
- **The reply is shown even with no verified quote** (owner, ADR 0015); no fixed "no
  sources"/"withheld" texts.
- **Streaming** (owner: plain append-only, no live redraw): one dim line per status change
  (thinking/researching/fetching news/answering), warnings (tool steps not shown), then the reply.
  `QuoteStream` holds text until its `[n]` or line end (an unmarked sentence may still turn
  out to be a copy), then checks it: the reply appears sentence by sentence and equals
  `check_quotes` of the whole reply. Sources are printed after.
- Labels are not parsed or checked in chat.

### 8.8 Removed or rejected (and why)

| What | Why |
|---|---|
| Structured extraction (`player_signal`) | ADR 0007: cost, staleness |
| `qwen3:4b-instruct` default | ADR 0008→0009: mislabelled long-term injuries |
| Thinking on (any call) | slower, padded answers, labels not better |
| Separate answer call | ADR 0013: slower, lost context |
| Safety guardrail call (`guards.py`) | owner, 2026-11-29: every message goes straight to the agent |
| `fpl ask` | owner, M5: `fpl chat` instead |
| Live-redraw chat UI | owner: tall replies left copies behind |
| Forced retrieval / code check on tool-less replies | owner: the prompt rule is the mechanism |
| Newest-articles mode in `retrieve` | owner: a query is required |
| `fpl brief` | owner, 2026-12-05 |

---

## 9. Observability

Langfuse (self-hosted, `infra/langfuse/`, Docker via Colima) traces the agent through its
LangChain callback when `LANGFUSE_HOST` and both keys are set: one `chat turn` trace per
message, grouped by a session id per `fpl chat` run. Off when Langfuse doesn't answer its
health check (its exporter would print errors into the chat). Embeddings use plain httpx
and aren't traced.

---

## 10. Testing and evaluation

- **Offline tests** (`uv run pytest -m "not llm"`): 130, synthetic data only (never scraped
  content), fake embedder and scripted chat models (`tests/kb_fakes.py`).
- **Golden tests** (`uv run pytest -m llm`): synthetic articles through the real agent
  (`run_agent`, moved from the old `answer_question` path on 2026-12-05); they assert the
  status word and the cited source, never wording. 2 of 3 pass; `negation-not-yet-fit`
  fails because the reply quotes the source but gives no status word.
- **Chat eval set** (`evals/chat_questions.json`, 30 questions in 27 chats: status,
  names, club-wide, thin data, two clubs, follow-ups, other competition, non-English, out of
  scope); `uv run python evals/run_chat_eval.py [--only A1,D1]`; outputs in
  `data/evals/<date>/` (local: scraped text); graded by hand against the evidence the agent
  saw.
- **Retrieval eval** (`evals/retrieval_labels.json`, 30 queries, relevant articles labelled
  by hand by URL); `uv run python evals/run_retrieval_eval.py [--only P1,C2]`: precision,
  recall and MRR at k for the agent's `retrieve` plus ablations (no recency, no reranker,
  keyword or vector only). 2026-12-06: 0.64 / 0.84 → 0.67 / 0.93 after one excerpt per
  article, the manutd.com extractor, Porter stemming and the recent-excerpt gate. A
  relevance cut-off on the reranker score was measured and left off: every threshold lost
  recall faster than it gained precision (−6: 0.73 / 0.82).

| Run | ✅ / ⚠️ / ❌ | Verified quote | Median / max |
|---|---|---|---|
| 2026-12-01 run 1 | 9 / 12 / 9 | 11 of 29 | 22.9 / 90 s |
| 2026-12-01 run 2 | 18 / 12 / 0 | 10 of 28 | 20.7 / 51 s |
| 2026-12-05 run 3 (6 fixes, fresh data) | quick grade, see report | 17 of 30 | 24.9 / 51 s |
| 2026-12-05 run 4 (v0.1.0 candidate) | 19 / 10 / 1 (quick grade) | 13 of 30 | 23.8 / 61 s |

A verified quote proves the words, not the claim: answers are still graded by hand.

Rule: after a prompt/agent/retrieval change, measure with the real model (piped `fpl chat`
or the eval runner) and report numbers; for prompt wording only, measure when asked.

---

## 11. Performance (16 GB M2, warm)

- Chat: ~18-25 s for a first question, ~31 s per follow-up, ~43 s when a turn is dropped
  (the prompt-cache prefix changes).
- Ingest: per club ~10-17 s discovery, fetch depends on new items (≥ 1 s per page per
  host), indexing a few seconds; a press-conference transcript ~2-3 min (download ~2 min for
  16 min of audio, Whisper turbo ~1-3 min).

---

## 12. Configuration (`config.Settings`, env prefix `FPL_`)

All config comes from `fpl_agent.config.Settings`. Main settings: `FPL_LLM_MODEL`
(qwen3:8b), `FPL_LLM_THINK` (false), `FPL_LLM_NUM_CTX` (8192), `FPL_EMBED_MODEL`,
`FPL_RERANK_MODEL` ("" = off), `FPL_RERANK_POOL` (20), `FPL_RETRIEVE_K` (6),
`FPL_REWRITE_SIMILARITY` (0.82), `FPL_REWRITE_WINDOW_HOURS` (48), `FPL_AGENT_QUESTION_SECONDS`
(90), `FPL_AGENT_TOOL_CALLS` (6), `FPL_AGENT_SESSION_TOKENS` (200k), `FPL_AGENT_INGEST`
(true), `FPL_WHISPER_MODEL` ("" = no transcripts), `FPL_PRESSER_MAX_VIDEOS` (2),
`FPL_LOOKBACK_DAYS` (7), `FPL_ROSTER_TTL_HOURS` (6), `FPL_DEFAULT_CLUB`, `FPL_USER_AGENT`;
Langfuse uses its standard `LANGFUSE_*` names.

---

## 13. Known issues (v0.1.0)

- A player "being assessed" can be labelled available instead of doubtful (eval A2). A
  shared surname ("James") isn't asked about. See `docs/evaluation-2026-12-05.md`.

- Follow-ups are sometimes answered from history without a new search (D2 "when is Onana
  back?"); once old turns are dropped in long chats, from old tool results. The prompt rule
  exists; a code check was declined (owner).
- A shared surname is still sometimes resolved without asking (C3), despite the hint.
- Statements from before the last match can still be attached to the next one.
- Press-conference coverage is thin (PL-hosted pressers only); a presser adds ~2-3 min to an
  ingest.
- Vision on training photos is off (unverified shirt numbers; most photos load
  client-side); M6 uses published captions only.
- Four club sites yield no text for some items (Bournemouth video pages, some Everton,
  Fulham, Forest items); Brentford's sitemap lists some URLs that 404.
- RSS clubs keep only their newest 20 items: ingest every couple of days.

---

## 14. Roadmap

M0-M3 done (ingestion, filters, dedup, FPL notes, KB, cited chat). M5 agent done for the POC
(open: long-chat follow-ups). M4 (presser audio) and M6 (training-photo captions) at POC
scope. Next: retrieval recall@k eval, an FPL rules/glossary layer (check robots.txt first),
verified vision, M7 more evals and a demo.
