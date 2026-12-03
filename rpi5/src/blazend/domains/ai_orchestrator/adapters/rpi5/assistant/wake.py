"""Name / wake detection — reacting to "Jessica".

In the appliance the wake word fires from the audio path (`blazend-wake`,
openWakeWord). In the text prototype we detect the assistant's name at the
start of (or anywhere in) the transcript, matching the same bilingual names
the wake models use. See `configs/wake-word.yaml` and
`docs/product/02-PERSONA-AND-WAKE.md`.
"""

from __future__ import annotations

import re

# Bilingual address forms, mirroring the active wake models
# (jessica_en / jessica_pl) in configs/wake-word.yaml — INCLUDING the Polish
# phonetic spellings whisper actually writes ("Dżesika, włącz…"). Their
# absence meant strip_wake left the name in place; the chat fallback used to
# swallow that, the closed command list (2026-09-08) does not.
WAKE_NAMES: tuple[str, ...] = (
    "hej dżesiko",
    "hej dżesika",
    "hej jessico",
    "hej jessica",
    "dżesiko",
    "dżesika",
    "dzesika",
    "dziesika",
    "jessico",
    "jessica",
    "jess",
)

# Longest-first so "hej jessico" wins over "jessico"/"jess".
_ORDERED = sorted(WAKE_NAMES, key=len, reverse=True)


def _name_pattern(name: str) -> str:
    # Allow whitespace OR punctuation between words: ASR often writes
    # "Hej, Jessico" with a comma, so "hej jessico" must still match whole.
    return r"[\s,]+".join(re.escape(word) for word in name.split())


_WAKE_RE = re.compile(
    r"\b(" + "|".join(_name_pattern(n) for n in _ORDERED) + r")\b",
    re.IGNORECASE,
)


def is_wake(text: str) -> bool:
    """True if the transcript addresses the assistant by name."""
    return _WAKE_RE.search(text) is not None


def is_wake_fuzzy(text: str) -> bool:
    """:func:`is_wake`, plus ASR manglings of the name — whisper-small wrote
    Błazen's "Dżesika" as "Dezika" / "Dreszka" / "Dziecika" (jessica-ts,
    2026-10..12). A token close to a canonical form (difflib ≥ 0.7 on the
    folded text) counts. For EVIDENCE that Jessica was addressed, not for
    stripping — :func:`strip_wake` stays exact."""
    if is_wake(text):
        return True
    import difflib
    import unicodedata

    folded = "".join(
        c for c in unicodedata.normalize("NFKD", text.lower())
        if not unicodedata.combining(c)).replace("ł", "l")
    return any(
        len(tok) >= 5
        and difflib.SequenceMatcher(None, tok, canon).ratio() >= 0.7
        for tok in re.findall(r"\w+", folded)
        for canon in ("dzesika", "jessica")
    )


def strip_wake(text: str) -> str:
    """Remove a leading name + filler so the command can be routed.

    "Hej Jessico, jaka jest pogoda?" → "jaka jest pogoda?".
    If no name is present (or nothing follows it) the text is returned
    unchanged.
    """
    m = _WAKE_RE.search(text)
    if m is None:
        return text.strip()
    rest = (text[: m.start()] + " " + text[m.end():]).strip()
    rest = rest.lstrip(" ,.!?–-—:;").strip()
    return rest or text.strip()
