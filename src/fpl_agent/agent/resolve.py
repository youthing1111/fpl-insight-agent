"""Which players and clubs a question names, found in code before the agent runs (ADR 0017).

The 8B model guessed clubs on its own (Caicedo searched at Spurs, "Who is injured?" answered
for Arsenal), so the names are looked up here, against the current roster of every club, and
the findings are appended to the question the agent sees. Nothing is enforced: the agent
reads them and picks its tool arguments.

- exact: a name key of a current player (`kb.entities`) or a club name / alias.
- close: one word (or two, for full names) within `CUTOFF` similarity of a name key
  ("brenford" → Brentford, "fernandez" → Fernandes); only words of `MIN_FUZZY` letters or
  more, so short common words ("news", "fit") never count.
- partial: a word that starts the names of a few players ("cai" → Caicedo, Cairney, Cairns).
"""

import re
from dataclasses import dataclass
from difflib import SequenceMatcher
from itertools import pairwise

from fpl_agent.db.models import Player, Team
from fpl_agent.kb.retrieve import _STOP
from fpl_agent.text import fold

CUTOFF = 0.85  # 0.94 "brenford"/"brentford"; "news"/"neves" is 0.67
MIN_FUZZY = 5  # letters; shorter words are only matched exactly
MAX_PLAYERS = 8
MAX_PARTIAL = 4  # a partial word fitting more players than this says nothing


@dataclass
class Found:
    name: str  # what it is: "Moisés Caicedo Corozo (Caicedo)" or "Brentford"
    club: Team
    how: str  # "exact", "close to 'brenford'", "partial 'cai'"
    player_id: int | None = None


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"\w+", fold(text)) if w not in _STOP]


def _similar(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def _close(grams: list[str], keys: list[str]) -> tuple[str, float] | None:
    """The question n-gram closest to any of `keys`, if within CUTOFF."""
    best = None
    for g in grams:
        if len(g.replace(" ", "")) < MIN_FUZZY:
            continue
        for k in keys:
            if abs(len(g) - len(k)) > 3:
                continue
            r = _similar(g, k)
            if r >= CUTOFF and (best is None or r > best[1]):
                best = (g, r)
    return best


def _player_keys(p: Player) -> list[str]:
    last = fold(p.second_name).split()
    keys = {fold(p.web_name).split(".")[-1].strip(), fold(f"{p.first_name} {p.second_name}")}
    if last:
        keys.add(last[-1])
        if p.first_name.strip():
            keys.add(f"{fold(p.first_name).split()[0]} {last[-1]}")
    return [k for k in keys if len(k) >= 4]


def find_names(text: str, toolbox) -> tuple[list[Found], list[Found]]:
    """(players, clubs) the text names, best first. `toolbox` is the agent's `Toolbox`: its
    current players, name patterns and club names for every club."""
    folded = fold(text)
    clubs: list[Found] = []
    taken: set[str] = set()  # words a club or player already accounts for
    for t in toolbox.teams:
        if m := toolbox.club_names[t.id].search(folded):
            clubs.append(Found(t.name, t, "exact"))
            taken |= set(m.group().split())
    words = [w for w in _words(text) if w not in taken]
    grams = words + [f"{a} {b}" for a, b in pairwise(words)]
    if not clubs:
        for t in toolbox.teams:
            keys = [k for k in toolbox.club_keys[t.id] if len(k) >= MIN_FUZZY]
            if hit := _close(grams, keys):
                clubs.append(Found(t.name, t, f"close to {hit[0]!r}"))
                taken |= set(hit[0].split())

    by_id = {p.id: p for p in toolbox.players}
    players: list[Found] = []
    spans: list[str] = []

    def add(pid: int, how: str) -> None:
        if pid not in {f.player_id for f in players}:
            players.append(Found(_label(by_id[pid]), toolbox.team_of[pid], how, pid))

    for pid, rx in toolbox.patterns.items():  # unique league-wide
        if m := rx.search(folded):
            add(pid, "exact")
            spans.append(m.group())
    for t in toolbox.teams:  # unique in its club only ("Palmer", "James"), unless part of
        for pid, rx in toolbox.club_patterns[t.id].items():  # a longer exact match above
            m = rx.search(folded)
            if m and not any(m.group() in s for s in spans):
                add(pid, "exact, name shared")
    taken |= {w for s in spans for w in s.split()}
    grams = [g for g in grams if not set(g.split()) <= taken]
    scored = []
    for p in toolbox.players:
        if hit := _close(grams, _player_keys(p)):
            scored.append((hit[1], p.id, hit[0]))
    for _r, pid, g in sorted(scored, key=lambda s: -s[0]):
        add(pid, f"close to {g!r}")
    if not players:
        for word, cands in toolbox._partial(text, toolbox.players):
            if word not in taken and 1 <= len(cands) <= MAX_PARTIAL:
                for p in cands:
                    add(p.id, f"partial {word!r}")
    return players[:MAX_PLAYERS], clubs


def _label(p: Player) -> str:
    return f"{p.first_name} {p.second_name} ({p.web_name})"


def names_note(text: str, toolbox) -> str:
    """The findings in words, appended to the question for the agent."""
    players, clubs = find_names(text, toolbox)
    if not players and not clubs:
        return "[Names found by code in this message: no player or club.]"
    lines = ["[Names found by code in this message, best match first:"]
    lines += [f"- player {f.name}, {f.club.name} ({f.how})" for f in players]
    lines += [f"- club {f.name} ({f.how})" for f in clubs]
    # "James" (Reece or Daniel), "Bruno" (Fernandes or Guimarães): the model took the first
    # listed even when the chat was about the other's club (eval D1, 2026-12-05).
    open_name = ("exact, name shared", "partial")
    if sum(f.how.startswith(open_name) for f in players) > 1:
        lines.append(
            "A name shared by several players: unless the conversation settles which one, "
            "ask the user."
        )
    return "\n".join(lines) + "]"
