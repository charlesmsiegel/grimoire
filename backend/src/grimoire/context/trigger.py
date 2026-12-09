"""Deterministic lore triggering: whole-word key matching over audience-visible text (031).

Invisible format characters (Unicode ``Cf``: soft hyphen, zero-width space and joiners, bidi marks)
are dropped first, then text is NFKC-normalized and casefolded and split into word runs: maximal
runs of letters, marks, digits and connector punctuation (``L*``, ``M*``, ``N*`` and ``Pc``). A key
matches a whole word sequence wherever it occurs: ``ash`` does not match ``ashen``, ``Black-Eyed``
matches ``black eyed``, ``C-3PO`` matches ``c 3po``, and ``Mara's`` contains the word ``mara``.
Combining marks stay inside their word, so a Devanagari or Arabic word with marks is one word;
compatibility forms fold (fullwidth ``ＦＥＲＲＹ`` is ``ferry``); a soft hyphen inside a word does not
split it; and the dot that casefolding leaves on a Turkish dotted capital I is dropped, so
``İstanbul`` matches ``istanbul``. No model, no stemming, no embeddings: the same texts and keys
always give the same answer.

**Cost:** ``SceneWords.prime`` takes a batch of keys, hashes them into one small table per key
length, and makes one rolling-hash pass over the texts per length: time is the texts' words times
the distinct key lengths asked, plus the keys, and a length's pass stops once all its keys are
found; memory is the texts' words plus the keys, never a table of every window, and the character
tables behind ``words`` start over past ``_TABLE_LIMIT`` code points.

**Limits:** scripts written without spaces (Chinese, Japanese, Thai) form one word run per stretch
of text, so a key there matches only a whole run; likewise a Korean noun with a particle attached
(``서울에서``) is one word, which the bare noun does not match. Segmentation is a later milestone.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

_DOT_ABOVE = "̇"  # what casefold leaves after the i of a dotted capital I
_ASCII_WORD = re.compile(r"[a-z0-9_]+")
#: the rolling hash: a Mersenne prime modulus and a fixed base, so the answer never depends on a seed
_MODULUS = (1 << 61) - 1
_BASE = 1_000_003


_TABLE_LIMIT = 1 << 16  # code points a lookup table remembers before it starts over


class _WordTable(dict[int, str | None]):
    """A ``str.translate`` table filled on demand: a word character stays, a format character goes,
    anything else becomes a space. Each code point is classified once, then looked up in C; the
    table starts over past ``_TABLE_LIMIT`` entries, so hostile text cannot grow it for good."""

    def __missing__(self, point: int) -> str | None:
        if len(self) >= _TABLE_LIMIT:
            self.clear()
        char = chr(point)
        category = unicodedata.category(char)
        value = None if category == "Cf" else char if category[0] in "LMN" or category == "Pc" else " "
        self[point] = value
        return value


class _FormatTable(dict[int, str | None]):
    """Like ``_WordTable``, but only deletes format characters and keeps everything else."""

    def __missing__(self, point: int) -> str | None:
        if len(self) >= _TABLE_LIMIT:
            self.clear()
        value = None if unicodedata.category(chr(point)) == "Cf" else chr(point)
        self[point] = value
        return value


_TABLE = _WordTable()
_FORMAT = _FormatTable()


def words(text: str) -> tuple[str, ...]:
    """The normalized word sequence of ``text``."""
    if text.isascii():  # the common case: NFKC and casefold are plain lowercasing here
        return tuple(_ASCII_WORD.findall(text.lower()))
    # format characters go first, so an accent or a jamo after one still composes with its base
    folded = unicodedata.normalize("NFKC", text.translate(_FORMAT)).casefold().replace("i" + _DOT_ABOVE, "i")
    return tuple(unicodedata.normalize("NFKC", folded).translate(_TABLE).split())


def key_words(key: str) -> tuple[str, ...]:
    """``words`` for a lore key. ``LoreEntry`` computes it once per key and keeps it."""
    return words(key)


class SceneWords:
    """Several audience-visible texts, indexed once for many key lookups.

    Each text is matched on its own, so a two-word key never spans the end of one text and the start
    of the next. Words become ids. ``prime`` answers a batch of keys at once: the keys are hashed
    into one table per length, then each text is rolled over once per length, and every hash hit is
    confirmed against the window itself, so a collision costs a comparison, never a wrong answer.
    Answers are remembered; a key asked outside a batch is primed on its own.
    """

    def __init__(self, texts: Iterable[str], *, literal_text: str | None = None) -> None:
        self._ids: dict[str, int] = {}
        self._texts: list[list[int]] = []
        # The trusted caller supplies just the original current-turn input it can attribute.
        # Longer or unavailable windows stay pending instead of matching the rendered history.
        if isinstance(literal_text, str) and len(literal_text) <= 100_000:
            self._literal_text = literal_text
        for text in texts:
            self._texts.append([self._ids.setdefault(word, len(self._ids) + 1) for word in words(text)])
        self._seen: dict[tuple[str, ...], bool] = {}

    @staticmethod
    def _hash(ids: list[int] | tuple[int, ...]) -> int:
        value = 0
        for item in ids:
            value = (value * _BASE + item) % _MODULUS
        return value

    def prime(self, sequences: Iterable[tuple[str, ...]]) -> None:
        """Answer every normalized key in ``sequences`` that is not yet known, in one pass per length."""
        pending: dict[int, dict[int, dict[tuple[int, ...], tuple[str, ...]]]] = {}
        answers: dict[tuple[str, ...], bool] = {}  # written to _seen only once the batch is answered
        for wanted in sequences:
            if wanted in self._seen or wanted in answers:
                continue
            answers[wanted] = False
            if not wanted or any(word not in self._ids for word in wanted):
                continue
            ids = tuple(self._ids[word] for word in wanted)
            pending.setdefault(len(ids), {}).setdefault(self._hash(ids), {})[ids] = wanted
        for size, by_hash in pending.items():
            top = pow(_BASE, size - 1, _MODULUS)
            for sequence in self._texts:
                if not by_hash:
                    break
                if len(sequence) < size:
                    continue
                value = self._hash(sequence[:size])
                for start in range(len(sequence) - size + 1):
                    if start:
                        value = ((value - sequence[start - 1] * top) * _BASE + sequence[start + size - 1]) % _MODULUS
                    group = by_hash.get(value)
                    if group is None:
                        continue
                    wanted = group.pop(tuple(sequence[start:start + size]), None)
                    if wanted is not None:
                        answers[wanted] = True
                        if not group:
                            del by_hash[value]
                            if not by_hash:
                                break  # every key of this length is found
        self._seen.update(answers)

    def count(self, sequences: Iterable[tuple[str, ...]]) -> int:
        """How many distinct normalized keys occur (primed first if needed)."""
        distinct = tuple(dict.fromkeys(sequences))
        self.prime(distinct)
        return sum(1 for wanted in distinct if self._seen[wanted])

    def literal_hits(self, keys: Iterable[str]) -> int:
        """Apply V1's literal Unicode word boundaries to each visible input independently."""
        text = getattr(self, "_literal_text", "")
        if not text:
            return 0
        hits = 0
        for key in dict.fromkeys(keys):
            pattern = re.compile(rf"\b{re.escape(key)}\b", re.IGNORECASE)
            hits += pattern.search(text) is not None
        return hits

    def contains(self, key: str) -> bool:
        """Whether ``key``'s words occur contiguously in one of the texts."""
        return self.count((key_words(key),)) == 1

    def hits(self, keys: Iterable[str]) -> int:
        """How many distinct keys occur. Keys that normalize alike (``Ferry``, ``ferry``) count once."""
        return self.count(key_words(key) for key in keys)


__all__ = ["SceneWords", "key_words", "words"]
