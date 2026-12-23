"""The owner's Claude budget ($200/month, ~$2/day) and the nightly day review
(local digest → Claude last → RAG tuning), 2026-12-22."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.anthropic_llm import AnthropicLlm
from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.command_index import IntentMatcher
from blazend.domains.ai_orchestrator.adapters.rpi5.learning import day_review as dr
from blazend.domains.ai_orchestrator.adapters.rpi5.learning.self_improve import (
    Report,
    ReviewItem,
    ReviewResult,
)
from blazend.domains.ai_orchestrator.core.cloud_budget import DAY, NIGHT, CloudBudget

REPO = Path(__file__).resolve().parents[3]
INTENTS = yaml.safe_load((REPO / "configs" / "intents" / "system.yaml").read_text(
    encoding="utf-8"))["intents"]
SEED = yaml.safe_load((REPO / "configs" / "command-examples.yaml").read_text(encoding="utf-8"))


def _budget(tmp_path: Path, now: datetime, **kw: Any) -> CloudBudget:
    return CloudBudget(path=tmp_path / "spend.jsonl", clock=lambda: now, **kw)


# -- budget -----------------------------------------------------------------------------


def test_cost_uses_opus_prices_and_batch_discount(tmp_path):
    b = _budget(tmp_path, datetime(2026, 12, 22, 12))
    usage = {"input_tokens": 1_000_000, "output_tokens": 100_000}
    assert b.cost("claude-opus-5-5", usage) == pytest.approx(4.0 + 2.0)
    assert b.cost("claude-opus-5-5", usage, batch=True) == pytest.approx(3.0)
    obj = SimpleNamespace(input_tokens=0, output_tokens=0, cache_read_input_tokens=1_000_000,
                          cache_creation_input_tokens=None)
    assert b.cost("claude-opus-5-5", obj) == pytest.approx(0.2)


def test_allowance_is_an_average_with_a_night_reserve(tmp_path):
    now = datetime(2026, 12, 3, 15)
    b = _budget(tmp_path, now)
    assert b.cap_to_date() == pytest.approx(2.0 * 3 + 2.0)
    assert b.left(NIGHT) == pytest.approx(8.0) and b.left(DAY) == pytest.approx(7.4)
    b.record(DAY, "claude-opus-5-5", {"input_tokens": 1_000_000, "output_tokens": 150_000})
    assert b.month_spent() == pytest.approx(7.0) and b.today_spent() == pytest.approx(7.0)
    assert b.allows(DAY) and not b.allows(DAY, estimate_usd=0.5)
    assert b.allows(NIGHT, estimate_usd=0.5)
    # Last month's spend doesn't count; the monthly cap does.
    rows = [json.loads(x) for x in b.path.read_text().splitlines()]
    rows[0]["ts"] = "2026-11-30T23:00:00"
    b.path.write_text(json.dumps(rows[0]) + "\n")
    assert b.month_spent() == 0.0
    late = _budget(tmp_path, datetime(2026, 12, 31, 12), monthly_usd=50)
    assert late.cap_to_date() == 50


def test_claude_is_skipped_when_over_budget_and_spend_is_recorded(tmp_path):
    now = datetime(2026, 12, 1, 9)
    b = _budget(tmp_path, now, daily_avg_usd=0.01, headroom_usd=0.0, night_reserve_usd=0.0)
    resp = SimpleNamespace(stop_reason="end_turn", model="claude-opus-5-5",
                           content=[SimpleNamespace(type="text", text="Hej.")],
                           usage={"input_tokens": 1000, "output_tokens": 600})
    msgs = SimpleNamespace(create=lambda **kw: resp)
    llm = AnthropicLlm(api_key="k", client=SimpleNamespace(beta=SimpleNamespace(messages=msgs)),
                       budget=b)
    assert llm.available
    assert llm.chat("hej") == "Hej."
    assert b.today_spent() == pytest.approx((1000 * 4 + 600 * 20) / 1e6)
    assert not llm.available  # $0.016 > the $0.01 allowance


def test_router_gives_claude_the_budget(tmp_path, monkeypatch):
    from blazend.domains.ai_orchestrator.core.model_router import ModelRouter, Task

    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    cfg = {"routing": {"tasks": {"open_qa": ["claude"]}},
           "budget": {"monthly_usd": 0, "ledger": str(tmp_path / "s.jsonl")}}
    assert ModelRouter(cfg).first(Task.OPEN_QA) is None  # $0 budget → skipped
    cfg["budget"]["monthly_usd"] = 200
    first = ModelRouter(cfg).first(Task.OPEN_QA)
    assert first is not None and first[1].budget is not None


# -- digest --------------------------------------------------------------------------------


def test_scrub_drops_quotes_of_household_speech():
    heard = ["jutro jedziemy do babci na obiad o drugiej"]
    items = ["„jedziemy do babci na obiad”", "rodzinne wyjazdy", "rodzinne wyjazdy",
             "jutro jedziemy do babci na obiad"]
    assert dr.scrub(items, heard) == ["rodzinne wyjazdy"]


def test_local_digest_counts_topics_without_quotes():
    calls: list[str] = []

    def chat(user: str, system: str) -> str:
        calls.append(user)
        return json.dumps({"tematy": ["pogoda", "gotowanie"],
                           "niespelnione": ["pytanie o pogodę bez odpowiedzi"],
                           "propozycje": ["prognoza na weekend"]})

    # The real transcript row shape (self_improve writes `speaker_sim`).
    tr = [{"text": "Dżesika, jaka będzie pogoda w weekend?", "speaker_sim": 0.8},
          {"text": "gość mówi coś", "speaker_sim": 0.1},
          {"text": "wykład o mechanice kwantowej z głośnika", "speaker_sim": None}]
    d = dr.local_digest(tr, chat=chat, owner_sim=0.45, day="2026-12-21",
                        search_heard=lambda t: 3)
    assert d["owner_segments"] == 1 and "gość" not in calls[0]
    assert "kwantowej" not in calls[0]  # unscored ≠ owner
    assert d["topics"][0]["earlier_days"] == 3
    assert d["unmet"] == ["pytanie o pogodę bez odpowiedzi"]
    assert dr.local_digest(tr, chat=None, owner_sim=0.45, day="d")["note"]


# -- Claude step ------------------------------------------------------------------------------


def _learn(tmp_path: Path) -> Path:
    learn = tmp_path / "learning"
    (learn / "conversations").mkdir(parents=True)
    rows = [{"ts": "2026-12-21T10:00:00+00:00", "outcome": "not_understood",
             "text": "Dżesika, daj coś z jazzu", "intent": ""},
            {"ts": "2026-12-21T11:00:00+00:00", "outcome": "executed",
             "text": "Dżesika, puść Trójkę", "intent": "radio_play", "route": ""}]
    (learn / "events.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (learn / "conversations" / "2026-12-21.jsonl").write_text(json.dumps(
        {"ts": "2026-12-21T12:00:00", "text": "Dlaczego niebo jest niebieskie?",
         "reply": "Bo rozpraszanie Rayleigha.", "engine": "claude"}) + "\n")
    return learn


def test_history_holds_what_was_said_to_jessica(tmp_path):
    turns = dr.load_history(_learn(tmp_path), None, {"jessica-ts": [
        {"ts": "2026-12-21T13:00:00+00:00", "outcome": "denied", "text": "wyłącz radio"}]})
    assert [t.outcome for t in turns] == ["not_understood", "executed", "chat", "denied"]
    assert turns[3].node == "jessica-ts" and turns[3].failed
    assert "odp. [claude]" in turns[2].line()


def test_claude_proposals_are_validated_by_the_triggers(tmp_path):
    turns = dr.load_history(_learn(tmp_path), None, {})
    out = dr.ClaudeOutcome()
    data = {"polecenia": [
        {"wypowiedz": "Dżesika, daj coś z jazzu", "polecenie": "music_play",
         "zdanie": "zagraj jazz"},
        {"wypowiedz": "zmyślona wypowiedź", "polecenie": "music_play", "zdanie": "zagraj jazz"},
        {"wypowiedz": "Dżesika, daj coś z jazzu", "polecenie": "music_play",
         "zdanie": "bla bla"}],
        "propozycje": [{"obszar": "triggery", "zmiana": "dodać 'daj coś z'", "powod": "x"}],
        "pytania_rag": [], "podsumowanie": "Dobry dzień."}
    dr.validate(data, turns, IntentMatcher(INTENTS), set(SEED["intents"]), out)
    assert [(e.intent, e.text, e.source) for e in out.examples] == [
        ("music_play", "Dżesika, daj coś z jazzu", "claude")]
    assert len(out.rejected) == 2 and out.lexicon == ["zagraj jazz"]
    assert out.proposals[0]["obszar"] == "triggery" and out.summary == "Dobry dzień."


def test_request_is_shrunk_to_the_night_allowance(tmp_path):
    b = _budget(tmp_path, datetime(2026, 12, 22, 3))
    turns = [dr.Turn(ts=f"2026-12-21T{h:02d}:00", text="x" * 2000, outcome="executed")
             for h in range(20)]
    turns.append(dr.Turn(ts="2026-12-21T21:00", text="nie wyszło", outcome="not_understood"))
    cfg = dr.ClaudeCfg(max_tokens=16000, min_tokens=6000)

    def make(ts: list[dr.Turn]) -> str:
        return "\n".join(t.line() for t in ts)

    full = dr.fit(list(turns), make, b, cfg, 10.0)
    assert full is not None and len(full[0]) == 21 and full[2] == 16000
    small = dr.fit(list(turns), make, b, cfg, 0.075)
    assert small is not None and small[2] == 6000 and len(small[0]) < 21
    assert any(t.failed for t in small[0])  # the failure is kept longest
    assert dr.estimate_usd(b, cfg.model, len(small[1]), small[2]) <= 0.075
    assert dr.fit(list(turns), make, b, cfg, 0.0001) is None


class _Batches:
    def __init__(self, text: str, stop: str = "end_turn") -> None:
        self.text, self.stop = text, stop
        self.created: list[Any] = []
        self.deleted: list[str] = []
        self.polls = 0

    def create(self, *, requests: list[dict[str, Any]]) -> Any:
        self.created.append(requests)
        return SimpleNamespace(id="b1", processing_status="in_progress")

    def retrieve(self, bid: str) -> Any:
        self.polls += 1
        return SimpleNamespace(id=bid, processing_status="ended")

    def results(self, bid: str) -> list[Any]:
        msg = SimpleNamespace(stop_reason=self.stop, model="claude-opus-5-5",
                              usage={"input_tokens": 20000, "output_tokens": 4000},
                              content=[SimpleNamespace(type="thinking", text=""),
                                       SimpleNamespace(type="text", text=self.text)])
        return [SimpleNamespace(custom_id="day-review",
                                result=SimpleNamespace(type="succeeded", message=msg))]

    def cancel(self, bid: str) -> None:
        pass

    def delete(self, bid: str) -> None:
        self.deleted.append(bid)


def test_batch_request_is_recorded_parsed_and_deleted(tmp_path):
    b = _budget(tmp_path, datetime(2026, 12, 22, 3))
    batches = _Batches(json.dumps({"polecenia": [], "pytania_rag": [], "propozycje": [],
                                   "podsumowanie": "ok"}))
    client = SimpleNamespace(messages=SimpleNamespace(batches=batches))
    cb = dr.ClaudeBatch(dr.ClaudeCfg(enabled=True), b, client=client, sleep=lambda s: None)
    data, status = cb.run("PROMPT", 8000)
    assert status == "ok" and data is not None and data["podsumowanie"] == "ok"
    params = batches.created[0][0]["params"]
    assert params["output_config"]["format"]["type"] == "json_schema"
    assert "fallbacks" not in params and params["thinking"] == {"type": "adaptive"}
    assert batches.deleted == ["b1"]
    assert b.today_spent() == pytest.approx((20000 * 4 + 4000 * 20) / 1e6 / 2)
    bad = _Batches("{}", stop="max_tokens")
    cb = dr.ClaudeBatch(dr.ClaudeCfg(enabled=True), b,
                        client=SimpleNamespace(messages=SimpleNamespace(batches=bad)),
                        sleep=lambda s: None)
    assert cb.run("P", 8000) == (None, "stop_reason: max_tokens")


def test_review_day_sends_no_heard_text_and_learns(tmp_path):
    learn = _learn(tmp_path)
    b = _budget(tmp_path, datetime(2026, 12, 22, 3))
    answer = {"polecenia": [{"wypowiedz": "Dżesika, daj coś z jazzu",
                             "polecenie": "music_play", "zdanie": "zagraj jazz"}],
              "pytania_rag": [], "propozycje": [], "podsumowanie": "ok"}
    batches = _Batches(json.dumps(answer))
    claude = dr.ClaudeBatch(dr.ClaudeCfg(enabled=True), b,
                            client=SimpleNamespace(messages=SimpleNamespace(batches=batches)),
                            sleep=lambda s: None)
    heard = [{"text": "rozmowa przy kolacji o wakacjach w górach", "speaker_sim": 0.9}]
    deps = dr.DayReviewDeps(
        seed=SEED, matcher=IntentMatcher(INTENTS),
        local_chat=lambda u, s: json.dumps({"tematy": ["wakacje"], "niespelnione": [],
                                            "propozycje": []}),
        budget=b, claude=claude)
    verdicts = [ReviewResult(ReviewItem("rozmowa przy kolacji", "heard"), "not_for_jessica")]
    digest, out, rag = dr.review_day(
        learn=learn, day="2026-12-21", since=None, remote={}, transcripts=heard,
        verdicts=verdicts, report={"day": "2026-12-21"}, deps=deps,
        ccfg=dr.ClaudeCfg(enabled=True), owner_sim=0.45, allowed=set(SEED["intents"]))
    prompt = batches.created[0][0]["params"]["messages"][0]["content"]
    assert "kolacji" not in prompt and "wakacje" in prompt  # digest yes, quotes no
    assert "Dżesika, daj coś z jazzu" in prompt and "Rayleigha" in prompt
    assert out.status == "ok" and out.examples[0].intent == "music_play"
    assert (learn / "digest" / "2026-12-21.json").exists() and rag is None


def test_review_day_without_key_is_skipped(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    b = _budget(tmp_path, datetime(2026, 12, 22, 3))
    deps = dr.DayReviewDeps(seed=SEED, matcher=IntentMatcher(INTENTS), local_chat=None,
                            budget=b, claude=dr.ClaudeBatch(dr.ClaudeCfg(enabled=True), b))
    _d, out, _r = dr.review_day(
        learn=_learn(tmp_path), day="d", since=None, remote={}, transcripts=[], verdicts=[],
        report={}, deps=deps, ccfg=dr.ClaudeCfg(enabled=True), owner_sim=0.45, allowed=set())
    assert "ANTHROPIC_API_KEY" in out.status and b.today_spent() == 0


def test_report_shows_the_claude_section_and_budget_note():
    rep = Report(day="2026-12-21", started="x")
    rep.claude = {"status": "budżet Claude wyczerpany (zostało $0.01)", "usd": 0.0,
                  "proposals": [{"obszar": "a", "zmiana": "b", "powod": "c"}]}
    rep.spend = {"today": 1.0, "month": 40.0, "monthly": 200, "cap_to_date": 46.0}
    md = rep.to_markdown()
    assert "## Claude (ostatni krok nocy)" in md and "Propozycje Claude" in md
    assert "$40.00 z $200" in md
    assert "wyczerpany" in rep.summary_pl() and "used up" in rep.summary_en()
