"""Nightly day review — local models read everything, Claude comes last (2026-12-22).

Owner decisions (2026-12-22):

* **Local, never leaves paul:** a local LLM (rachel's Bielik 11B / Bocian on
  the 780M) goes through *everything heard* that day (owner-voiced transcripts)
  together with the RAG, and writes a **digest**: recurring topics (with how
  many earlier days the ``heard`` index saw them), requests that look unmet,
  local proposals. The digest holds no quotes of household speech
  (:func:`scrub` enforces it).
* **Claude, the last step:** one Message Batches request (half price) gets the
  day's history of everything said **to Jessica** (events + conversations:
  utterance, intent, reply, outcome; without the private turns, see
  :func:`shareable_turns`), the Bocian review verdicts, the local digest, the
  night report and **shareable** RAG passages (code, docs, system state — never
  private sources). It returns, as structured JSON:
  command examples (accepted only when the real regex triggers validate them,
  as in the Bocian review), retrieval test questions for the RAG tuning loop,
  and proposals for the owner (reported, never applied).
* **Budget:** the request is shrunk until its worst-case cost fits the night
  allowance (``cloud_budget``); no key or no allowance → skipped and reported.
  That cost is reserved while the batch runs, and booked in full when nobody can
  say what the batch cost (:class:`ClaudeBatch`).
"""

from __future__ import annotations

