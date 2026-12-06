# Contributing

## Setup

```bash
brew install uv ollama ffmpeg
ollama pull qwen3:8b qwen3-embedding:0.6b
uv sync                 # creates .venv from uv.lock
cp .env.example .env
uv run fpl doctor
```

## Daily loop

```bash
uv run ruff format      # format
uv run ruff check --fix # lint
uv run pytest -m "not llm"  # offline tests (what CI runs)
uv run pytest -m llm        # golden answer tests against local Ollama models
```

CI (`.github/workflows/ci.yml`) runs `ruff check`, `ruff format --check` and `pytest` on
every push and PR, with `uv sync --locked`. Commit `uv.lock` whenever dependencies change.

## Branches and commits

- `main` is always green. Work on short-lived branches: `feat/m2b-rag`,
  `fix/feed-paging`, `docs/adr-0005`.
- Use [Conventional Commits](https://www.conventionalcommits.org/): `feat:`, `fix:`, `docs:`,
  `test:`, `refactor:`, `chore:`. Example: `fix(feed): page past out-of-order items`.
- One logical change per PR. Update `CHANGELOG.md` under *Unreleased*.

## Code conventions

- Python 3.12, fully type-hinted, ruff-clean (rules in `pyproject.toml`).
- **Pure core, thin edges:** parsing and decisions are pure functions (`parse_item`,
  `extract_text`); I/O sits at the edges (`PoliteClient`, `Session`), so tests can
  inject both.
- All network access goes through `PoliteClient`. Never call `httpx` directly for a scraped
  source.
- Config comes only from `Settings` (`config.py`). No hard-coded URLs or model names
  elsewhere, except a source's own API constants in its module.
- Schemas: SQLModel for tables, Pydantic models for LLM I/O. Keep them separate.
- One bad item must never abort a batch. Record the error on the row and continue.

## Testing rules

| Rule | Why |
|---|---|
| Unit tests never hit the network: use `respx` | Deterministic, fast, CI-safe |
| Fixtures are **synthetic**, never copied from real sites | The repo is public; scraped content is copyrighted |
| Fix a bug with a regression test first | Undocumented APIs change; tests document their quirks |
| LLM-dependent tests are marked `@pytest.mark.llm` and skipped in CI | CI has no Ollama |
| Test behaviour, not implementation | e.g. "a second ingest doesn't refetch", not "calls X twice" |

## LLM and prompt practices (M2+)

- Prompts live in code (`kb/prompts.py`, including tool descriptions) and are versioned in
  git. No output templates or examples in the agent prompt (owner decision). Each change gets a
  golden test showing what it fixes.
- Structured output for anything code acts on: a JSON schema plus validation (answers,
  labels, citations). The agent's reply is free
  prose by design (ADR 0011, 0013): code reads whether it called tools and checks its quotes
  (`kb.answer.check_quotes`); unverified spans lose their quote marks, and the reply is
  shown even with none verified (ADR 0015).
- Temperature 0 for answers. Record the model (and embedding model) on every derived row.
- Check in code everything that can be checked: quote is a substring of the source, label is
  a valid enum, player is in the club's roster. Don't trust the model to self-check.
- Trace runs with Langfuse when debugging prompts (`infra/langfuse/up.sh`).

## Adding a club

1. Check the club site's `robots.txt` and fetch one article manually (never a
   `*.cms.admin.*` API).
2. Add its RSS feed or news sitemap to `CLUB_SITES` in `sources/club_sites.py` (ADR 0016),
   with a synthetic test if the format is new.
3. Run `uv run fpl ingest <SHORT>` and check its report (discovered / new / failed).
4. If trafilatura output is poor, add a per-domain extractor plus a synthetic test.
5. Add its squad page and parser to `SQUAD_PAGES` in `sources/club_squads.py` (shirt numbers),
   with a synthetic test.
6. Update the club tables in [docs/data-sources.md](docs/data-sources.md).

## Decisions

If a change is expensive to reverse or not obvious from the code, add an ADR in
[docs/adr/](docs/adr/).

## Never commit

`.env`, `data/` (database, raw HTML, audio, images), `infra/langfuse/.env`, or any scraped
content. `.gitignore` covers these; check `git status` before committing.
