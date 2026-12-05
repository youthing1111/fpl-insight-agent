"""Find which of a club's current players a text mentions (questions, chunks)."""

import re
from collections import Counter

from fpl_agent.db.models import Player
from fpl_agent.text import fold


def _web(p: Player) -> str:
    return fold(p.web_name).split(".")[-1].strip()


def _keys(p: Player, surname_counts: Counter, web_counts: Counter) -> set[str]:
    first = fold(p.first_name).split()
    last = fold(p.second_name).split()
    keys = {fold(f"{p.first_name} {p.second_name}")}
    if web_counts[_web(p)] == 1:
        keys.add(_web(p))
    if first and last:
        keys.add(f"{first[0]} {last[-1]}")
    if last and surname_counts[last[-1]] == 1:
        keys.add(last[-1])
    return {k for k in keys if len(k) >= 4}


def player_patterns(players: list[Player]) -> dict[int, re.Pattern[str]]:
    """{player id: regex over folded text}. Full name, first + last word, and `web_name` or
    the surname alone only when no other of `players` shares it."""
    surnames = Counter(fold(p.second_name).split()[-1] for p in players if p.second_name.strip())
    webs = Counter(_web(p) for p in players)
    out = {}
    for p in players:
        keys = _keys(p, surnames, webs)
        if keys:
            alt = "|".join(sorted(map(re.escape, keys), key=len, reverse=True))
            out[p.id] = re.compile(rf"\b({alt})\b")
    return out


def mentioned(text: str, patterns: dict[int, re.Pattern[str]]) -> list[int]:
    folded = fold(text)
    return [pid for pid, rx in patterns.items() if rx.search(folded)]