import json
import logging
import random
import re
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from llm_gate.routing.cloud_budget import not_billed

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.command_index import (
    IntentMatcher,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.wake import (
    is_wake_fuzzy,
    strip_wake,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.learning.heard import (
    jsonl as _jsonl,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.learning.heard import (
    owner_voiced,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.learning.heard import (
    parse_ts as _ts,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.learning.self_improve import (
    Example,
    ReviewResult,
    learnable,
)

log = logging.getLogger("blazend.day_review")

ChatFn = Callable[[str, str], str]

# -- 1. history of what was said TO Jessica ------------------------------------------

_FAILURE_OUTCOMES = frozenset({"not_understood", "denied", "corrected", "negative_reaction",
                               "unconfirmed", "repeat_after_prompt", "emotional"})

# Commands whose words are a note, a reminder or a question about them.
_MEMORY_INTENTS = frozenset({"remember_note", "note_create", "memory_search", "add_reminder",
                             "reminder_create", "reminder_delete"})


@dataclass
class Turn:
    ts: str
    text: str
    outcome: str = ""          # events: executed / not_understood / … ; conversations: chat
    intent: str = ""
    route: str = ""
    reply: str = ""
    engine: str = ""
    node: str = "paul"
    private: bool = False      # never sent to Claude

    @property
    def failed(self) -> bool:
        return self.outcome in _FAILURE_OUTCOMES

    def line(self) -> str:
        hhmm = self.ts[11:16] if len(self.ts) >= 16 else self.ts
        s = f"{hhmm} [{self.node}/{self.outcome or '?'}] „{self.text}”"
        if self.intent:
            s += f" → {self.intent}" + (f" ({self.route})" if self.route else "")
        if self.reply:
            s += f" | odp. [{self.engine}]: „{self.reply[:300]}”"
        return s


def load_history(learn: Path, since: Any, remote: dict[str, list[dict[str, Any]]]
                 ) -> list[Turn]:
    """Events (this node + remote nodes) and chat turns since ``since``."""
    turns: list[Turn] = []

    def keep(ts: Any) -> bool:
        t = _ts(ts)
        return since is None or (t is not None and t > since)

    def from_events(rows: list[dict[str, Any]], node: str) -> None:
        for e in rows:
            if not keep(e.get("ts")):
                continue
            text = str(e.get("text") or "").strip()
            outcome = str(e.get("outcome") or "")
            if not text and outcome != "not_understood":
                continue
            turns.append(Turn(ts=str(e.get("ts", "")), text=text or "(nic nie zrozumiano)",
                              outcome=outcome, intent=str(e.get("intent") or ""),
                              route=str(e.get("route") or ""), node=node,
                              private=e.get("intent") in _MEMORY_INTENTS))

    from_events(_jsonl(learn / "events.jsonl"), "paul")
    for node, rows in remote.items():
        from_events(rows, node)
    for f in sorted((learn / "conversations").glob("*.jsonl")):
        for c in _jsonl(f):
            if keep(c.get("ts")) and str(c.get("text") or "").strip():
                turns.append(Turn(ts=str(c.get("ts", "")), text=str(c["text"]).strip(),
                                  outcome="chat", reply=str(c.get("reply") or ""),
                                  engine=str(c.get("engine") or ""),
                                  # Rows from before the flag (2026-12-24): only
                                  # an answer Claude gave is known to be plain.
                                  private=bool(c.get("private", c.get("engine") != "claude"))))
    turns.sort(key=lambda t: t.ts)
    return turns


def shareable_turns(turns: Sequence[Turn], verdicts: Sequence[ReviewResult]
                    ) -> tuple[list[Turn], list[ReviewResult]]:
    """What Claude may see: no private turn, no note or reminder command, and no
    second record of one (an utterance can be in the event log, the conversation
    log and the local review at once)."""
    def key(text: str) -> str:
        return strip_wake(text).lower().strip(" .!?…")

    private = {key(t.text) for t in turns if t.private}
    private |= {key(r.item.text) for r in verdicts if r.intent in _MEMORY_INTENTS}
    return ([t for t in turns if key(t.text) not in private],
            [r for r in verdicts if key(r.item.text) not in private])


# -- 2. local digest of everything heard ----------------------------------------------

DIGEST_SYSTEM = (
    "Jesteś lokalnym analitykiem domowej asystentki Dżesiki. Dostajesz transkrypcje "
    "tego, co mówił właściciel w domu w ciągu dnia (nie tylko do Dżesiki). Odpowiedz "
    "WYŁĄCZNIE jednym obiektem JSON: {\"tematy\": [\"…\"], \"propozycje\": [\"…\"]}. "
    "tematy = o czym była mowa, 2–5 słów każdy, ogólnie; "
    "propozycje = co Dżesika mogłaby umieć, żeby pomóc. NIGDY nie "
    "cytuj wypowiedzi, nie podawaj imion, adresów, liczb ani szczegółów prywatnych — "
    "tylko ogólne opisy. Najwyżej 8 pozycji na listę."
)

# Asked separately, over the addressed segments only: from the whole day the
# model listed questions of a recorded lecture as "unmet requests" (2026-12-22).
UNMET_SYSTEM = (
    "Jesteś lokalnym analitykiem domowej asystentki Dżesiki. Dostajesz wypowiedzi "
    "właściciela, w których padło jej imię albo które padły tuż po jej odpowiedzi, i po "
    "których nie wykonała polecenia. Odpowiedz WYŁĄCZNIE jednym obiektem JSON: "
    "{\"niespelnione\": [\"…\"]}. niespelnione = prośby i pytania skierowane DO DŻESIKI, "
    "opisane ogólnie. Pomiń rozmowę między ludźmi, mówienie o Dżesice do kogoś innego "
    "oraz pytania z nagrania, wykładu, radia lub telewizji. Gdy nie ma pewności, że "
    "ktoś mówił do Dżesiki, pomiń; pusta lista jest dobrą odpowiedzią. NIGDY nie cytuj "
    "wypowiedzi, nie podawaj imion, adresów, liczb ani szczegółów prywatnych — tylko "
    "ogólne opisy. Najwyżej 8 pozycji."
)

# After Jessica spoke, an utterance without her name still counts as said to her.
FOLLOWUP_WINDOW_S = 30.0
# An executed command this soon after the words is their answer.
_ANSWERED_S = 20.0

_WORDS = re.compile(r"\w+", re.UNICODE)


# A digest entry that repeats this many consecutive heard words is a quote.
_QUOTE_WORDS = 3


def _ngrams(text: str, n: int = _QUOTE_WORDS) -> set[tuple[str, ...]]:
    w = [x.lower() for x in _WORDS.findall(text)]
    return {tuple(w[i:i + n]) for i in range(len(w) - n + 1)}


def _numbers(text: str) -> set[str]:
    """The words of ``text`` that hold a digit: a code, a sum, a phone number."""
    return {x for x in _WORDS.findall(text) if any(c.isdigit() for c in x)}


def scrub(items: Sequence[Any], sources: Sequence[str], *, cap: int = 8,
          max_len: int = 100) -> list[str]:
    """Digest entries → short, unquoted; anything that repeats 3+ consecutive
    words of a heard transcript, or a number that was heard, is dropped (no
    household quotes leave; 2026-12-29: was 5 words, and numbers passed)."""
    grams: set[tuple[str, ...]] = set()
    numbers: set[str] = set()
    for s in sources:
        grams |= _ngrams(s)
        numbers |= _numbers(s)
    out: list[str] = []
    for it in items:
        t = re.sub(r"[\"„”'«»]", "", str(it)).strip()[:max_len]
        if not t or (_ngrams(t) & grams) or (_numbers(t) & numbers):
            continue
        if t.lower() not in {o.lower() for o in out}:
            out.append(t)
        if len(out) >= cap:
            break
    return out


def _parse_obj(reply: str) -> dict[str, Any] | None:
    m = re.search(r"\{.*\}", reply, re.DOTALL)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except ValueError:
        return None
    return d if isinstance(d, dict) else None


def addressed_unmet(transcripts: Sequence[dict[str, Any]], turns: Sequence[Turn],
                    owner_sim: float) -> list[str]:
    """Owner-voiced utterances put to Jessica that no command answered: they
    name her, or start within ``FOLLOWUP_WINDOW_S`` of her last turn on this
    node while nothing was playing."""
    here = [(t, turn.outcome) for turn in turns
            if turn.node == "paul" and turn.outcome != "foreign" and (t := _ts(turn.ts)) is not None]
    out = []
    for r in transcripts:
        text = str(r.get("text") or "").strip()
        end = _ts(r.get("ts"))
        if not text or not owner_voiced(r, owner_sim):
            continue
        # `ts` is the end of the segment; the window counts to its start.
        gaps = [] if end is None else [
            ((end - t).total_seconds(), outcome) for t, outcome in here]
        dur = float(r.get("dur") or 0.0)
        if not is_wake_fuzzy(text) and (r.get("playing") or not any(
                0 <= g - dur <= FOLLOWUP_WINDOW_S for g, _ in gaps)):
            continue
        if any(o in ("executed", "chat", "confirmed", "corrected")
               and -_ANSWERED_S <= g <= dur for g, o in gaps):
            continue
        out.append(text)
    return out


def _batches(texts: Sequence[str], chars: int) -> list[list[str]]:
    out: list[list[str]] = [[]]
    size = 0
    for t in texts:
        if size + len(t) > chars and out[-1]:
            out.append([])
            size = 0
        out[-1].append(t)
        size += len(t) + 1
    return out


def local_digest(transcripts: Sequence[dict[str, Any]], *, chat: ChatFn | None,
                 owner_sim: float, day: str, search_heard: Callable[[str], int] | None = None,
                 batch_chars: int = 6000, max_batches: int = 20,
                 stop: Callable[[], bool] = lambda: False,
                 turns: Sequence[Turn] = ()) -> dict[str, Any]:
    """Topics and ideas from everything the owner said; unmet requests only from
    what was put to Jessica (:func:`addressed_unmet`)."""
    owner = [str(r.get("text") or "").strip() for r in transcripts
             if str(r.get("text") or "").strip() and owner_voiced(r, owner_sim)]
    addressed = addressed_unmet(transcripts, turns, owner_sim)
    digest: dict[str, Any] = {"day": day, "owner_segments": len(owner),
                              "addressed_segments": len(addressed), "batches": 0,
                              "topics": [], "unmet": [], "local_proposals": [], "engine": ""}
    if not owner or chat is None:
        if chat is None and owner:
            digest["note"] = "brak lokalnego LLM — digest pominięty"
        return digest
    topics: Counter[str] = Counter()
    unmet: list[str] = []
    props: list[str] = []

    def ask(b: list[str], system: str) -> dict[str, Any] | None:
        try:
            d = _parse_obj(chat("Transkrypcje:\n" + "\n".join(f"- {t}" for t in b), system))
        except Exception as exc:  # noqa: BLE001 — local LLM down: report, go on
            log.warning("digest LLM failed: %s", exc)
            return None
        digest["batches"] += 1
        return d

    # The few addressed ones first: they must not wait behind a long day.
    for b in _batches(addressed, batch_chars)[:max_batches] if addressed else []:
        if stop():
            break
        unmet += scrub((ask(b, UNMET_SYSTEM) or {}).get("niespelnione") or [], b)
    for b in _batches(owner, batch_chars)[:max_batches]:
        if stop():
            break
        d = ask(b, DIGEST_SYSTEM)
        if not d:
            continue
        for t in scrub(d.get("tematy") or [], b):
            topics[t.lower()] += 1
        props += scrub(d.get("propozycje") or [], b)
    top = topics.most_common(12)
    digest["topics"] = [{"topic": t, "batches": n,
                         "earlier_days": (search_heard(t) if search_heard else None)}
                        for t, n in top]
    digest["unmet"] = scrub(unmet, owner, cap=12)
    digest["local_proposals"] = scrub(props, owner, cap=12)
    return digest


# -- 3. the Claude step -------------------------------------------------------------------

CLAUDE_SYSTEM = """Jesteś nocnym recenzentem domowej asystentki głosowej Dżesika (po polsku, \
mikrofon + głośnik, właściciel nazywany Błaznem). Każdej nocy dostajesz historię dnia: \
wszystko, co powiedziano DO Dżesiki (polecenia, rozmowy, jej odpowiedzi, wynik), werdykty \
lokalnego modelu, lokalny digest tego, co słyszała (bez cytatów) oraz fragmenty kodu, \
dokumentacji i stanu systemu z jej bazy wiedzy. Twoje zadanie: sprawić, żeby jutro \
rozumiała lepiej.

Zasady:
- `polecenia`: dla wypowiedzi, które Dżesika źle zrozumiała albo nie wykonała, a które \
były prośbą o jedno z umiejętnych poleceń — podaj dokładny tekst wypowiedzi (`wypowiedz`, \
przepisany z historii znak w znak), nazwę polecenia z katalogu (`polecenie`) i zdanie \
zbudowane DOKŁADNIE jak przykłady tego polecenia, z detalami użytkownika (`zdanie`). \
Zdanie jest sprawdzane prawdziwymi wyrażeniami regularnymi — zgadywanie nic nie da. \
Nie proponuj poleceń usuwania/zapominania ani systemowych.
- `pytania_rag`: dla każdego podanego fragmentu bazy wiedzy z listy TEST napisz jedno \
naturalne pytanie po polsku, na które ten fragment odpowiada (bez cytowania nazw plików).
- `propozycje`: konkretne zmiany (kod, triggery, konfiguracja, zachowanie), z powodem; \
tylko to, co wynika z historii dnia. Najwyżej 8. Pisz je ogólnie, własnymi słowami: nie \
powtarzaj sformułowań z digestu ani próśb, które on wymienia — propozycja z takim \
powtórzeniem nie trafi do nocnego warsztatu. Liczby `mentions` w raporcie nocy nie są \
usterką zapisu: `none` to imię w transkrypcji bez reakcji detektora (zwykle rozmowa o \
niej albo pomyłka transkrypcji), `unlogged` to nagrania sprzed zapisu decyzji detektora.
- `podsumowanie`: jedno zdanie po polsku dla właściciela, co poszło dobrze/źle.
Bądź oszczędny: krótkie pola, żadnych powtórzeń."""

CLAUDE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "polecenia": {"type": "array", "items": {
            "type": "object",
            "properties": {"wypowiedz": {"type": "string"}, "polecenie": {"type": "string"},
                           "zdanie": {"type": "string"}},
            "required": ["wypowiedz", "polecenie", "zdanie"], "additionalProperties": False}},
        "pytania_rag": {"type": "array", "items": {
            "type": "object",
            "properties": {"fragment": {"type": "integer"}, "pytanie": {"type": "string"}},
            "required": ["fragment", "pytanie"], "additionalProperties": False}},
        "propozycje": {"type": "array", "items": {
            "type": "object",
            "properties": {"obszar": {"type": "string"}, "zmiana": {"type": "string"},
                           "powod": {"type": "string"}},
            "required": ["obszar", "zmiana", "powod"], "additionalProperties": False}},
        "podsumowanie": {"type": "string"},
    },
    "required": ["polecenia", "pytania_rag", "propozycje", "podsumowanie"],
    "additionalProperties": False,
}


@dataclass
class ClaudeCfg:
    enabled: bool = False
    model: str = "claude-opus-5-5"
    effort: str = "high"
    max_tokens: int = 16000
    min_tokens: int = 6000
    max_usd_per_night: float = 0.6
    max_history: int = 400
    passages: int = 10
    eval_chunks: int = 12
    poll_s: float = 30.0
    timeout_s: float = 3 * 3600.0

    @classmethod
    def from_config(cls, d: dict[str, Any] | None) -> ClaudeCfg:
        d = d or {}
        base = cls()
        return cls(**{k: type(getattr(base, k))(d[k]) for k in base.__dict__ if k in d})


def catalogue(seed: dict[str, Any], per_intent: int = 3) -> str:
    lines = []
    for name, d in sorted((seed.get("intents") or {}).items()):
        ex = (d or {}).get("pl") or []
        lines.append(f"- {name}: " + "; ".join(f"„{e}”" for e in ex[:per_intent]))
    return "\n".join(lines)


def build_prompt(turns: Sequence[Turn], verdicts: Sequence[ReviewResult],
                 digest: dict[str, Any], report: dict[str, Any],
                 passages: Sequence[dict[str, Any]], tests: Sequence[dict[str, Any]],
                 catalog: str = "") -> str:
    parts = ["## Katalog poleceń (nazwa: przykładowe zdania)", catalog or "(brak)", "",
             "## Historia dnia (wszystko powiedziane do Dżesiki)"]
    parts += [t.line() for t in turns] or ["(brak)"]
    if verdicts:
        parts += ["", "## Werdykty lokalnego przeglądu (Bocian)"]
        parts += [f"- [{r.verdict}] „{r.item.text}”" + (f" → {r.intent}: „{r.sentence}”"
                                                         if r.intent else "")
                  for r in verdicts if r.item.origin != "heard"]
    parts += ["", "## Digest lokalny (to, co słyszała — bez cytatów)",
              json.dumps(digest, ensure_ascii=False)]
    parts += ["", "## Raport nocy", json.dumps(report, ensure_ascii=False)[:4000]]
    if passages:
        parts += ["", "## Fragmenty bazy wiedzy (kod, dokumentacja, stan systemu)"]
        parts += [f"[{p['title']}]\n{p['text']}" for p in passages]
    if tests:
        parts += ["", "## TEST — fragmenty do pytań_rag"]
        parts += [f"### fragment {k}\n{t['text']}" for k, t in enumerate(tests)]
    return "\n".join(parts)


def estimate_usd(budget: Any, model: str, prompt_chars: int, max_tokens: int) -> float:
    """Worst case: ~3.2 chars/token in, every output token used, batch price."""
    return float(budget.cost(model, {"input_tokens": int(prompt_chars / 3.2) + 3000,
                                     "output_tokens": max_tokens}, batch=True))


def fit(turns: list[Turn], make_prompt: Callable[[list[Turn]], str], budget: Any,
        cfg: ClaudeCfg, allowance: float) -> tuple[list[Turn], str, int] | None:
    """Shrink until the worst-case cost fits: fewer output tokens first, then
    drop the oldest successful turns (failures and chats stay longest)."""
    turns = turns[-cfg.max_history:]
    max_tokens = cfg.max_tokens
    while True:
        prompt = make_prompt(turns)
        cost = estimate_usd(budget, cfg.model, len(CLAUDE_SYSTEM) + len(prompt), max_tokens)
        if cost <= allowance:
            return turns, prompt, max_tokens
        if max_tokens > cfg.min_tokens:
            max_tokens = max(cfg.min_tokens, int(max_tokens * 0.75))
            continue
        ok = [k for k, t in enumerate(turns) if not t.failed and t.outcome != "chat"]
        drop = ok[0] if ok else (0 if turns else None)
        if drop is None:
            return None
        turns = turns[:drop] + turns[drop + 1:]
        if not turns:
            return None


# A cancelled batch may still finish the request it had started, and bill it.
_CANCEL_WAIT_S = 300.0


class ClaudeBatch:
    """One Message Batches request → parsed JSON (and the spend recorded).

    The worst-case cost is reserved in the ledger before the batch is sent. A
    result settles it: ``succeeded`` costs its ``usage``; ``errored``,
    ``canceled`` and ``expired`` are not billed (Anthropic, "Batch processing").
    A batch whose result was never seen is booked at the reserved amount."""

    def __init__(self, cfg: ClaudeCfg, budget: Any, *, client: Any = None,
                 sleep: Callable[[float], None] = time.sleep,
                 api_key: str | None = None) -> None:
        self.cfg = cfg
        self.budget = budget
        self._client = client
        self._sleep = sleep
        self._key = api_key
        self._hold = ""
        self._held_usd = 0.0
        self._held_for = 0.0

    def available(self) -> bool:
        import os  # noqa: PLC0415

        return self._client is not None or bool(self._key or os.environ.get("ANTHROPIC_API_KEY"))

    def _sdk(self) -> Any:
        if self._client is None:
            import anthropic  # noqa: PLC0415 — the `cloud` extra, paul only

            self._client = anthropic.Anthropic(api_key=self._key) if self._key \
                else anthropic.Anthropic()
        return self._client

    # -- the reservation -----------------------------------------------------------
    def _reserve(self, usd: float) -> bool:
        self._hold = self.budget.reserve("night", usd, book=self.cfg.model) or ""
        self._held_usd, self._held_for = usd, 0.0
        return bool(self._hold)

    def _wait(self, bid: str) -> Any:
        """One poll. A reservation lives for ``hold_ttl_s`` and a batch for hours,
        so it is renewed on the way (else another process books it as spent)."""
        self._sleep(self.cfg.poll_s)
        self._held_for += self.cfg.poll_s
        if self._hold and self._held_for + self.cfg.poll_s > self.budget.hold_ttl_s / 2:
            self.budget.release(self._hold)
            if not self._reserve(self._held_usd):
                log.warning("the batch's reservation could not be renewed")
        return self._sdk().messages.batches.retrieve(bid)

    def _release(self) -> None:
        if self._hold:
            self.budget.release(self._hold)
            self._hold = ""

    def _charge(self) -> None:
        """Nobody can say what the batch cost: it counts at the reserved amount."""
        if self._hold:
            self.budget.charge(self._hold)
            self._hold = ""

    def _settle(self, results: Sequence[Any]) -> None:
        """The real cost of a finished batch in place of the reservation."""
        if not results:
            return
        for res in results:
            out = res.result
            if out.type != "succeeded":
                continue
            if getattr(out.message, "usage", None) is None:
                return
            try:
                self.budget.record("night", str(getattr(out.message, "model", "")
                                                or self.cfg.model),
                                   out.message.usage, batch=True, who="day-review")
            except OSError:
                # Not written down; the answer is still good. The reservation
                # stays, and is booked when it expires.
                self._hold = ""
                return
        self._release()

    def _cancel(self, bid: str) -> Any:
        """Cancel, then wait for the end: only then is it known what was billed
        (and only then can the batch be deleted)."""
        c = self._sdk()
        batch = c.messages.batches.cancel(bid)
        waited = 0.0
        while getattr(batch, "processing_status", "") != "ended" and waited < _CANCEL_WAIT_S:
            batch = self._wait(bid)
            waited += self.cfg.poll_s
        return batch

    def run(self, prompt: str, max_tokens: int, stop: Callable[[], bool] = lambda: False
            ) -> tuple[dict[str, Any] | None, str]:
        c = self._sdk()
        params = {
            "model": self.cfg.model, "max_tokens": max_tokens,
            "system": [{"type": "text", "text": CLAUDE_SYSTEM}],
            "messages": [{"role": "user", "content": prompt}],
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": self.cfg.effort,
                              "format": {"type": "json_schema", "schema": CLAUDE_SCHEMA}},
        }
        usd = estimate_usd(self.budget, self.cfg.model, len(CLAUDE_SYSTEM) + len(prompt),
                           max_tokens)
        if not self._reserve(usd):
            return None, "budżet Claude wyczerpany — nie wysłano"
        try:
            batch = c.messages.batches.create(requests=[{"custom_id": "day-review",
                                                         "params": params}])
        except BaseException as exc:
            if not_billed(exc):
                self._release()
            self._charge()
            raise
        bid = batch.id
        waited = 0.0
        try:
            while batch.processing_status != "ended":
                if waited >= self.cfg.timeout_s or stop():
                    batch = self._cancel(bid)
                    if getattr(batch, "processing_status", "") == "ended":
                        self._settle(list(c.messages.batches.results(bid)))
                    return None, "przerwane (okno nocy / limit czasu)"
                batch = self._wait(bid)
                waited += self.cfg.poll_s
            results = list(c.messages.batches.results(bid))
            self._settle(results)
            for res in results:
                out = res.result
                if out.type != "succeeded":
                    return None, f"wynik: {out.type}"
                msg = out.message
                if msg.stop_reason != "end_turn":
                    return None, f"stop_reason: {msg.stop_reason}"
                text = "".join(getattr(b, "text", "") for b in msg.content
                               if getattr(b, "type", "") == "text")
                try:
                    data = json.loads(text)
                except ValueError:
                    return None, "odpowiedź nie jest JSON"
                return (data if isinstance(data, dict) else None), "ok"
            return None, "brak wyniku"
        finally:
            self._charge()  # whatever was not settled above
            # Privacy: the batch (input + output) is deleted as soon as it is read.
            try:
                if getattr(batch, "processing_status", "") == "ended":
                    c.messages.batches.delete(bid)
            except Exception as exc:  # noqa: BLE001
                log.warning("could not delete batch %s: %s", bid, exc)


@dataclass
class ClaudeOutcome:
    status: str = "pominięte"
    usd: float = 0.0
    turns: int = 0
    examples: list[Example] = field(default_factory=list)
    lexicon: list[str] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    questions: list[dict[str, Any]] = field(default_factory=list)
    proposals: list[dict[str, str]] = field(default_factory=list)
    summary: str = ""

    def to_json(self) -> dict[str, Any]:
        return {"status": self.status, "usd": round(self.usd, 4), "turns": self.turns,
                "examples": [(e.intent, e.text) for e in self.examples],
                "rejected": self.rejected, "questions": len(self.questions),
                "proposals": self.proposals, "summary": self.summary}


def validate(data: dict[str, Any], turns: Sequence[Turn], matcher: IntentMatcher,
             allowed: set[str], out: ClaudeOutcome) -> None:
    """Claude proposes, the triggers decide (same rule as the Bocian review)."""
    said = {t.text.strip().lower(): t.text.strip() for t in turns}
    for p in data.get("polecenia") or []:
        if not isinstance(p, dict):
            continue
        utt = str(p.get("wypowiedz") or "").strip()
        intent = str(p.get("polecenie") or "")
        sentence = str(p.get("zdanie") or "").strip()
        orig = said.get(utt.lower())
        why = ""
        if orig is None:
            why = "wypowiedzi nie ma w historii"
        elif intent not in allowed:
            why = "polecenie spoza katalogu"
        elif not learnable(orig):
            why = "nieuczalne (krótkie/wskazujące/niszczące)"
        else:
            hit = matcher.match(sentence, "pl", only={intent}) if sentence else None
            if hit is None or (intent in matcher.param_intents and not any(hit[1].values())):
                why = "zdanie nie przechodzi triggerów"
        if why:
            out.rejected.append(f"„{utt[:60]}” → {intent}: {why}")
            continue
        assert orig is not None
        out.examples.append(Example(intent, orig.rstrip(" .!?…"), "claude"))
        out.lexicon.append(sentence)
    out.proposals = [{k: str(v)[:400] for k, v in p.items()}
                     for p in (data.get("propozycje") or []) if isinstance(p, dict)][:8]
    out.summary = str(data.get("podsumowanie") or "")[:400]


# -- 4. RAG tuning ------------------------------------------------------------------------


def sample_test_chunks(store: Any, n: int, *, sources: Sequence[str] = ("dev", "system"),
                       rng: random.Random | None = None) -> list[dict[str, Any]]:
    rng = rng or random.Random()
    rows = store.db.execute(
        "SELECT id, source, path, start, end_, title, text FROM chunks WHERE private=0 "
        f"AND source IN ({','.join('?' * len(sources))}) AND length(text) > 400 "  # noqa: S608
        "ORDER BY random() LIMIT ?", [*sources, n * 3]).fetchall()
    rng.shuffle(rows)
    return [{"id": int(r[0]), "source": r[1], "path": r[2], "start": int(r[3] or 0),
             "end": int(r[4] or 0), "title": r[5], "text": str(r[6])[:900]}
            for r in rows[:n]]


def save_questions(root: Path, tests: Sequence[dict[str, Any]],
                   answers: Sequence[Any], cap: int = 300) -> int:
    path = root / "eval" / "questions.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    have = _jsonl(path)
    seen = {str(q.get("question", "")).lower() for q in have}
    added = 0
    for a in answers:
        if not isinstance(a, dict):
            continue
        k = a.get("fragment")
        q = str(a.get("pytanie") or "").strip()
        if not isinstance(k, int) or not 0 <= k < len(tests) or not q or q.lower() in seen:
            continue
        t = tests[k]
        have.append({"question": q, "path": t["path"], "start": t["start"], "end": t["end"]})
        seen.add(q.lower())
        added += 1
    have = have[-cap:]
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in have),
                    encoding="utf-8")
    return added


