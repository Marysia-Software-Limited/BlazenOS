"""The nightly scorecard (2026-12-24): did last night make Jessica better?

After the night's learning, :func:`nightly` writes
``<state>/learning/scorecards/<day>.json`` and adds a section to the report:

* **replay** — every curated example (``command-examples.yaml``) and every one
  learned up to the *previous* night runs through the brain's own path (regex
  triggers, then :class:`CommandRag`), once with the examples as they were
  before the night (``learning/versions/<day>/``) and once as they are now.
  What was learned tonight is not in the set: it would test itself.
* **events** — the day's outcomes from ``learning/events.jsonl``, as counts and
  as rates with their denominators.
* **rag** — the numbers the retrieval tuning already measured.
* **tests** — left empty at night; a later stage that changes code fills it.

:func:`compare` turns two cards into better / same / worse. Nothing here rolls
anything back. A card holds counts and ids (``learned:radio_play#1f2e3d4c``),
never what somebody said.

An index hit that needs the LLM's word counts as recognised when the right
command is the first candidate; the LLM itself is not asked (``by_route.llm``
says how many). An example always finds itself in the index, so ``held_out``
also asks the index with the example's own sentence taken out.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import subprocess
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.command_index import (
    CommandRag,
    HybridCfg,
    IntentMatcher,
    load_examples,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.learning import reports
from blazend.domains.ai_orchestrator.adapters.rpi5.learning.self_improve import (
    _FOLLOWUP_S,
    events_since,
    remote_events,
)

log = logging.getLogger(__name__)

BETTER, SAME, WORSE = "better", "same", "worse"
# Every "Potwierdzasz?" ends in exactly one of these.
_CONFIRM = ("confirmed", "denied", "corrected", "emotional", "unconfirmed")
# rate → True when a higher value is better
_RATES = {
    "understood": True,
    "held_out": True,
    "mrr": True,
    "hit5": True,
    "negative": False,
    "confirmation": False,
    "false_wake": False,
}


@dataclass(frozen=True)
class ScorecardCfg:
    enabled: bool = True
    replay_drop: float = 0.0  # replay accuracy may fall by this much
    max_regressed: int = 0  # examples that may stop being recognised
    min_events: int = 50  # a rate on fewer than this never decides
    rate_change: float = 0.15  # ...and must move by this much
    health: bool = True
    health_timeout_s: float = 30.0

    @classmethod
    def from_config(cls, d: dict[str, Any] | None) -> ScorecardCfg:
        d = d or {}
        return cls(
            enabled=bool(d.get("enabled", True)),
            replay_drop=float(d.get("replay_drop", 0.0)),
            max_regressed=int(d.get("max_regressed", 0)),
            min_events=int(d.get("min_events", 50)),
            rate_change=float(d.get("rate_change", 0.15)),
            health=bool(d.get("health", True)),
            health_timeout_s=float(d.get("health_timeout_s", 30.0)),
        )


# -- the replay ----------------------------------------------------------------------


@dataclass(frozen=True)
class Item:
    id: str
    intent: str
    text: str
    lang: str


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]


def replay_set(seed: dict[str, Any], learned: Path | None) -> list[Item]:
    """The seed in both languages + learned rows (Polish: what is spoken here),
    filtered and deduplicated by the index's own loader."""
    langs = {
        (str(intent), str(s).strip().lower()): str(lang)
        for intent, by_lang in (seed.get("intents") or {}).items()
        for lang, sentences in (by_lang or {}).items()
        for s in sentences or []
    }
    out = []
    for intent, text in load_examples(seed, learned):
        key = (intent, text.lower())
        source = "seed" if key in langs else "learned"
        out.append(
            Item(f"{source}:{intent}#{_digest('|'.join(key))}", intent, text, langs.get(key, "pl"))
        )
    return out


class _Memo:
    """Each sentence is embedded once, however many indexes it goes into."""

    def __init__(self, embedder: Any) -> None:
        self._embedder = embedder
        self._seen: dict[tuple[str, str], list[float]] = {}

    def embed(self, texts: list[str], *, kind: str = "passage") -> list[list[float]]:
        new = list(dict.fromkeys(t for t in texts if (kind, t) not in self._seen))
        if new:
            for t, v in zip(new, self._embedder.embed(new, kind=kind), strict=True):
                self._seen[kind, t] = v
        return [self._seen[kind, t] for t in texts]


def _recognise(
    item: Item, matcher: IntentMatcher, rag: CommandRag | None
) -> tuple[str, dict[str, str], str]:
    """(intent, params, route) the way a spoken sentence is resolved."""
    hit = matcher.match(item.text, item.lang)
    if hit is not None:
        return hit[0], hit[1], "regex"
    if rag is None:
        return "", {}, "miss"
    d = rag.decide(item.text)
    return ("", {}, "miss") if d.kind == "chat" else (d.intent, {}, d.kind)


