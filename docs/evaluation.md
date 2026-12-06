# Evaluation

A wrong "available" costs an FPL manager points, so answer quality is measured, not assumed.
There is no extraction step (ADR 0007): what's evaluated is retrieval and the cited answer.

## Layers

| Layer | What it checks | Runs | Since |
|---|---|---|---|
| Unit tests | Parsing, paging, HTTP politeness, idempotency | CI, every push | M0 |
| Retrieval eval | 30 queries (22 player, 8 club-wide) with articles labelled relevant by hand, by URL, on the local database (`evals/retrieval_labels.json`) → precision, recall, MRR at k for the agent's `retrieve` and search ablations (`evals/run_retrieval_eval.py`). Articles ingested after the labelling date count as not relevant | On demand, after retrieval or ingest changes | M5 (2026-12-06) |
| Golden answer tests | Synthetic articles + question → expected label and cited source (`tests/test_golden.py`); the agent loop itself has only offline tests with a scripted model so far | Locally (needs Ollama), `pytest -m llm` | M2b |
| Guardrails in code | Every quote in an answer is a verbatim substring of its cited source (`kb/answer.py`); label is a valid enum (JSON schema); in chat quoted spans are checked silently (`check_quotes`: unverified spans lose their quote marks); labels are only checked in `fpl brief` (JSON) | Every answer | M2b, M5 |
| Manual weekly review | Our labels vs. the actual line-ups | By hand, each gameweek | M3 |
| Chat eval set | 30 fixed questions across scenarios (`evals/chat_questions.json`) run through the agent as `fpl chat` runs it (`evals/run_chat_eval.py`); outputs saved to `data/evals/<date>/` (local, scraped text) and graded by hand | On demand, after agent/prompt/retrieval changes | M5 |
| Eval set | Hand-labelled real articles (kept locally, not committed) → precision/recall per label | `evals/`, on demand | M7 |

## Runs

- [2026-12-01: 30-question chat set](evaluation-2026-12-01.md): player, club-wide, names,
  follow-ups, two clubs, other competition, non-English, out of scope. Run 1: 9 ✅, 12 ⚠️,
  9 ❌ (FPL notes overflowing the evidence cap in 14 of 29). Run 2 after its fixes: 18 ✅,
  12 ⚠️, 0 ❌, 19 of 19 player statuses right; language and quote-mark rules had no effect.

- [2026-11-25: agent chat across all 20 clubs](evaluation-2026-11-25.md): 3-question
  sequences, hand-checked. 27 of 28 shown answers had the right status; half withheld.

## Golden tests (M2b)

- Fixtures are **synthetic**: written in the style of club articles, never copied from them.
- Each case gives the articles (with dates), a question and the expected `(player, label)`
  plus the source the answer must cite. Asserting on exact quotes is brittle; checking each
  quote is a substring of its source is enough.
- Include hard cases: hedged language ("we'll assess him"), negation ("not yet fit"),
  an older article contradicted by a newer one (latest must win), several players in one
  sentence, players from other clubs or national teams, same surnames.
- Pin the model, embedding model and temperature (0), and record them with each run so
  results stay comparable across model changes.

## Manual review protocol (from M3)

After each gameweek's line-ups are announced:

1. Ask `fpl chat` about the club's players before the deadline and keep its output (answers
   are not stored).
2. For every player labelled `out` / `doubtful` / `available`, mark whether they were in the
   squad, started, or were absent.
3. Log the results in `evals/review-<gameweek>.md` (local), and note systematic errors such as
   "hedged quotes labelled `out`".
4. Turn each systematic error into a golden test before changing the prompt or retrieval.
5. Compare with FPL's notes (`fpl_status` history) as a second reference, remembering they
   can be wrong too.

Metrics to track: label accuracy, `doubtful` hit rate (how often doubtful players miss out),
and false `available` (the most costly error).