def tune(knowledge: Any, *, grid: Sequence[tuple[float, float]] = (
        (1.0, 1.0), (1.5, 1.0), (1.0, 0.5), (2.0, 1.0), (1.0, 1.5), (0.7, 1.0)),
         min_improvement: float = 0.01) -> dict[str, Any]:
    """Measure MRR@10 / hit@5 on the stored questions for each fusion weighting;
    keep the best (and a cosine floor that passes 90 % of correct hits) only
    when it beats the current setting."""
    qs = _jsonl(knowledge.root / "eval" / "questions.jsonl")
    if len(qs) < 10:
        return {"questions": len(qs), "note": "za mało pytań testowych (min. 10)"}
    vecs = []
    for q in qs:
        try:
            vecs.append(knowledge.embedder.embed_query(str(q["question"])))
        except Exception:  # noqa: BLE001
            vecs.append(None)
    failed = sum(v is None for v in vecs)
    if failed:
        # Without the query vectors only the text half is measured, and the
        # weights it favours are wrong for a working embedder (2026-12-24: every
        # embed worker timed out and the night moved the weights on that).
        return {"questions": len(qs), "embed_failed": failed,
                "note": "embedder niedostępny — strojenie pominięte"}
    cur = knowledge.search_params()

    def evaluate(w_vec: float, w_fts: float) -> tuple[float, float, list[float]]:
        mrr = hit5 = 0.0
        coss: list[float] = []
        for q, v in zip(qs, vecs, strict=True):
            hits = knowledge.store.search(str(q["question"]), v, top_k=10, w_vec=w_vec,
                                          w_fts=w_fts, include_private=False)
            for rank, h in enumerate(hits, 1):
                if h.path == q["path"] and h.start <= int(q["end"]) and h.end >= int(q["start"]):
                    mrr += 1.0 / rank
                    hit5 += 1.0 if rank <= 5 else 0.0
                    if h.cos is not None:
                        coss.append(h.cos)
                    break
        n = float(len(qs))
        return mrr / n, hit5 / n, coss

    base_mrr, base_hit5, _ = evaluate(float(cur["w_vec"]), float(cur["w_fts"]))
    best = (base_mrr, float(cur["w_vec"]), float(cur["w_fts"]))
    results = {}
    for w_vec, w_fts in grid:
        mrr, _h, _c = evaluate(w_vec, w_fts)
        results[f"{w_vec}/{w_fts}"] = round(mrr, 4)
        if mrr > best[0] + min_improvement:
            best = (mrr, w_vec, w_fts)
    _m, _h, coss = evaluate(best[1], best[2])
    out: dict[str, Any] = {"questions": len(qs), "mrr_before": round(base_mrr, 4),
                           "hit5_before": round(base_hit5, 4), "grid": results}
    changed = (best[1], best[2]) != (float(cur["w_vec"]), float(cur["w_fts"]))
    tuned: dict[str, float] = {"w_vec": best[1], "w_fts": best[2]}
    if len(coss) >= 10:
        floor = sorted(coss)[max(0, int(len(coss) * 0.1) - 1)]
        tuned["min_cos"] = round(min(0.65, max(0.30, floor - 0.02)), 3)
        changed = changed or abs(tuned["min_cos"] - float(cur["min_cos"])) > 0.01
    if changed:
        (knowledge.root / "tuning.json").write_text(json.dumps(tuned), encoding="utf-8")
    out.update({"mrr_after": round(best[0], 4), "tuned": tuned if changed else None})
    return out


