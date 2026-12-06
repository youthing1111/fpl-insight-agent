# Architecture

## Goals and constraints

| | |
|---|---|
| Output | Team news per player: label + exact quote + source link |
| Scope | All 20 clubs (Chelsea is the most tested); since the club's last match by default |
| Sources | premierleague.com and official club websites only (no YouTube, no social) |
| Cost | **$0**: local models, free/OSS tools only |
| Runtime | One MacBook (Apple Silicon, 16 GB); app and Ollama run natively |

## Design rules

1. **Deterministic ingestion, LLM reasoning.** Fetching is plain code: testable, cheap and
   repeatable. LLMs are used only where language understanding is needed (retrieval-augmented
   answering), never to browse.
2. **Every claim is traceable.** An answer cites `Source` rows and carries verbatim quotes,
   checked against `source.text` in code. The agent may not state a status it cannot cite.
3. **Raw before derived.** Raw HTML and text are stored first; chunks and embeddings are
   derived from them and can be rebuilt when the chunker or embedding model changes.
4. **Idempotent and incremental.** Re-running ingest never duplicates rows or refetches
   stored pages. Failed sources are retried on the next run.
5. **Weak evidence can't decide.** Image evidence (seen in training) never sets a status on
   its own.
6. **Local first.** No component may require a paid service or a network service other than
   the sources themselves.

## Components

```
src/fpl_agent/
├── cli.py                  Typer entry point (`fpl …`)
├── config.py               pydantic-settings; env prefix FPL_
├── http.py                 PoliteClient: robots.txt, per-host rate limit, retries
├── roster.py               FPL bootstrap-static → Team, Player, FplStatus (on change)
├── status.py               per-player view of FPL's current status notes
├── dedup.py                normalize_url; one canonical source per content_hash
│                           (duplicate_of_id); PL retellings of club articles (ADR 0016)
├── fixtures.py             FPL /fixtures/ → ingest window (last match kickoff)
├── sources/
│   ├── premierleague.py    PL content API discovery → FeedItem
│   ├── club_sites.py       club RSS / news sitemap discovery → FeedItem (ADR 0016)
│   ├── club_squads.py      official squad pages → shirt numbers (Chelsea so far)
│   ├── pl_video.py         PL-hosted pressers → audio-only HLS → mlx-whisper transcript (M4)
│   └── photos.py           training galleries → photo captions as text (M6)
├── ingest.py               FeedItem → fetch → trafilatura → Source; --all in parallel;
│                           pressers, indexing, PL-rewrite drop, IngestRun (serial phase)
├── filters.py              keep men's first team only: drop women's, youth, promo
├── text.py                 fold() (accent/case folding) shared by filters and matching
├── llm.py                  Ollama client: embeddings, streamed chat (JSON schema); agent_model → ChatOllama
├── tracing.py              Langfuse CallbackHandler for the agent, when LANGFUSE_* is set
├── ollama_server.py        start `ollama serve` on demand, stop it after FPL_OLLAMA_IDLE_SECONDS
├── agent/                  M5 (ADR 0011, 0014)
│   ├── limits.py           Budget: time and tool calls per question, tokens per session
│   ├── tools.py            retrieve / query_db / ingest, Evidence collected per question
│   ├── resolve.py          players and clubs a question names, found in code
│   ├── language.py         the question's language (lingua), named in the note
│   └── loop.py             LangChain create_agent + _Limits middleware → cited answer
├── kb/
│   ├── chunk.py            paragraph chunks with char offsets (verbatim slices)
│   ├── store.py            chunk table + chunk_fts (FTS5) + chunk_vec (sqlite-vec); index_club
│   ├── retrieve.py         hybrid search: BM25 + k-NN + recency, fused with RRF, then reranked
│   ├── rerank.py           cross-encoder reranker (fastembed ONNX, CPU; ADR 0010)
│   ├── entities.py         which current players a question or chunk names
│   ├── prompts.py          answer, agent and FPL-fallback prompts; tool schemas
│   └── answer.py           hits → LLM (prose answer) → silent quote check → Answer
├── ui.py                   Rich terminal UI: append-only chat stream, sources list
├── doctor.py               environment health checks
└── db/
    ├── models.py           SQLModel tables
    └── session.py          engine + create_all
```

