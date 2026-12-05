# Evaluation: agent chat across all 20 clubs (2026-11-25)

A first end-to-end run of `fpl chat`'s agent (ADR 0011, 0013) on every club: one 3-question
follow-up sequence per club, each answer checked by hand against the excerpts it cites and
FPL's status notes. Raw outputs stay local (they contain scraped text); this report only
paraphrases them.

## Setup

| | |
|---|---|
| Model | `qwen3:8b`, thinking off, temperature 0, `num_ctx` 8192 |
| Retrieval | `qwen3-embedding:0.6b`, hybrid BM25 + vectors, reranker MiniLM-L-12, `FPL_RETRIEVE_K` 6 |
| History | tool calls and results kept, oldest whole turns dropped to fit the context (ADR 0013) |
| Data | `fpl ingest <club> --days 16` for all clubs (Chelsea ingested earlier, same window) |
| Path | `run_agent` exactly as `fpl chat` calls it (history, match note, kickoff, settings); the safety check was skipped, it doesn't change answers it lets through |
| Questions | per club: `is <A> fit?` → `how about <B>` → `and <C>?`. A and B: players FPL flags (one `out`, one `doubtful` where both exist), the ones the club's sources name most; C: the most-named player FPL lists as available. Chosen in code, not by hand |

Verdicts:

- **✅ correct**: answer shown, status right, every claim supported by a cited excerpt or FPL's note.
- **⚠️ flawed**: answer shown, status right, but a claim is wrong or unsupported.
- **❌ wrong**: answer shown with a wrong status or a false claim about availability.
- **🔒 withheld**: no verified quote, so the user sees "couldn't be verified". The raw reply's
  status is noted as right (✓) or wrong (✗).
- **⏭ no search**: the model answered from history without calling a tool; shown unchecked.

## Results

| Outcome | Count | Share |
|---|---|---|
| ✅ correct | 21 | 35% |
| ⚠️ flawed (status right) | 5 | 8% |
| ⏭ no search, content right | 1 | 2% |
| ❌ wrong, shown (⏭ no search) | 1 | 2% |
| 🔒 withheld, raw status right | 30 | 50% |
| 🔒 withheld, raw status wrong | 2 | 3% |

- **Of the 28 answers shown, 27 had the right status.** The one wrong status is the most
  costly kind: a doubtful player called available (Man Utd, Shaw).
- **Half the answers were withheld**, almost all with a correct status in the raw reply. The
  check blocked 2 that were wrong, at the cost of 30 that were right.
- **Withheld answers concentrate where the club's news is thin**: 23 of 32 come from the 10
  clubs with 0–4 stored sources, where only FPL's note is available (below).
- 58 of 60 questions searched first. Both misses were follow-ups (Man Utd).
- Speed (16 GB M2, warm): median 22.8 s per question, 29.5 s for clubs with news, max 34 s.
  Largest prompt 7,040 tokens, under the 8,192 window; no turn had to be dropped.

## Per club

| Club | Sources | Q1 (A) | Q2 (B) | Q3 (C) |
|---|---|---|---|---|
| ARS | 12 | ✅ Saka out | ⚠️ Raya doubtful | ✅ Gyökeres available |
| AVL | 67 | ✅ Onana out | ⚠️ Cash doubtful | ⚠️ McGinn available |
| BHA | 53 | ✅ Costinha out (suspended) | 🔒✓ Hadjam | 🔒✓ Groß |
| BOU | 2 | 🔒✓ J.Araujo | 🔒✓ Milosavljević | 🔒✓ Adams |
| BRE | 24 | ✅ Thiago out (suspended) | ✅ Collins out | 🔒✓ Janelt |
| CHE | 72 | ✅ James out | 🔒✓ Caicedo | ✅ Estêvão available |
| COV | 2 | 🔒✓ Amenda | 🔒✓ Awoniyi | 🔒✓ Bentley |
| CRY | 52 | ✅ Yeremy out (suspended) | 🔒✓ Mingueza | ✅ Richards available |
| EVE | 1 | 🔒✓ Tarkowski | 🔒✓ Alcaraz | 🔒✓ Armstrong |
| FUL | 2 | 🔒✓ Lecomte | 🔒✗ Smith Rowe | 🔒✓ Affengruber |
| HUL | 1 | 🔒✓ Ansah | ✅ Gyabi doubtful | 🔒✓ Ajayi |
| IPS | 1 | ✅ Davis doubtful | 🔒✓ Akpom | 🔒✓ Button |
| LEE | 4 | ⚠️ Mateo Joseph out | 🔒✓ Calvert-Lewin | ✅ Okafor available |
| LIV | 9 | ✅ Bradley out | ✅ Gakpo out | ✅ Ngumoha available |
| MCI | 81 | 🔒✓ Semenyo | 🔒✗ Enzo | 🔒✓ Haaland |
| MUN | 77 | ⚠️ Baleba out | ⏭❌ Shaw | ⏭ Fernandes available |
| NEW | 1 | ✅ Joelinton out | 🔒✓ Hall | ✅ Livramento available |
| NFO | 1 | 🔒✓ Dominguez | ✅ Hudson-Odoi out | 🔒✓ Aina |
| SUN | 0 | 🔒✓ Ballard | 🔒✓ Brobbey | 🔒✓ Ahoka |
| TOT | 31 | ✅ Mudryk out | ✅ Sávio doubtful | 🔒✓ Williams-Barnett |

