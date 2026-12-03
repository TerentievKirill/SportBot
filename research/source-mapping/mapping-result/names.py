"""Name keys for candidate generation and explicitly reviewed aliases."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
import unicodedata


_RUSSIAN_TO_LATIN = {
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "g",
    "д": "d",
    "е": "e",
    "ё": "yo",
    "ж": "zh",
    "з": "z",
    "и": "i",
    "й": "y",
    "к": "k",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ф": "f",
    "х": "kh",
    "ц": "ts",
    "ч": "ch",
    "ш": "sh",
    "щ": "shch",
    "ъ": "",
    "ы": "y",
    "ь": "",
    "э": "e",
    "ю": "yu",
    "я": "ya",
}


def normalize_name(text: str) -> str:
    """Fold case, Latin accents and separators while retaining every token."""
    folded = unicodedata.normalize("NFD", text.casefold())
    parts = []
    after_latin_letter = False
    for character in folded:
        if unicodedata.category(character).startswith("M"):
            if not after_latin_letter:
                parts.append(character)
            continue
        after_latin_letter = unicodedata.name(character, "").startswith("LATIN ")
        parts.append(character if character.isalnum() or character in "+&" else " ")
    return unicodedata.normalize("NFC", " ".join("".join(parts).split()))


def _romanize_token(token: str) -> str | None:
    has_russian = any(character in _RUSSIAN_TO_LATIN for character in token)
    has_latin = any("a" <= character <= "z" for character in token)
    if has_russian and has_latin:
        return None
    output = []
    for character in token:
        if character in _RUSSIAN_TO_LATIN:
            output.append(_RUSSIAN_TO_LATIN[character])
        elif character.isascii() and (character.isalnum() or character in "+&"):
            output.append(character)
        else:
            return None
    return "".join(output) or None


def transliterated_name(text: str) -> str | None:
    """Return a secondary exact key using one deterministic Russian transliteration."""
    tokens = normalize_name(text).split()
    parts = [_romanize_token(token) for token in tokens]
    if not parts or None in parts:
        return None
    return " ".join(part for part in parts if part is not None)


def cross_script_equal(left: str, right: str) -> bool:
    """Compare transliterations only when exactly one name contains Russian letters."""
    left_is_russian = any(character in _RUSSIAN_TO_LATIN for character in left.casefold())
    right_is_russian = any(character in _RUSSIAN_TO_LATIN for character in right.casefold())
    if left_is_russian == right_is_russian:
        return False
    left_key = transliterated_name(left)
    return left_key is not None and left_key == transliterated_name(right)


@dataclass(frozen=True)
class NameAlias:
    kind: str
    sport: str
    context: tuple[str, ...]
    canonical: str
    variants: tuple[str, ...]


class NameAliases:
    """Resolve approved name variants within their exact entity and context scope."""

    def __init__(self, aliases: Iterable[NameAlias] = ()) -> None:
        self._names: dict[tuple[str, str, tuple[str, ...], str], str] = {}
        for alias in aliases:
            self._register(alias)

    def _register(self, alias: NameAlias) -> None:
        canonical = normalize_name(alias.canonical)
        for name in (alias.canonical, *alias.variants):
            normalized = normalize_name(name)
            if not normalized or not canonical:
                raise ValueError("An alias requires nonempty names")
            key = (alias.kind, alias.sport, alias.context, normalized)
            if key in self._names and self._names[key] != canonical:
                raise ValueError(f"Conflicting aliases for {name!r} in {alias.context!r}")
            self._names[key] = canonical

    def resolve(self, text: str, *, kind: str, sport: str, context: tuple[str, ...]) -> str:
        normalized = normalize_name(text)
        return self._names.get((kind, sport, context, normalized), normalized)