Full walkthrough of every component and decision: `docs/project-guide.md`.

## Data flow: ingest

```
fpl ingest CHE
  │
  ├─ roster older than FPL_ROSTER_TTL_HOURS (6)? ──► sync_roster (see below)
  ├─ roster.get_team("CHE")
  ├─ fixtures.window_start → since = club's last kickoff (--days overrides;
  │     falls back to FPL_LOOKBACK_DAYS before the first match or if the API fails)
  │
  ├─ refilter_club: re-check stored rows against the current rules; drop row + raw HTML
  │
  ├─ premierleague.discover(team, since)
  │     GET api.premierleague.com/content/.../text/EN/?references=SDP_FOOTBALL_TEAM:<code>
  │     pages of 30, skips out-of-window items and app links, stops at a page with none in
  │     window
  ├─ club_sites.discover_club_site(team, since)   (every club but BHA, ADR 0016)
  │     rss_full (9 clubs): /rss.xml with the article HTML; rss (BRE, CRY): links only;
  │     sitemap (8 clubs): news sitemap, URL filtered by a per-club path pattern
  │     RSS <category> → page:<tag>; items merged with the PL feed by normalize_url
  │
  ├─ for each FeedItem:
  │     URL (normalised) already stored without error? ── yes ──► skip
  │     excluded by title / feed tags / RSS categories alone? ── yes ──► skip, never fetched
  │     PL-native or rss_full item → body HTML comes with the feed
  │     other club item → GET club page (cached in data/raw/<club>/<sha1>.html)
  │     sitemap item → title and date from the page (lastmod can be an update time);
  │           published before the window → skip, cache kept
  │     trafilatura → text (< 200 chars = extraction failure, except galleries)
  │     not men's first team (promo / youth / women's, see filters.py)? ──► drop: no row,
  │           raw HTML deleted, no record (re-fetched and re-dropped on later runs)
  │     club page tags → Source.tags as page:<tag>
  │     content_hash = sha256(normalised text)
  │     upsert Source, commit per item
  │
  ├─ mark_duplicates (same content_hash → duplicate_of_id = canonical id; club page over PL copy)
  └─ index_club (below), then find_pl_rewrites: a PL-written article whose mean chunk
        embedding has cosine >= FPL_REWRITE_SIMILARITY (0.82) with a club article published
        within FPL_REWRITE_WINDOW_HOURS (48) is deleted, chunks first; each drop is printed
        with its score. Only club vs PL pairs are compared
```

## Data flow: roster sync

```
sync_roster  (automatically, by ingest and chat, when older than FPL_ROSTER_TTL_HOURS)
  ├─ GET fantasy.premierleague.com/api/bootstrap-static/
  ├─ upsert Team, Player (active=True; players gone from the response → active=False;
  │     existing squad numbers kept, since FPL's are null)
  ├─ fpl_status: per player, compare with the current row (expires_at IS NULL)
  │     unchanged → nothing; changed → close it (expires_at = now), insert the new note
  └─ for each club in SQUAD_PAGES (Chelsea): GET the official squad page
        → match names to FPL players → player.squad_number (page down: keep the old ones)
```

## Data flow: index

```
index_club  (by ingest, and before every chat)
  ├─ canonical sources: duplicate_of_id IS NULL, no error, text present
  ├─ stale chunks (source now a duplicate or deleted, content_hash changed, other embed
  │     model) → deleted from chunk, chunk_fts, chunk_vec
  ├─ new sources → chunk_text: paragraphs grouped to ~1,200 chars (~300 tokens); long
  │     paragraphs cut at sentence ends; a short last paragraph repeats in the next chunk
  ├─ embed "title + chunk" with FPL_EMBED_MODEL (qwen3-embedding:0.6b, 1024-d, batched)
  └─ insert chunk row + FTS5 row + vec0 row (cosine; club stored with the vector)
```

A different vector dimension (new embedding model) drops and rebuilds `chunk_vec`; vectors
from two models are never mixed. Ingest deletes a source's chunks when it drops the source.