# -- 5. the whole step ----------------------------------------------------------------------


@dataclass
class DayReviewDeps:
    seed: dict[str, Any]
    matcher: IntentMatcher
    local_chat: ChatFn | None
    knowledge: Any = None            # Knowledge (rag) or None
    budget: Any = None               # CloudBudget or None
    claude: ClaudeBatch | None = None


def shareable_passages(knowledge: Any, turns: Sequence[Turn], limit: int,
                       max_chars: int = 1500) -> list[dict[str, Any]]:
    """Code/docs/system passages relevant to the day's failures (never private)."""
    if knowledge is None:
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    queries = [t.text for t in turns if t.failed and len(t.text) > 3]
    queries += sorted({f"intencja {t.intent} trigger" for t in turns if t.failed and t.intent})
    for q in queries:
        if len(out) >= limit:
            break
        try:
            hits = knowledge.search(q, top_k=2, include_private=False)
        except Exception as exc:  # noqa: BLE001
            log.warning("passage search failed: %s", exc)
            break
        for h in hits:
            key = f"{h.path}:{h.start}"
            if key in seen or h.private:
                continue
            seen.add(key)
            out.append({"title": f"{h.title} ({Path(h.path).name}:{h.start}-{h.end})",
                        "text": h.text[:max_chars]})
            if len(out) >= limit:
                break
    return out


