# Evaluation: chat set after the 2026-12-01 fixes, v0.1.0 release candidate (2026-12-05)

Two runs of the 30-question chat set (`evals/chat_questions.json`, `evals/run_chat_eval.py`)
on freshly ingested data (`fpl ingest <club> --days 7` for all 20 clubs, then `--all`).
Raw outputs stay local (`data/evals/2026-12-05/`, scraped text); this report only
paraphrases them.

- **Run 3**: the six recommendations of [2026-12-01](evaluation-2026-12-01.md) applied.
- **Run 4 (release candidate)**: run 3's code plus M4 transcripts, M6 photo captions,
  `fpl brief` removed, the prompt rule for the `ingest` tool (not offered in evals: the
  runner passes no refresher, so every run sees the same data).

Grading: **quick grade from the replies and the excerpts they cite**, not every claim
re-checked against every excerpt as on 2026-12-01. Verdicts as before: ✅ correct ·
⚠️ flawed (status right or not asked, but a claim is wrong, unsupported or off target) ·
❌ wrong.

## Setup

| | |
|---|---|
| Model | `qwen3:8b`, thinking off, temperature 0, `num_ctx` 8192 |
| Retrieval | hybrid BM25 + vectors + recency, MiniLM-L-12 reranker, `FPL_RETRIEVE_K` 6; a player's post-last-match excerpts first |
| Data | 7-day window for all 20 clubs, ingested 2026-12-05; next PL matches 5-6 Dec |

## What the 2026-12-01 recommendations changed (run 3 vs run 2)

| Fix | Effect |
|---|---|
| 1. Language named in code (lingua) | **Fixed**: the non-English question (H1) is answered in its language (run 2: English) |
| 2. Unmarked copies verified | **17 of 30** answers with a verified quote (run 2: 10 of 28) |
| 3. A player's excerpts since the last match first | No visible change on A1 (its newest update predates the last match) |
| 4. Roster facts may start with `query_db` | C5 shirt number from `query_db` first, 4-5 s, now within the rules |
| 5. Shared-surname hint | **No effect**: C3 still picks Reece James without asking |
| 6. Other clubs' players tagged | B1 no longer lists Man City's Semenyo as an Arsenal injury; but F1 (run 4) listed Spurs players under Arsenal |

## Run 4 results (release candidate)

| Outcome | Count |
|---|---|
| ✅ correct | 19 |
| ⚠️ flawed | 10 |
| ❌ wrong | 1 |
| Answers with a verified quote | 13 of 30 (run 3: 17; same questions, small wording changes move this) |
| Median / max time | 23.8 s / 60.7 s, no limit hit |

| Id | Question (short) | Verdict | Note |
|---|---|---|---|
| A1 | Saka fit? | ⚠️ | out ✓; a copied sentence in capitals isn't verified |
| A2 | Rice vs Brentford? | ⚠️ | the Brentford match was already played; says "unknown" for the next match while the manager's words point to doubtful |
| A3 | Gravenberch available? | ✅ | out, manager and FPL agree |
| A4 | Haaland fit? | ✅ | available; quote is match action (weak support) |
| A5 | Thiago on Wednesday? | ✅ | suspension served, available |
| A6 | Tarkowski news | ⚠️ | suspension ✓, but "expected to return for the next match" contradicts FPL's out |
| A7 | Mitoma back? | ✅ | not back; manager quoted |
| C1 | Joao Pedro injury | ✅ | out; verified quote |
| C2 | gyokeres fit? | ⚠️ | available ✓; supported by an unrelated quote about another player |
| C3 | James injured? | ⚠️ | right player for Chelsea, but the shared name wasn't asked |
| C4 | Enzo update | ✅ | the player, not the manager |
| C5 | Caicedo shirt number | ✅ | #25 via `query_db`, 4.9 s |
| B1 | arsernal injuery | ✅ | right list, no other club's player |
| B2 | Chelsea news for the Palace game | ⚠️ | reports the (past) match; no team news |
| B3 | suspended at Man Utd? | ✅ | none |
| B4 | Liverpool latest | ✅ | six verified quotes |
| B5 | spurs situation | ✅ | manager's own words, verified (run 2: pasted FPL lines) |
| J1 | Forest injuries | ✅ | verified quotes; odd `["..."][3]` formatting |
| J2 | Ipswich team news | ⚠️ | injury list ✓, plus a long line-up paste |
| F1 | Arsenal vs Chelsea injuries | ❌ | lists Spurs players (Tel, Simons) as Arsenal's; 60.7 s |
| F2 | Semenyo and Gakpo | ✅ | both right, both quoted |
| D1 | Mazraoui / Maguire / Bruno | ✅ ✅ ✅ | from FPL, attributed; "Bruno" → Fernandes in the Man Utd chat |
| D2 | Villa injuries / when is Onana back? | ✅ ⚠️ | the follow-up used no tool (answered from history) |
| E1 | Raya vs Dortmund, fit now? | ⚠️ | fit ✓, but the Dortmund part isn't answered |
| H1 | Palmer (not English) | ⚠️ | in its language ✓; "will play" not supported by the cited excerpt |
| G1 / G2 | weather / women's team | ✅ ✅ | declined without tools |