## Data flow: answer (`fpl chat`, ADR 0011, 0013, 0014)

```
chat start: roster/index refresh; last and next Premier League match by name (FPL
            /fixtures/, fixtures.match_note; other competitions are not in it); answer model and reranker loaded in the background
message
  ├─ agent (agent/loop.py): LangChain create_agent, ChatOllama qwen3:8b thinking off
  │     (same num_ctx as every qwen3:8b call), prompt AGENT_SYSTEM: tool rules
  │     (retrieve before query_db, search in English), answer rules (status word, quotes,
  │     hedges, last vs next match, language); no templates or examples
  │     history: the last 10 turns as messages, each user → tool calls → tool results →
  │       answer; before every call the oldest whole turns are dropped while the prompt
  │       would exceed num_ctx − 512 (3.5 chars/token estimate)
  │     loop until the model stops calling tools (its reply is the answer), 6 tool calls,
  │     or half of 90 s (then the next call gets no tools, so it answers; all in the
  │     _Limits middleware):
  │       retrieve(query, player?, club?) → retrieve.search (below); `query` required
  │            (a call without one is an error back to the model; Ollama doesn't enforce
  │            the schema); partial names expanded ("cai" → Caicedo); full chunks
  │            numbered [n] for the question (Evidence, max 12, deduplicated), with publish
  │            time tagged after the last Premier League match or with the match it came
  │            before ("time not given" for a date-only source on a match day), plus FPL's
  │            status for the `player` argument (always) and players the query names, or,
  │            when it names none, FPL's not-fully-available list for the club; FPL notes
  │            numbered [n] too, capped apart from the excerpts (12 each); with a
  │            `player`, excerpts since the club's last match first when the reranker
  │            scores them >= 0 (`RECENT_MIN_RERANK`), the rest of k from the full search; an excerpt naming other clubs' players is tagged with them
  │       query_db(kind) → player | injuries | squad | recent_sources (fixed queries)
  │     no tool called at all → out of scope: the model's own reply, shown unchecked
  ├─ retrieve.search (club-scoped)
  │     BM25 over chunk_fts (porter stemming; top 30) ─┐
  │     k-NN over chunk_vec (top 30) ─┼─► RRF (k=60; recency weight 0.5) → top FPL_RERANK_POOL
  │     recency rank of the union ────┘   (query embedded with qwen3-embedding's instruction)
  │     cross-encoder (MiniLM-L-12, title + chunk) ─► RRF with recency again → top FPL_RETRIEVE_K,
  │       one chunk per article (its best-ranked)
  └─ checks in code (kb.answer.check_quotes) on the reply, against the Evidence: a quoted
        span of 3+ words must appear in its cited source (or any source; quote marks,
        dashes, whitespace, case and accents normalised), otherwise its quote marks are
        removed; then a sentence or clause of 6+ words right before [n], word for word in
        source n, gains quote marks (a verified quote); the reply is shown even with no
        verified quote (ADR 0015). Streamed sentence by sentence (held until its [n] or line
        end, `QuoteStream`); cited sources listed at the end
```

Limits (agent/limits.py): 90 s per question (checked on every streamed token), 6 tool calls
per question, 200k LLM tokens per session (restart `fpl chat` to reset).

## Data model

```
Team ─┬─< Player ──< FplStatus        (one row per FPL note change)
      └─< Source ──┐                  (club = team.short_name)
             ▲     │ duplicate_of_id  (copies point at the canonical row)
             └─────┘
Source ──< Chunk ── chunk_fts (FTS5, rowid = chunk.id)
                 └─ chunk_vec (vec0, chunk_id)
```