def review_day(*, learn: Path, day: str, since: Any, remote: dict[str, list[dict[str, Any]]],
               transcripts: Sequence[dict[str, Any]], verdicts: Sequence[ReviewResult],
               report: dict[str, Any], deps: DayReviewDeps, ccfg: ClaudeCfg,
               owner_sim: float, allowed: set[str],
               stop: Callable[[], bool] = lambda: False,
               on_digest: Callable[[dict[str, Any]], None] = lambda d: None,
               ) -> tuple[dict[str, Any], ClaudeOutcome, dict[str, Any] | None]:
    """Digest (local) → Claude (last) → RAG tuning. Returns (digest, outcome, rag).
    ``on_digest`` gets the digest as soon as it exists, so a failure in a later
    step cannot lose it from the night report."""
    k = deps.knowledge

    def search_heard(topic: str) -> int:
        if k is None:
            return 0
        try:
            hits = k.search(topic, top_k=10, sources=["heard"])
        except Exception:  # noqa: BLE001
            return 0
        return len({Path(h.path).parent.name for h in hits} - {day})

    digest = local_digest(transcripts, chat=deps.local_chat, owner_sim=owner_sim, day=day,
                          search_heard=search_heard if k is not None else None, stop=stop,
                          turns=load_history(learn, None, {}))
    on_digest(digest)
    (learn / "digest").mkdir(parents=True, exist_ok=True)
    (learn / "digest" / f"{day}.json").write_text(
        json.dumps(digest, ensure_ascii=False, indent=1), encoding="utf-8")

    out = ClaudeOutcome()
    turns, verdicts = shareable_turns(load_history(learn, since, remote), verdicts)
    rag: dict[str, Any] | None = None
    if not ccfg.enabled:
        out.status = "wyłączone (learning.yaml nightly.claude.enabled)"
    elif deps.claude is None or not deps.claude.available():
        out.status = "brak klucza ANTHROPIC_API_KEY — pominięte"
    elif not turns and not digest.get("owner_segments"):
        out.status = "pusty dzień — nic do przeglądu"
    elif stop():
        out.status = "koniec okna nocy — pominięte"
    else:
        allowance = ccfg.max_usd_per_night
        if deps.budget is not None:
            allowance = min(allowance, float(deps.budget.left("night")))
        passages = shareable_passages(k, turns, ccfg.passages)
        tests = sample_test_chunks(k.store, ccfg.eval_chunks) if k is not None else []
        catalog = catalogue(deps.seed)

        def make(ts: list[Turn]) -> str:
            return build_prompt(ts, verdicts, digest, report, passages, tests, catalog)

        fitted = fit(list(turns), make, deps.budget, ccfg, allowance) \
            if deps.budget is not None else (list(turns), make(list(turns)), ccfg.max_tokens)
        if fitted is None:
            out.status = f"budżet Claude wyczerpany (zostało ${allowance:.2f})"
        else:
            sent, prompt, max_tokens = fitted
            out.turns = len(sent)
            before = deps.budget.spent_since(deps.budget.clock().replace(
                hour=0, minute=0, second=0, microsecond=0)) if deps.budget is not None else 0.0
            try:
                data, status = deps.claude.run(prompt, max_tokens, stop=stop)
            except Exception as exc:  # noqa: BLE001 — API down: report it
                data, status = None, f"błąd: {type(exc).__name__}: {exc}"[:200]
            if deps.budget is not None:
                out.usd = max(0.0, deps.budget.spent_since(deps.budget.clock().replace(
                    hour=0, minute=0, second=0, microsecond=0)) - before)
            out.status = status
            if data is not None:
                validate(data, sent, deps.matcher, allowed, out)
                if k is not None and tests:
                    out.questions = list(data.get("pytania_rag") or [])
                    save_questions(k.root, tests, out.questions)
    if k is not None and not stop():
        try:
            rag = tune(k)
        except Exception as exc:  # noqa: BLE001
            rag = {"note": f"strojenie RAG nieudane: {exc}"}
    return digest, out, rag


__all__ = ["CLAUDE_SCHEMA", "DayReviewDeps", "review_day", "shareable_passages", "ClaudeBatch", "ClaudeCfg", "ClaudeOutcome", "Turn", "build_prompt",
           "catalogue", "fit", "load_history", "local_digest", "sample_test_chunks",
           "save_questions", "scrub", "shareable_turns", "tune", "validate"]