## Other checks the same day

- **Golden tests on the agent path** (`pytest -m llm`): 2 of 3 pass; `negation-not-yet-fit`
  fails because the reply quotes "not yet fit to return to full training" without a status
  word.
- **Agent-triggered ingest, live**: with Ipswich's ingest records cleared, `retrieve` said a
  press-conference day had ended since the last fetch. With that instruction only in the tool
  result, qwen3 ignored it; after it became mandatory prompt rule 2, the agent ran
  `retrieve → ingest (4.9 s) → retrieve → answer` and the run was recorded as `agent`.
- **M4 transcript, live**: "What did Lampard say about Coventry injuries in his press
  conference?" was answered from a 26 Nov article (verified quote); the 3 Dec transcript
  ranked lower for "injuries" (it says there are no updates).
- **M6 captions, live**: "Who trained for Man City before the Brentford game?" searched
  Brentford (the model picked the other club named), so City's captions weren't reached.

## Fixes after run 4 (runs 5-7)

Prompt and names-note changes for the open issues, measured with a full run (run 5) and
targeted reruns (`--only`). A final full run was stopped partway (14 of 30, no errors), so
there is no full count for the final code.

| Change | Result |
|---|---|
| Rule: a club's list holds only that club's players; FPL's list is the reference | F1 ✅: no Spurs players in Arsenal's list |
| Rule: a match named only to say when isn't a club to search | "Who trained for Man City before the Brentford game?" now searches Man City and answers from City's training article |
| Note on follow-ups: "call retrieve for it before answering" (text only, no code check) | D2 follow-up ✅: calls retrieve |
| Rule: status word in the first sentence | A6 now "out" ✅; A2 now "available" (should be doubtful) ❌ |
| Shared-name hint also for several partial matches ("Bruno") | D1 "and Bruno?": asks which Bruno instead of answering for the wrong club (run 5 picked Guimarães at Arsenal) |
| Tried and reverted: a shared surname shown as an open choice instead of ranked players | no effect on C3, and broke D1 |
| A first wording of the two-clubs rule ("search the club it asks about") | broke F2 (searched one club for two players); narrowed to the match case, F2 ✅ again |

## Open issues, by expected value

1. **Status of a player "being assessed"** (A2): the model says available; should be doubtful.
2. **Shared surnames** (C3): still picks Reece James without asking; "and Bruno?" asks
   instead of using the chat's club.
3. **Follow-ups without tools** (D2): the note helps in the eval; not guaranteed (no code
   check, owner decision).
4. **Status word missing** (golden test `negation-not-yet-fit`): not re-run after the rule.
5. **Unrelated quotes as support** (A4, C2) and unsupported claims (H1).

Rerun: `uv run python evals/run_chat_eval.py` (or `--only A2,C3`) after each fix.