Only Liverpool's sequence was fully correct end to end. Chelsea's was 2/3: its middle
question was withheld by a check bug (below).

## Errors, by cause

### 1. Withheld correct answers (30): mostly fixable in code

| Cause | Count | Example |
|---|---|---|
| No verbatim quote at all, typically FPL-only answers ("FPL lists him as available") | 18 | all of Sunderland, Ipswich, most of Bournemouth and Coventry |
| Quoted the FPL line **as the tool shows it**, which differs from the note's stored text | 8 | Everton, Fulham, Hull, Crystal Palace (Mingueza) |
| **Quote check bug**: a quote ending in a comma (`…," said X`) fails, because only a trailing `.` is stripped | 3 | Chelsea (Caicedo), Leeds (Calvert-Lewin), Man City (Enzo) |
| Quoted an article's title (titles aren't part of the checked text) | 1 | Man City (Haaland) |
| Quote not verbatim (reworded or merged) | 2 | Man City (Semenyo), Newcastle (Hall) |

Two of these are bugs, not model behaviour: `kb.answer.quote_in_source` should strip trailing
`,;:` like `.`, and `retrieve` should show an FPL note in exactly the text the check verifies
against. The 18 "no quote" cases are a design question: with no club news, FPL's note is
the only evidence, and the model doesn't treat it as something to quote.

### 2. Statements moved to the wrong match (3 ⚠️)

The model attaches a statement to the *next* Premier League match although the source is
about another one: a player ruled out of the last match (Aston Villa, Cash), a line-up for a
European game (Aston Villa, McGinn), and a midweek Champions League absence described as
still to come after it was played (Arsenal, Raya). The match note only knows Premier League
fixtures (FPL `/fixtures/`), so European and cup games are invisible to it.

### 3. Follow-ups answered from history (2 ⏭)

Man Utd's first question returned excerpts that also mentioned Shaw and Fernandes. The model
answered both follow-ups from those old tool results without searching, so nothing was
checked. Fernandes's answer happened to be right. Shaw's said **available** and claimed FPL
lists him as fit, while FPL lists him doubtful (75%) and the club only says he is back in
training with his start undecided. This is the failure ADR 0013 already lists as open for
long chats; it also happens in short ones when the first search covered the next player.

### 4. Unsupported claims (2 ⚠️)

Man Utd (Baleba): two details about his training and an assessment not in any excerpt.
Leeds (Mateo Joseph): the tool's internal header text ended up in the shown answer.

### 5. Wrong person (1 🔒✗)

At Man City, "how about Enzo" was answered about the manager, Enzo Maresca, not the player
Enzo Fernández, although `retrieve` had matched the player and returned his FPL note. The
quote check blocked it only because of the comma bug; fixing that bug alone would let this
wrong answer through.

## Data coverage

Ten clubs had 0–4 usable sources, so their answers can only restate FPL's notes (see
[data-sources.md](data-sources.md), "First ingest of all clubs"): trafilatura extracts no
text from four club sites (Bournemouth, Everton, Fulham, Nottingham Forest), five clubs'
PL feeds returned only 8–13 items (Coventry, Hull, Leeds, Newcastle, Sunderland), and the
men's-first-team filter excluded 43 of Ipswich's 49 items, which needs checking for false
exclusions. That's an ingestion problem, not an answer problem, but it drives most withheld
answers.

## Recommendations, by expected effect

1. **Fix the two check bugs** (trailing `,;:` in quotes; FPL note shown as its stored text):
   on this run's replies that's 11 withheld answers shown instead, 10 correct and the Enzo
   mix-up (so do 2 with it).
2. **Resolve player names before answering**: the question is about a player; a name that
   also matches staff (Enzo) needs the player's full name in the prompt or tool result.
3. **Decide how FPL-only answers are evidenced** (owner decision): allow citing an FPL note
   by `[n]` without a verbatim quote, or ask the model to quote the note's words. Affects 18
   withheld answers, all with the right status.
4. **Follow-ups without a search**: reconsider a code check on replies that used no tool
   (declined so far). One of two such answers was the run's only wrong status.
5. **Other competitions in the match note**: club-site fixtures or the PL content API, so
   European and cup games aren't mistaken for the next league match.
6. **Ingestion**: per-club extractors for the four sites that yield no text; check the
   Ipswich exclusions.

Rerun this evaluation after each change and compare: same clubs, same selection rule.
