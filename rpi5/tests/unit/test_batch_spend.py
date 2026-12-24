"""The nightly Claude batch reserves its cost when it is sent and settles it when
the outcome is known; an unknown outcome counts in full (2026-12-24)."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from llm_gate.routing import cloud_budget
from llm_gate.routing.cloud_budget import NIGHT, CloudBudget

from blazend.domains.ai_orchestrator.adapters.rpi5.learning import day_review as dr

ACTUAL = (20000 * 4 + 4000 * 20) / 1e6 / 2


class _Batches:
    """``ends_after`` polls the batch ends with ``result``."""

    def __init__(self, budget: CloudBudget, result: str = "succeeded", ends_after: int = 1,
                 ) -> None:
        self.budget, self.result, self.ends_after = budget, result, ends_after
        self.polls = 0
        self.held_at_create = 0.0
        self.fail: dict[str, BaseException] = {}
        self.on_poll: Callable[[], None] = lambda: None
        self.usage: Any = {"input_tokens": 20000, "output_tokens": 4000}
        self.cancelled = False
        self.deleted = False

    def _batch(self, status: str) -> Any:
        return SimpleNamespace(id="b1", processing_status=status)

    def create(self, *, requests: list[Any]) -> Any:
        self.held_at_create = self.budget.held()
        if "create" in self.fail:
            raise self.fail["create"]
        return self._batch("in_progress")

    def retrieve(self, bid: str) -> Any:
        self.polls += 1
        self.on_poll()
        if "retrieve" in self.fail:
            raise self.fail["retrieve"]
        return self._batch("ended" if self.polls >= self.ends_after else "in_progress")

    def cancel(self, bid: str) -> Any:
        self.cancelled = True
        return self._batch("canceling")

    def results(self, bid: str) -> list[Any]:
        msg = SimpleNamespace(stop_reason="end_turn", model="claude-opus-5-5", usage=self.usage,
                              content=[SimpleNamespace(type="text", text='{"podsumowanie": "ok"}')])
        return [SimpleNamespace(custom_id="day-review", result=SimpleNamespace(
            type=self.result, message=msg if self.result == "succeeded" else None))]

    def delete(self, bid: str) -> None:
        self.deleted = True


@pytest.fixture
def budget(tmp_path: Path) -> CloudBudget:
    return CloudBudget(path=tmp_path / "spend.jsonl", clock=lambda: datetime(2026, 12, 22, 3))


def _run(b: CloudBudget, api: _Batches, *, sleep: Callable[[float], None] = lambda s: None,
         stop: Callable[[], bool] = lambda: False, **cfg: Any) -> tuple[Any, str]:
    client = SimpleNamespace(messages=SimpleNamespace(batches=api))
    return dr.ClaudeBatch(dr.ClaudeCfg(enabled=True, **cfg), b, client=client,
                          sleep=sleep).run("PROMPT", 8000, stop=stop)


def _estimate(b: CloudBudget) -> float:
    return dr.estimate_usd(b, dr.ClaudeCfg().model, len(dr.CLAUDE_SYSTEM) + len("PROMPT"), 8000)


def _rows(b: CloudBudget) -> list[dict[str, Any]]:
    return [json.loads(x) for x in b.path.read_text().splitlines()] if b.path.exists() else []


def test_the_estimate_is_held_while_it_runs_and_replaced_by_the_usage(budget):
    api = _Batches(budget)
    assert _run(budget, api) == ({"podsumowanie": "ok"}, "ok")
    assert api.held_at_create == pytest.approx(_estimate(budget), abs=1e-5)
    assert budget.held() == 0 and budget.today_spent() == pytest.approx(ACTUAL)
    assert len(_rows(budget)) == 1


@pytest.mark.parametrize("result", ["errored", "expired", "canceled"])
def test_an_unbilled_result_costs_nothing(budget, result):
    assert _run(budget, _Batches(budget, result)) == (None, f"wynik: {result}")
    assert budget.held() == 0 and _rows(budget) == []


@pytest.mark.parametrize(("result", "usd"), [("canceled", 0.0), ("succeeded", ACTUAL)])
def test_a_cancelled_batch_is_settled_once_it_has_ended(budget, result, usd):
    api = _Batches(budget, result, ends_after=2)
    data, status = _run(budget, api, stop=lambda: True)
    assert data is None and status.startswith("przerwane") and api.cancelled
    assert budget.today_spent() == pytest.approx(usd) and budget.held() == 0
    assert api.deleted  # an ended batch can be deleted: nothing stays behind


def _charged(b: CloudBudget) -> None:
    (row,) = _rows(b)
    assert row["unsettled"] and row["usd"] == pytest.approx(_estimate(b), abs=1e-5)
    assert b.held() == 0


def test_a_cancelled_batch_that_does_not_end_counts_in_full(budget):
    assert _run(budget, _Batches(budget, ends_after=10**6), timeout_s=60)[0] is None
    _charged(budget)


@pytest.mark.parametrize("where", ["create", "retrieve"])
def test_a_crash_with_an_unknown_outcome_counts_in_full(budget, where):
    api = _Batches(budget)
    api.fail[where] = TimeoutError()
    with pytest.raises(TimeoutError):
        _run(budget, api)
    _charged(budget)


def test_a_result_without_usage_counts_in_full(budget):
    api = _Batches(budget)
    api.usage = None
    assert _run(budget, api)[1] == "ok"
    _charged(budget)


def test_a_refused_request_costs_nothing(budget):
    class Refused(Exception):
        status_code = 400

    api = _Batches(budget)
    api.fail["create"] = Refused()
    with pytest.raises(Refused):
        _run(budget, api)
    assert budget.held() == 0 and _rows(budget) == []


def test_no_room_no_batch(tmp_path):
    b = CloudBudget(path=tmp_path / "s.jsonl", monthly_usd=0.01)
    api = _Batches(b)
    data, status = _run(b, api)
    assert data is None and "wyczerpany" in status and api.polls == 0 and api.held_at_create == 0


def test_the_reservation_outlives_its_ttl_while_the_batch_runs(budget, monkeypatch):
    """A batch takes hours, a reservation expires after 15 minutes: any other
    process that opens the ledger would then book it, and it would count twice."""
    now = [1_000_000.0]
    monkeypatch.setattr(cloud_budget.time, "time", lambda: now[0])

    def sleep(s: float) -> None:
        now[0] += s

    api = _Batches(budget, ends_after=240)  # two hours
    other = CloudBudget(path=budget.path, clock=budget.clock)
    held: list[float] = []

    def look() -> None:
        other.left(NIGHT)
        held.append(other.held())

    api.on_poll = look
    assert _run(budget, api, sleep=sleep)[1] == "ok"
    assert min(held) == pytest.approx(_estimate(budget), abs=1e-5)
    assert len(_rows(budget)) == 1 and budget.today_spent() == pytest.approx(ACTUAL)