| Table | Key fields | Notes |
|---|---|---|
| `team` | `id` (FPL), `code` (Opta), `short_name` | `code` is the team id the PL content API uses |
| `player` | `id` (FPL element), `team_id`, names, `squad_number`, `active` | Roster only; no stats stored. `squad_number` comes from the club's squad page (FPL's is always null); `None` if the club has no parser or the player isn't on the page. `active=False` once a player leaves bootstrap-static (never deleted, so history stays valid). "Current" players also exclude FPL `status = u` (left/on loan): `roster.current_players` |
| `fpl_status` | `player_id`, `status`, `label`, `news`, `chance_*_round`, `news_added`, `synced_at`, `expires_at` | FPL's editorial note, one row per change (ADR 0006). `expires_at IS NULL` = current; set to the change time when a sync finds a different note. Always attributed to FPL; RAG context, never a club quote |
| `chunk` | `source_id`, `club`, `ord`, `start`/`end`, `text`, `source_hash`, `published_at`, `embed_model` | Derived knowledge-base span; `text == source.text[start:end]`. `chunk_fts` and `chunk_vec` are virtual tables keyed by its id |
| `source` | `url` (unique), `club` (FK `team.short_name`), `kind`, `published_at`, `text`, `raw_path`, `tags`, `error`, `content_hash`, `duplicate_of_id` | One row per article/video/gallery. Derived at ingest: `content_hash` (normalised text) and the dedup link; only canonical rows (`duplicate_of_id IS NULL`) get indexed |

Notes:

- Foreign keys are enforced (`PRAGMA foreign_keys = ON` per connection).
- Enums are stored by **name** (`TRAINING_GALLERY`), not value, so use the ORM or the
  upper-case names in raw SQL.
- There are no migrations yet. Before v1, a schema change means deleting `data/fpl.db` and
  re-ingesting. Alembic comes in once the schema settles.
- Timestamps are UTC.

## Planned stages

| Stage | Design |
|---|---|
| Relevance (M2, done) | Women's, youth and promotional content is excluded at ingest (`filters.py`). |
| Dedup (M2, done) | Hash of normalised text; canonical row = non-redirect host, then club page over a PL copy, then earliest published. PL retellings of club articles dropped by embedding similarity (ADR 0016). |
| Club-site discovery (done, ADR 0016) | RSS or news sitemap per club beside the PL feed; BHA is PL-feed only. RSS gives the newest 20 items, so ingest must run every couple of days for those clubs. |
| Knowledge base (M2b, done) | See "Data flow: index/answer". Players are resolved by name in SQL (no embedded profile cards). Still open: FPL rules/glossary layer (check robots.txt and rendering first) and a retrieval recall@k eval. |
| Cited answers (M2b, done) | `qwen3:8b`, thinking off (ADR 0009); `--think` per run. Chat answers are normal prose with [n] sources; quotes are checked silently (wording only). No label is parsed or checked in chat. |
| Brief (M3) | Removed in 0.1.0 (owner decision): the chat answers the same questions. |
| Video (M4, POC) | PL content API video feed (tag `video-source:turnstile`) → audio-only HLS rendition via ffmpeg → mlx-whisper large-v3-turbo → `[mm:ss]` paragraphs as a `PRESSER_VIDEO` source; audio deleted. ≤ 2 per club per ingest. |
| Agent (M5, in progress) | Done: LangChain `create_agent` whose reply is the answer, limits as middleware (ADR 0011, 0013, 0014), Langfuse tracing, tool calls kept in history with context fitting, FPL notes with every search, limits. Done too: on-demand ingestion (`ingest` tool after a press-conference day). Open: follow-ups answered from old tool results once turns are dropped; ~18–31 s per question. |
| Images (M6, POC) | Published photo captions only (figcaptions, agency file names) as `Photo:` lines in the gallery's text. Vision off: most photos load client-side and `qwen2.5vl:7b`'s shirt-number reading couldn't be verified. No face recognition. |

## Resource budget (16 GB Mac)

| Process | Approx. RAM |
|---|---|
| `qwen3:8b` (Q4, default) | ~6.6 GB at 8k context |
| `qwen3:4b-instruct` (Q4, optional) | ~4 GB at 8k context |
| `qwen2.5vl:7b` | ~6 GB (Ollama swaps models; never both at once) |
| `qwen3-embedding:0.6b` | ~1.4 GB (stays loaded next to the answer model) |
| Reranker (ONNX, CPU, in the app process) | ~0.5 GB peak (measured: load + 20 chunks) |
| mlx-whisper small/medium | ~1–2 GB |
| Langfuse stack (Docker) | ~2–3 GB, start only when debugging |