def _held_out(items: list[Item], rag: CommandRag) -> float:
    """Share of items whose nearest OTHER sentence belongs to their intent."""
    index = rag.index
    if index is None or not items:
        return 0.0
    texts = np.array([t.lower() for t in index.texts])
    queries = index._norm(rag.embedder.embed([i.text for i in items], kind="query"))
    ok = 0
    for item, q in zip(items, queries, strict=True):
        scores = np.where(texts == item.text.lower(), -np.inf, index.matrix @ q)
        ok += bool(scores.size) and index.intents[int(np.argmax(scores))] == item.intent
    return round(ok / len(items), 4)


def replay(
    items: list[Item],
    learned: Path | None,
    *,
    seed: dict[str, Any],
    intents: list[dict[str, Any]],
    embedder: Any,
    cfg: HybridCfg,
) -> tuple[dict[str, Any], dict[str, list[Any]]]:
    """(numbers, ``{id: [recognised, digest of the parameters]}``) for one state
    of the learned examples. The index is built aside; the live one is not touched."""
    with tempfile.TemporaryDirectory(prefix="blazen-scorecard-") as tmp:
        rag = None
        if cfg.enabled:
            rag = CommandRag(
                base=Path(tmp) / "index",
                seed=seed,
                learned=learned,
                intents=intents,
                embedder=embedder,
                cfg=cfg,
            )
        matcher = rag.matcher if rag is not None else IntentMatcher(intents)
        results: dict[str, list[Any]] = {}
        routes: Counter[str] = Counter()
        for item in items:
            intent, params, route = _recognise(item, matcher, rag)
            routes[route] += 1
            digest = _digest(json.dumps(params, sort_keys=True)) if params else ""
            results[item.id] = [intent == item.intent, digest]
        ok = sum(1 for r in results.values() if r[0])
        numbers = {
            "ok": ok,
            "accuracy": round(ok / len(items), 4) if items else None,
            "by_route": dict(sorted(routes.items())),
            "held_out": _held_out(items, rag) if rag is not None else None,
        }
    return numbers, results


def regressed(old: dict[str, list[Any]], new: dict[str, list[Any]]) -> list[str]:
    """Ids in both that were recognised and are not any more, or whose
    parameters (station, city, hour) are no longer found."""
    return sorted(
        i
        for i, (ok, params) in new.items()
        if i in old and old[i][0] and (not ok or (old[i][1] and not params))
    )


def _improved(old: dict[str, list[Any]], new: dict[str, list[Any]]) -> list[str]:
    return sorted(i for i, r in new.items() if i in old and r[0] and not old[i][0])


# -- the day's events ----------------------------------------------------------------


def _when(value: Any) -> datetime | None:
    try:
        t = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return t if t.tzinfo is not None else t.astimezone()


def _rate(part: int, whole: int) -> dict[str, Any]:
    return {"value": round(part / whole, 4) if whole else None, "n": whole}


def event_measures(streams: list[list[dict[str, Any]]]) -> dict[str, Any]:
    """Counts and rates over one list of events per node."""
    c: Counter[str] = Counter()
    after_command = 0
    false_wakes = 0
    for events in streams:
        last: datetime | None = None
        for e in events:
            outcome, t = str(e.get("outcome", "")), _when(e.get("ts"))
            c[outcome] += 1
            # A near-miss below the threshold is not a wake at all.
            false_wakes += outcome == "wake_rejected" and e.get("reason") != "below_threshold"
            if outcome == "executed":
                last = t
            elif outcome == "negative_reaction" and last is not None and t is not None:
                after_command += 0 <= (t - last).total_seconds() <= _FOLLOWUP_S
                last = None  # one command, one reaction
    asked = sum(c[k] for k in _CONFIRM)
    # A confirmed command is logged again as `executed`.
    commands = c["executed"] + asked - c["confirmed"]
    wakes = c["wake_fired"] + false_wakes
    return {
        "executed": c["executed"],
        "not_understood": c["not_understood"],
        "confirmations": asked,
        "negative_reactions": c["negative_reaction"],
        "negative_after_command": after_command,
        "repeat_after_prompt": c["repeat_after_prompt"],
        "foreign_voice": c["foreign"],
        # None = the events do not carry it (which is not the same as "none")
        "wakes": wakes or None,
        "false_wakes": false_wakes if wakes else None,
        "rates": {
            "understood": _rate(c["executed"], c["executed"] + c["not_understood"]),
            "negative": _rate(after_command, c["executed"]),
            "confirmation": _rate(asked, commands),
            "false_wake": _rate(false_wakes, wakes),
        },
    }


