"""Small text helpers shared by filters and name matching."""

import unicodedata


def fold(text: str) -> str:
    """Casefold and strip accents (Estêvão → estevao)."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()
