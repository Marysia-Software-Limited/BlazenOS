"""Commands as vectors (2026-12-21) — the RAG half of command recognition.

The regex fast path (Rust ``blazend-nlu``) stays first: exact, instant, and the
only door to system/destructive intents. When it misses, the brain asks this
index which commands the utterance is *closest in meaning* to:

* :class:`CommandIndex` — e5 vectors of example sentences per intent, seeded
  from ``configs/command-examples.yaml`` and grown nightly from real
  utterances that worked (``<state>/learning/command-examples.jsonl``).
* :class:`IntentMatcher` — the same first-match-in-file-order regex semantics
  as the Rust router, in Python, so an LLM-produced canonical command
  ("włącz trójkę") resolves to an intent WITH its parameters.
* :func:`decide` — the hybrid policy: a clear winner without parameters runs
  directly; anything unclear goes to the LLM with the candidates
  (:func:`llm_system_prompt`), which either names a command or just talks.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import numpy.typing as npt
import yaml


class _Embedder(Protocol):
    def embed(self, texts: list[str], *, kind: str = ...) -> list[list[float]]: ...


@dataclass(frozen=True)
class Hit:
    intent: str
    score: float
    example: str


@dataclass(frozen=True)
class Decision:
    """``kind``: ``direct`` (run ``intent``), ``llm`` (ask the LLM with
    ``candidates``) or ``chat`` (nothing command-like: just talk)."""

    kind: str
    intent: str = ""
    score: float = 0.0
    candidates: tuple[Hit, ...] = ()


@dataclass(frozen=True)
class HybridCfg:
    enabled: bool = False
    accept: float = 0.92     # best example must reach this to run directly
    margin: float = 0.03     # ...and lead the next intent by this much
    consider: float = 0.83   # candidates below this are not offered to the LLM
    top_k: int = 5

    @classmethod
    def from_config(cls, cfg: dict[str, Any] | None) -> HybridCfg:
        c = cfg or {}
        return cls(
            enabled=bool(c.get("enabled", False)),
            accept=float(c.get("accept", 0.92)),
            margin=float(c.get("margin", 0.03)),
            consider=float(c.get("consider", 0.83)),
            top_k=int(c.get("top_k", 5)),
        )


# -- regex router (mirror of domains/jessica-core/src/intent.rs) -------------


class IntentMatcher:
    def __init__(self, intents: list[dict[str, Any]]) -> None:
        self._intents: list[tuple[str, dict[str, list[re.Pattern[str]]]]] = []
        self.param_intents: set[str] = set()
        for it in intents:
            trig: dict[str, list[re.Pattern[str]]] = {}
            for lang, pats in (it.get("triggers") or {}).items():
                comp = []
                for p in pats or []:
                    try:
                        comp.append(re.compile(str(p), re.IGNORECASE))
                    except re.error:
                        continue
                    if "(?P<" in str(p):
                        self.param_intents.add(str(it["name"]))
                trig[str(lang)] = comp
            self._intents.append((str(it["name"]), trig))

    @classmethod
    def from_yaml(cls, path: Path) -> IntentMatcher:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return cls(list(data.get("intents", [])))

    def match(self, text: str, language: str = "pl", *,
              only: set[str] | None = None) -> tuple[str, dict[str, str]] | None:
        """First trigger hit in file order, like the Rust router; ``only``
        restricts the search to those intents."""
        t = text.strip()
        order = (language, "en" if language == "pl" else "pl")
        for name, trig in self._intents:
            if only is not None and name not in only:
                continue
            for lang in order:
                for rx in trig.get(lang, []):
                    m = rx.search(t)
                    if m:
                        return name, {k: v for k, v in m.groupdict().items()
                                      if v is not None}
        return None


# -- the vector index ---------------------------------------------------------


def load_examples(seed: dict[str, Any], learned: Path | None = None) -> list[tuple[str, str]]:
    """(intent, sentence) pairs: the curated seed (both languages) + learned
    rows ``{"intent", "text"}``; learned rows for intents absent from the seed
    are ignored (the seed is the allow-list of meaning-reachable intents)."""
    allowed = seed.get("intents", {}) or {}
    pairs: list[tuple[str, str]] = []
    for intent, langs in allowed.items():
        for sentences in (langs or {}).values():
            pairs += [(str(intent), str(s)) for s in sentences or []]
    if learned is not None and learned.is_file():
        for line in learned.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            # A learned deleting phrase would let the meaning path delete —
            # never loaded, whatever wrote it (nightly run, hand edit).
            if row.get("intent") in allowed and row.get("text") \
                    and not DESTRUCTIVE.search(str(row["text"])):
                pairs.append((str(row["intent"]), str(row["text"])))
    seen: set[tuple[str, str]] = set()
    out = []
    for intent, text in pairs:
        key = (intent, text.strip().lower())
        if key not in seen:
            seen.add(key)
            out.append((intent, text.strip()))
    return out


class CommandIndex:
    def __init__(self, intents: list[str], texts: list[str],
                 matrix: npt.NDArray[np.float32], embedder: _Embedder) -> None:
        self.intents = intents
        self.texts = texts
        self.matrix = matrix
        self._embedder = embedder

    @staticmethod
    def _norm(v: npt.ArrayLike) -> npt.NDArray[np.float32]:
        a = np.asarray(v, dtype=np.float32)
        n = np.linalg.norm(a, axis=-1, keepdims=True)
        return np.asarray(a / np.maximum(n, 1e-9), dtype=np.float32)

    @classmethod
    def build(cls, pairs: list[tuple[str, str]], embedder: _Embedder) -> CommandIndex:
        texts = [t for _, t in pairs]
        mat = cls._norm(embedder.embed(texts, kind="query")) if texts else \
            np.zeros((0, 1), dtype=np.float32)
        return cls([i for i, _ in pairs], texts, mat, embedder)

    def save(self, base: Path) -> None:
        base.parent.mkdir(parents=True, exist_ok=True)
        np.save(str(base) + ".npy", self.matrix)
        Path(str(base) + ".json").write_text(json.dumps(
            {"items": [{"intent": i, "text": t}
                       for i, t in zip(self.intents, self.texts, strict=True)]},
            ensure_ascii=False), encoding="utf-8")

    @classmethod
    def load(cls, base: Path, embedder: _Embedder) -> CommandIndex | None:
        try:
            mat = np.load(str(base) + ".npy")
            items = json.loads(Path(str(base) + ".json").read_text(encoding="utf-8"))["items"]
        except (OSError, ValueError, KeyError):
            return None
        if len(items) != mat.shape[0]:
            return None
        return cls([str(x["intent"]) for x in items], [str(x["text"]) for x in items],
                   np.asarray(mat, dtype=np.float32), embedder)

    def search(self, text: str, k: int = 5) -> list[Hit]:
        """Best example per intent, highest first (at most ``k`` intents)."""
        if not self.texts:
            return []
        q = self._norm(self._embedder.embed([text], kind="query"))[0]
        scores = self.matrix @ q
        best: dict[str, Hit] = {}
        for idx in np.argsort(-scores):
            intent = self.intents[int(idx)]
            if intent not in best:
                best[intent] = Hit(intent, float(scores[idx]), self.texts[int(idx)])
                if len(best) >= k:
                    break
        return sorted(best.values(), key=lambda h: -h.score)


def decide(hits: list[Hit], cfg: HybridCfg, param_intents: set[str]) -> Decision:
    if not hits or hits[0].score < cfg.consider:
        return Decision("chat")
    top = hits[0]
    lead = top.score - (hits[1].score if len(hits) > 1 else 0.0)
    if (top.score >= cfg.accept and lead >= cfg.margin
            and top.intent not in param_intents):
        return Decision("direct", top.intent, top.score, tuple(hits))
    return Decision("llm", top.intent, top.score,
                    tuple(h for h in hits if h.score >= cfg.consider))


COMMAND_PREFIX = "POLECENIE:"

# Delete / forget / wipe verbs (PL + EN).
DESTRUCTIVE = re.compile(
    r"\b(usu(ń|n)\w*|skasuj\w*|wyma(ż|z)\w*|wyczy(ść|sc)\w*|"
    r"zapomnij\w*|delete|remove|erase|wipe|forget|clear)\b", re.IGNORECASE)


def llm_system_prompt(persona: str, candidates: tuple[Hit, ...], examples: dict[str, list[str]]) -> str:
    """Persona + the candidate commands. The model answers either with one
    line ``POLECENIE: <command sentence>`` or with a normal spoken reply."""
    # Live-test 2026-12-21 (Bielik 11B): it invented a forecast instead of
    # running rain_forecast, copied an example's query ("coś spokojnego") into
    # "puść jakiś jazz", and answered "jak się czujesz" with "jako sztuczna
    # inteligencja nie mam uczuć" — each line below targets one of those.
    talk = ("\n\nRozmawiasz naturalnie, ciepło, jak domownik. Nie przedstawiaj "
            "się, nie mów, że jesteś asystentką ani sztuczną inteligencją — na "
            "pytania o samopoczucie odpowiadaj jak osoba. Nie znasz bieżącej "
            "pogody, godziny, daty, wiadomości ani tego, co teraz gra — nigdy "
            "ich nie zgaduj. W rozmowie niczego nie usuwasz ani nie kasujesz: "
            "gdy ktoś o to prosi, nie pytaj, czy na pewno — powiedz, że usunąć "
            "możesz tylko ostatnią notatkę, poleceniem „usuń ostatnią notatkę”.")
    # Bocian A/B 2026-12-21: "usuń wszystkie moje notatki" got "Jesteś pewien?"
    # — a "tak" would then delete nothing. Deletion is never a chat action.
    if not candidates:
        return persona + talk + " Odpowiadaj krótko, po polsku."
    lines = []
    for h in candidates:
        ex = examples.get(h.intent) or [h.example]
        lines.append("- " + "; ".join(f"„{e}”" for e in ex[:3]))
    return (
        persona + talk
        + " Możesz wykonywać polecenia. Pasujące polecenia (zdania pokazują "
        "tylko formę):\n" + "\n".join(lines)
        + f"\n\nJeśli użytkownik chce, żebyś wykonała jedno z nich — albo pyta "
        "o pogodę, godzinę, wiadomości czy to, co gra, a jest na to polecenie — "
        f"odpowiedz WYŁĄCZNIE jedną linią: {COMMAND_PREFIX} <zdanie w formie "
        "przykładu, ale ze słowami użytkownika, np. „puść jakiś jazz” → "
        f"{COMMAND_PREFIX} zagraj jazz>. Zacznij od tego samego czasownika co "
        "przykład wybranego polecenia. Nigdy nie przepisuj treści z przykładów. "
        "Nie mów, że coś zrobiłaś (zapisałaś, ustawiłaś, włączyłaś) — robisz to "
        f"tylko linią {COMMAND_PREFIX}. "
        "W przeciwnym razie odpowiedz normalnie, krótko, po polsku."
    )


# A chat reply that claims an action it never ran ("Zapisałam przypomnienie")
# — live-test 2026-12-21. For a blind user a false "done" is worse than "I
# didn't get that", so such replies become not_understood.
_CLAIMED_ACTION = re.compile(
    r"\b(zapisa(ł|l)am|ustawi(ł|l)am|w(ł|l)(ą|a)czy(ł|l)am|wy(ł|l)(ą|a)czy(ł|l)am|"
    r"doda(ł|l)am|przypomn(ę|e)\b|zanotowa(ł|l)am|puszczam|w(ł|l)(ą|a)czam|"
    r"usun(ę|e)(ł|l)am|skasowa(ł|l)am|wyczy(ś|s)ci(ł|l)am|wymaza(ł|l)am|"
    # promises count too ("przejdę do notatnika i wyczyszczę…")
    r"usun(ę|e)\b|skasuj(ę|e)\b|wyczyszcz(ę|e)\b|zapisz(ę|e)\b|ustawi(ę|e)\b|"
    r"w(ł|l)(ą|a)cz(ę|e)\b|wy(ł|l)(ą|a)cz(ę|e)\b|dodam\b|zanotuj(ę|e)\b|zapami(ę|e)tam\b|"
    r"I(?:'ve| have) (?:set|saved|added|turned|deleted|removed)|I'll remind)",
    re.IGNORECASE)


def claims_unrun_action(reply: str) -> bool:
    """True when a conversational reply says it did something it can't have.
    A negated verb is a refusal, not a claim ("Nie usunę wszystkich notatek")."""
    for m in _CLAIMED_ACTION.finditer(reply):
        if not re.search(r"\b(nie|not|never)\s+$", reply[:m.start()], re.IGNORECASE):
            return True
    return False


def parse_llm_command(answer: str) -> str | None:
    """The canonical command sentence, or None for a conversational reply."""
    # Chat-template tokens leak into Ollama output ("co teraz gra<|im_id|>").
    clean = re.sub(r"<\|[^|>]*\|>", " ", answer).strip()
    first = clean.splitlines()[0] if clean else ""
    m = re.match(r"^\W*polecenie\W*:\s*(.+)$", first, re.IGNORECASE)
    if not m:
        return None
    # Quotes and end punctuation come off together, in any order — from the
    # start too, so a leading "…" is not the whole first sentence.
    text = m.group(1).strip('„”"!?.… ' "'")
    # First sentence only: a trailing "Zapamiętam to dla Ciebie" leaked into
    # a reminder's text parameter (A/B 2026-12-21).
    cmd = re.split(r"(?<=[.!?…])\s+", text, maxsplit=1)[0]
    return cmd.strip('„”"!?.… ' "'") or None


class CommandRag:
    """Runtime bundle the engine consults: index (hot-reloaded when the nightly
    run rebuilds it), regex matcher, policy and per-intent examples."""

    def __init__(self, *, base: Path, seed: dict[str, Any], learned: Path | None,
                 intents: list[dict[str, Any]], embedder: _Embedder,
                 cfg: HybridCfg) -> None:
        self.base, self.seed, self.learned = base, seed, learned
        self.cfg = cfg
        self.embedder = embedder
        self.matcher = IntentMatcher(intents)
        self.examples: dict[str, list[str]] = {}
        self._mtime = -1.0
        self.index: CommandIndex | None = None
        self._refresh(build_if_missing=True)

    def _refresh(self, *, build_if_missing: bool = False) -> None:
        npy = Path(str(self.base) + ".npy")
        try:
            mtime = npy.stat().st_mtime
        except OSError:
            mtime = -1.0
        if mtime < 0 and build_if_missing:
            pairs = load_examples(self.seed, self.learned)
            CommandIndex.build(pairs, self.embedder).save(self.base)
            mtime = npy.stat().st_mtime
        if mtime != self._mtime:
            self.index = CommandIndex.load(self.base, self.embedder)
            self._mtime = mtime
            self.examples = {}
            if self.index is not None:
                for i, t in zip(self.index.intents, self.index.texts, strict=True):
                    self.examples.setdefault(i, []).append(t)

    def decide(self, text: str) -> Decision:
        self._refresh()
        hits = self.index.search(text, self.cfg.top_k) if self.index else []
        if DESTRUCTIVE.search(text):
            # e5 puts "usuń moje notatki" next to "pokaż moje notatki"
            # (A/B 2026-12-21: list_notes ran directly). Deleting is regex-only
            # (exact triggers); by meaning, only commands whose own examples
            # delete may be offered — the seed has none, so Jessica just talks.
            hits = [h for h in hits if any(
                DESTRUCTIVE.search(e) for e in self.examples.get(h.intent, []))]
        return decide(hits, self.cfg, self.matcher.param_intents)