# -- the verdict ---------------------------------------------------------------------


@dataclass(frozen=True)
class Verdict:
    verdict: str
    reasons: tuple[str, ...] = ()

    def to_json(self) -> dict[str, Any]:
        return {"verdict": self.verdict, "reasons": list(self.reasons)}


def _all_rates(card: dict[str, Any]) -> dict[str, tuple[float, int]]:
    """Every rate that has a value, with the size of its sample."""
    out = {}
    for k, r in ((card.get("events") or {}).get("rates") or {}).items():
        if r.get("value") is not None:
            out[k] = (float(r["value"]), int(r["n"]))
    rep, rag = card.get("replay") or {}, card.get("rag") or {}
    held = (rep.get("after") or {}).get("held_out")
    if held is not None:
        out["held_out"] = (float(held), int(rep["n"]))
    for k in ("mrr", "hit5"):
        if rag.get(k) is not None:
            out[k] = (float(rag[k]), int(rag.get("questions", 0)))
    return out


def _accuracy(results: dict[str, list[Any]], ids: set[str]) -> float:
    return sum(1 for i in ids if results[i][0]) / len(ids) if ids else 0.0


def compare(
    previous: dict[str, Any] | None, current: dict[str, Any], cfg: ScorecardCfg | None = None
) -> Verdict:
    """Is ``current`` better or worse than ``previous``? Pure: cards in, verdict
    out. Replay accuracy is compared on the examples both cards have, because the
    set grows; ``current``'s own before/after shows what its night did. Any sign
    of worse wins over every sign of better."""
    cfg = cfg or ScorecardCfg()
    previous = previous or {}
    worse: list[str] = []
    better: list[str] = []

    rep = current.get("replay") or {}
    now, old = rep.get("items") or {}, (previous.get("replay") or {}).get("items") or {}
    lost = set(rep.get("regressed_tonight") or []) | set(regressed(old, now))
    if len(lost) > cfg.max_regressed:
        worse.append(f"replay: {len(lost)} no longer recognised: {', '.join(sorted(lost))}")
    drops = []
    if rep:
        drops.append(("the night", rep["before"]["accuracy"], rep["after"]["accuracy"]))
    both = set(old) & set(now)
    if both:
        drops.append(("the previous card", _accuracy(old, both), _accuracy(now, both)))
    for since, a, b in drops:
        if a is not None and b is not None and a - b > cfg.replay_drop:
            worse.append(f"replay accuracy {a:.4f} -> {b:.4f} since {since}")
    gained = set(rep.get("improved_tonight") or []) | set(_improved(old, now))
    if gained:
        better.append(f"replay: {len(gained)} newly recognised")

    if (current.get("tests") or {}).get("fast_passed") is False:
        worse.append("the fast test tier failed")

    before, after = _all_rates(previous), _all_rates(current)
    for name in sorted(before.keys() & after.keys()):
        (a, n_a), (b, n_b) = before[name], after[name]
        if min(n_a, n_b) < cfg.min_events or round(abs(b - a), 6) < cfg.rate_change:
            continue
        up_is_good = _RATES.get(name)
        if up_is_good is not None:
            (better if (b > a) == up_is_good else worse).append(
                f"{name} {a:.2f} -> {b:.2f} (n={n_a}, {n_b})"
            )
    if worse:
        return Verdict(WORSE, tuple(worse))
    return Verdict(BETTER, tuple(better)) if better else Verdict(SAME)


# -- cards on disk -------------------------------------------------------------------


def _dir(state: Path) -> Path:
    return state / "learning" / "scorecards"


