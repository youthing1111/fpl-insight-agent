"""The question's language, detected in code (offline, `lingua`) and named in the note the
agent reads last: "Reply in Spanish." is a stronger signal than "the language of the
message above", which qwen3:8b ignored (eval 2026-12-01, H1).

Player and club names are removed first: "Tarkowski news" reads as Polish (0.74) and
"Saka" as Spanish. Below `MIN_CONFIDENCE`, or when English wins, there's no named language
and the generic note stays: a short English question ("Is fit?") scores only 0.1-0.3.
"""

import re
from functools import cache

from lingua import Language, LanguageDetector, LanguageDetectorBuilder

from fpl_agent.text import fold

MIN_CONFIDENCE = 0.6  # English questions scored <= 0.64 English, others <= 0.41 any language
LANGUAGES = [
    Language.ENGLISH,
    Language.VIETNAMESE,
    Language.SPANISH,
    Language.FRENCH,
    Language.GERMAN,
    Language.PORTUGUESE,
    Language.ITALIAN,
    Language.DUTCH,
    Language.INDONESIAN,
    Language.THAI,
    Language.CHINESE,
    Language.JAPANESE,
    Language.KOREAN,
    Language.ARABIC,
    Language.TURKISH,
    Language.POLISH,
    Language.SWEDISH,
    Language.DANISH,
    Language.BOKMAL,
]
_NAMES = {Language.BOKMAL: "Norwegian"}


@cache
def _detector() -> LanguageDetector:
    return LanguageDetectorBuilder.from_languages(*LANGUAGES).build()


def name_words(toolbox) -> set[str]:
    """Folded words of every current player's names and every club's names and aliases."""
    words = {
        w
        for p in toolbox.players
        for w in re.findall(r"\w+", fold(f"{p.web_name} {p.first_name} {p.second_name}"))
    }
    return words | {w for keys in toolbox.club_keys.values() for k in keys for w in k.split()}


def reply_language(text: str, names: set[str]) -> str | None:
    """The question's language by name ("Spanish") when it's confidently not English."""
    rest = " ".join(w for w in text.split() if fold(re.sub(r"\W", "", w)) not in names)
    if not rest.strip():
        return None
    best = _detector().compute_language_confidence_values(rest)[0]
    if best.language == Language.ENGLISH or best.value < MIN_CONFIDENCE:
        return None
    return _NAMES.get(best.language, best.language.name.title())
