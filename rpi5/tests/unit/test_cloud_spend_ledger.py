"""Cloud calls made outside the model router are booked in the owner's spend
ledger and refused when the allowance is used up (2026-12-24)."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

import llm_gate.llm.openai as gate_openai
import pytest
from llm_gate.routing.cloud_budget import CloudBudget

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant import gemini as gem
from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.engine import Assistant
from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.news import NewsClient
from blazend.domains.ai_orchestrator.adapters.rpi5.inference import InferenceServer
from blazend.domains.ai_orchestrator.adapters.rpi5.tools import Tools
from blazend.domains.context.adapters.rpi5.memory import MemoryStore
from blazend.i18n import msg

REPO = Path(__file__).resolve().parents[3]
CHAT = {"model": "gpt-5.5", "choices": [{"message": {"content": "Hej."}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 20}}
RESEARCH = {"model": "gpt-5.5", "usage": {"input_tokens": 900, "output_tokens": 80},
            "output": [{"type": "message",
                        "content": [{"type": "output_text", "text": "Wieści."}]}]}
GEMINI = {"candidates": [{"content": {"parts": [{"text": "Odpowiedź."}]}}],
          "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 200,
                            "thoughtsTokenCount": 50, "toolUsePromptTokenCount": 30}}


class _NoLlm:
    available = False


class Site:
    """A site with a budget, both cloud keys and a fake network."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root, self.calls = root, []
        self.ledger = root / "spend.jsonl"
        self.gemini_answer: Any = GEMINI
        monkeypatch.setenv("BLAZEN_CONFIG_ROOT", f"{REPO / 'configs'}{os.pathsep}{root}")
        monkeypatch.setenv("OPENAI_API_KEY", "k")
        monkeypatch.setenv("GEMINI_API_KEY", "k")
        monkeypatch.setattr(gate_openai, "_http_transport", self._openai)
        monkeypatch.setattr(gem, "_http_transport", self._gemini)
        self.budget()

    def budget(self, monthly: float = 200) -> None:
        # headroom: the allowance must not depend on the day the test runs
        (self.root / "llm.yaml").write_text(json.dumps({"budget": {
            "monthly_usd": monthly, "headroom_usd": 50, "ledger": str(self.ledger)}}))

    def _openai(self, url: str, _headers: Any, _body: Any,
                _timeout: Any = None) -> dict[str, Any]:
        self.calls.append("openai")
        return RESEARCH if url.endswith("/responses") else CHAT

    def _gemini(self, _url: str, _body: Any) -> dict[str, Any]:
        self.calls.append("gemini")
        if isinstance(self.gemini_answer, BaseException):
            raise self.gemini_answer
        return self.gemini_answer

    def rows(self) -> list[dict[str, Any]]:
        if not self.ledger.exists():
            return []
        return [json.loads(x) for x in self.ledger.read_text().splitlines()]

    def held(self) -> float:
        return CloudBudget(path=self.ledger).held()


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Site:
    return Site(tmp_path, monkeypatch)


def _tools(tmp_path: Path) -> Tools:
    return Tools(memory=MemoryStore(tmp_path / "m.json"), news=NewsClient(transport=lambda _u: ""))


def test_inference_books_openai(site: Site) -> None:
    srv = InferenceServer(primary=_NoLlm())  # type: ignore[arg-type]
    assert srv.infer(prompt="hej", system=None, backend="openai", lang="pl") == "Hej."
    (row,) = site.rows()
    assert (row["purpose"], row["input_tokens"], row["output_tokens"]) == ("openai", 100, 20)


def test_news_research_books_openai(site: Site, tmp_path: Path) -> None:
    assert _tools(tmp_path).news_brief("pl").text == "Wieści."
    (row,) = site.rows()
    assert (row["purpose"], row["input_tokens"], row["output_tokens"]) == ("openai", 900, 80)


def test_the_voice_runner_books_openai(site: Site, monkeypatch: pytest.MonkeyPatch,
                                       tmp_path: Path) -> None:
    from blazend.domains.voice_input.adapters.rpi5.voice import runner

    monkeypatch.setenv("BLAZEN_DATA_DIR", str(tmp_path / "data"))
    r = runner.build_runner(capturer=object(), sink=object(),  # type: ignore[arg-type]
                            capture_s=1.0, status_led=object())  # type: ignore[arg-type]
    assert r.brain.openai is not None and r.brain.openai.chat("hej") == "Hej."
    assert [row["purpose"] for row in site.rows()] == ["openai"]


def test_gemini_is_booked_in_dollars(site: Site, tmp_path: Path) -> None:
    assert _tools(tmp_path).web_lookup("co nowego", "pl").text == "Odpowiedź."
    (row,) = site.rows()
    assert row["who"] == "gemini" and row["model"] == gem.DEFAULT_MODEL
    assert (row["input_tokens"], row["output_tokens"]) == (1030, 250)
    # No Gemini price: llm-gate counts an unlisted model at its dearest one.
    assert row["usd"] == pytest.approx((1030 * 10 + 250 * 50) / 1e6)
    assert site.held() == 0


def test_a_spent_budget_refuses_every_call_and_the_fallbacks_speak(
        site: Site, tmp_path: Path) -> None:
    site.budget(monthly=0)
    srv = InferenceServer(primary=_NoLlm())  # type: ignore[arg-type]
    assert srv.infer(prompt="hej", system=None, backend="openai", lang="pl") == \
        msg("llm.no_backend", "pl")
    tools = _tools(tmp_path)
    assert not tools.news_brief("pl").ok  # the (empty) RSS floor
    for lang in ("pl", "en"):
        assert tools.web_lookup("co nowego", lang).text == msg("budget.cloud_spent", lang)
    a = Assistant(memory=MemoryStore(tmp_path / "m.json"), always_awake=True)
    r = a.route("sprawdź jak się masz?", now=datetime(2026, 12, 24, 14))
    assert r.text == msg("budget.cloud_spent", "pl")
    assert site.calls == [] and site.rows() == []


def test_a_gemini_call_without_a_known_cost(site: Site) -> None:
    client = gem.GeminiClient()
    site.gemini_answer = gem.GeminiError("Gemini HTTP 429")  # answered with an error: free
    with pytest.raises(gem.GeminiError):
        client.chat("hej")
    assert site.rows() == [] and site.held() == 0
    site.gemini_answer = TimeoutError()  # sent, never answered
    with pytest.raises(TimeoutError):
        client.chat("hej")
    site.gemini_answer = {k: v for k, v in GEMINI.items() if k != "usageMetadata"}
    assert client.chat("hej") == "Odpowiedź."
    rows = site.rows()
    assert len(rows) == 2 and all(r["unsettled"] and r["usd"] > 0 for r in rows)


def test_without_a_budget_block_nothing_is_metered(site: Site, tmp_path: Path) -> None:
    (tmp_path / "llm.yaml").unlink()  # the shipped default (the Pi)
    assert _tools(tmp_path).web_lookup("co nowego", "pl").ok
    assert _tools(tmp_path).news_brief("pl").text == "Wieści."
    assert site.calls == ["gemini", "openai"] and site.rows() == []


def test_a_broken_budget_turns_the_cloud_off_without_a_crash(site: Site, tmp_path: Path) -> None:
    (tmp_path / "llm.yaml").write_text("budget: {daily_avg_usd: dwa}\n")
    srv = InferenceServer(primary=_NoLlm())  # type: ignore[arg-type]
    assert srv.infer(prompt="hej", system=None, backend=None, lang="pl") == \
        msg("llm.no_backend", "pl")
    assert site.calls == []