def read_card(state: Path, day: str) -> dict[str, Any] | None:
    try:
        card = json.loads((_dir(state) / f"{day}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return card if isinstance(card, dict) else None


def previous_card(state: Path, day: str) -> dict[str, Any] | None:
    d = _dir(state)
    for p in sorted(d.glob("*.json"), reverse=True) if d.is_dir() else []:
        if p.stem < day and (card := read_card(state, p.stem)) is not None:
            return card
    return None


def _examples_before(learn: Path, day: str) -> Path | None:
    """The learned examples as they were before ``day``'s run (its snapshot);
    the current ones when that night changed nothing, None when none existed."""
    current, snap = learn / "command-examples.jsonl", learn / "versions" / day
    try:
        manifest = json.loads((snap / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return current
    if current.name not in manifest:
        return current
    return snap / current.name if manifest[current.name] else None


def measure(
    state: Path,
    day: str,
    *,
    seed: dict[str, Any],
    intents: list[dict[str, Any]],
    embedder: Any,
    hybrid: HybridCfg,
    since: datetime | None,
    remote_offsets: dict[str, int],
    rag: dict[str, Any] | None = None,
    cfg: ScorecardCfg | None = None,
) -> dict[str, Any]:
    """One card. Reads the state, writes nothing."""
    learn = state / "learning"
    prev = previous_card(state, day)
    remote, _ = remote_events(learn, remote_offsets)
    card: dict[str, Any] = {
        "day": day,
        "previous": prev["day"] if prev else None,
        "replay": None,
        "events": event_measures([events_since(learn / "events.jsonl", since), *remote.values()]),
        "rag": None,
        "tests": {"scenarios_pl": None, "scenarios_en": None, "fast_passed": None},
        "notes": [],
    }
    if rag and "mrr_after" in rag:
        # hit@5 is measured before the tuning only; MRR also after it.
        card["rag"] = {
            "questions": rag.get("questions", 0),
            "mrr": rag["mrr_after"],
            "hit5": rag.get("hit5_before"),
        }
    try:
        before_path = _examples_before(learn, day)
        items = replay_set(seed, before_path)
        memo = _Memo(embedder)
        runs = [
            replay(items, path, seed=seed, intents=intents, embedder=memo, cfg=hybrid)
            for path in (before_path, learn / "command-examples.jsonl")
        ]
        (before, was), (after, now) = runs
        old = ((prev or {}).get("replay") or {}).get("items") or {}
        card["replay"] = {
            "n": len(items),
            "learned": sum(1 for i in items if i.id.startswith("learned:")),
            "before": before,
            "after": after,
            "regressed": regressed(old, now),
            "regressed_tonight": regressed(was, now),
            "improved_tonight": _improved(was, now),
            "params_changed": sorted(
                i for i, r in now.items() if i in old and old[i][1] and r[1] not in ("", old[i][1])
            ),
            "items": now,
        }
    except Exception as exc:  # noqa: BLE001 — no embedder: a card without the replay
        log.warning("scorecard replay failed: %s", type(exc).__name__)
        card["notes"].append(f"replay not measured ({type(exc).__name__})")
    card["verdict"] = compare(prev, card, cfg).to_json()
    return card


# -- report + morning summary --------------------------------------------------------


def _short(card: dict[str, Any]) -> dict[str, Any]:
    """The card without the per-example results."""
    rep = card.get("replay")
    slim = {k: v for k, v in rep.items() if k != "items"} if rep else None
    return {**card, "replay": slim}


def section(card: dict[str, Any]) -> list[str]:
    """The compact report section (the reports are Polish)."""
    lines = ["## Karta wyników"]
    if rep := card.get("replay"):
        b, a = rep["before"], rep["after"]
        lines.append(
            f"- powtórka poleceń: {a['ok']}/{rep['n']} (przed nocą {b['ok']}/{rep['n']}), "
            f"bez własnego przykładu: {b['held_out']} → {a['held_out']}"
        )
        lost = sorted({*rep["regressed"], *rep["regressed_tonight"]})
        if lost:
            lines.append(f"- przestała rozpoznawać: {', '.join(lost)}")
        if rep["params_changed"]:
            lines.append(f"- inne parametry niż poprzednio: {', '.join(rep['params_changed'])}")
    ev = card["events"]
    unknown = "brak danych"
    lines.append(
        f"- wykonane: {ev['executed']}, niezrozumiane: {ev['not_understood']}, "
        f"pytania o potwierdzenie: {ev['confirmations']}, złe reakcje po poleceniu: "
        f"{ev['negative_after_command']}, powtórki na prośbę: {ev['repeat_after_prompt']}"
    )
    lines.append(
        f"- wybudzenia: {unknown if ev['wakes'] is None else ev['wakes']}, "
        f"fałszywe: {unknown if ev['false_wakes'] is None else ev['false_wakes']}"
    )
    if rag := card.get("rag"):
        lines.append(f"- baza wiedzy: MRR {rag['mrr']}, hit@5 {rag['hit5']} ({rag['questions']})")
    v = card["verdict"]
    word = {BETTER: "lepiej", SAME: "bez zmian", WORSE: "GORZEJ"}[v["verdict"]]
    lines.append(f"- werdykt: {word}" + (f" — {'; '.join(v['reasons'])}" if v["reasons"] else ""))
    return lines + [f"- {n}" for n in card["notes"]]


def _run(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)


def health_sentence(timeout: float, *, run: Any = _run) -> dict[str, str]:
    """``{lang: sentence}`` when ``llm_gate.health`` reports a problem, else {}.

    A separate process, so ``timeout`` holds for the whole check. It tells an
    on-demand model server from a running one by systemd's socket list; without
    that list it would connect to the server and load a model into the 3090, so
    then nothing is checked."""
    try:
        socks = run(["systemctl", "--user", "list-sockets", "--output=json", "--no-pager"], 5)
        if socks.returncode != 0 or not isinstance(json.loads(socks.stdout), list):
            log.info("health check skipped: no systemd socket list")
            return {}
        out = run([sys.executable, "-m", "llm_gate.health", "--json"], timeout)
        from llm_gate.health import FAIL, WARN, Check, sentence

        checks = [Check(**c) for c in json.loads(out.stdout)["checks"]]
        if not any(c.status in (WARN, FAIL) for c in checks):
            return {}
        return {lang: sentence(checks, lang) for lang in ("pl", "en")}
    except Exception as exc:  # noqa: BLE001 — the gate's trouble is not the night's
        log.warning("health check failed: %s", type(exc).__name__)
        return {}


def spoken(card: dict[str, Any]) -> dict[str, str]:
    """The morning clause, only when something measurably changed."""
    from blazend.i18n import msg

    v = card["verdict"]["verdict"]
    if v == SAME:
        return {}
    return {lang: msg(f"learning.scorecard_{v}", lang) for lang in ("pl", "en")}


def nightly(state: Path, rep: Any, deps: Any, before: dict[str, Any]) -> None:
    """The step after the report is written: card, report section, morning
    clause. ``before`` is the run marker from before the night. Best-effort."""
    try:
        from blazend.config import load

        learning = load("learning")
        cfg = ScorecardCfg.from_config(learning.get("nightly.scorecard", {}))
        say: list[dict[str, str]] = []
        lines: list[str] = []
        short = None
        if cfg.enabled:
            card = measure(
                state,
                rep.day,
                seed=deps.seed,
                intents=list(load("intents/system").get("intents", []) or []),
                embedder=deps.embedder,
                hybrid=HybridCfg.from_config(learning.get("commands", {})),
                since=_when(before.get("last_run")),
                remote_offsets=before.get("remote_offsets", {}),
                rag=rep.rag,
                cfg=cfg,
            )
            _dir(state).mkdir(parents=True, exist_ok=True)
            (_dir(state) / f"{rep.day}.json").write_text(
                json.dumps(card, ensure_ascii=False, indent=1), encoding="utf-8"
            )
            say.append(spoken(card))
            lines, short = section(card), _short(card)
        if cfg.health:
            say.append(health_sentence(cfg.health_timeout_s))
        reports.attach_scorecard(rep.day, short, lines, say, state)
    except Exception:  # noqa: BLE001
        log.exception("scorecard failed")


# -- command line --------------------------------------------------------------------


def _measure_now(state: Path, cfg: ScorecardCfg) -> dict[str, Any]:
    from blazend.config import load
    from blazend.domains.context.adapters.rpi5.embeddings import Embedder

    try:
        marker = json.loads(
            (state / "learning" / "self-improve-state.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        marker = {}
    return measure(
        state,
        datetime.now().date().isoformat(),
        seed=dict(load("command-examples").data or {}),
        intents=list(load("intents/system").get("intents", []) or []),
        embedder=Embedder(),
        hybrid=HybridCfg.from_config(load("learning").get("commands", {})),
        since=_when(marker.get("last_run")) or datetime.now().astimezone() - timedelta(days=1),
        remote_offsets=marker.get("remote_offsets", {}),
        cfg=cfg,
    )


def cli(args: argparse.Namespace, state: Path) -> int:
    """``--scorecard [--day D]`` / ``--compare D1 D2``; writes nothing. Without
    ``--day`` the present state is measured. Exit 1 = worse, 2 = no such card."""
    from blazend.config import load

    cfg = ScorecardCfg.from_config(load("learning").get("nightly.scorecard", {}))
    if args.compare:
        cards = [read_card(state, d) for d in args.compare]
        for day, card in zip(args.compare, cards, strict=True):
            if card is None:
                print(f"no scorecard for {day}", file=sys.stderr)
                return 2
        verdict = compare(cards[0], cards[1] or {}, cfg)
        print(json.dumps(verdict.to_json(), indent=1))
        return 1 if verdict.verdict == WORSE else 0
    card = read_card(state, args.day) if args.day else _measure_now(state, cfg)
    if card is None:
        print(f"no scorecard for {args.day}", file=sys.stderr)
        return 2
    print(json.dumps(_short(card), ensure_ascii=False, indent=1))
    return 0
