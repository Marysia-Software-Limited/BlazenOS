"""Tier 0 — night task 2026-12-24 (transkrypcja): the nightly review saw 2278
segments waiting for another night. Wake/owner prioritisation already exists
(see test_nightly_findings.py); what was missing was budget: the appliance
default of ``nightly.max_segments`` has to carry a day of segments. This test
pins the shipped default — it fails while the config still says 4000."""

from __future__ import annotations

from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[3]


def test_the_appliance_default_budget_covers_a_day_of_segments():
    cfg = yaml.safe_load((REPO / "configs" / "learning.yaml").read_text(encoding="utf-8"))
    budget = int(cfg["nightly"]["max_segments"])
    # A busy day (the review counted 2278 waiting) plus slack for the next one.
    assert budget >= 6000, (
        f"nightly.max_segments={budget}: a day of segments waits for the next night"
    )


def test_the_budget_is_read_from_the_config():
    from blazend.domains.ai_orchestrator.adapters.rpi5.learning.self_improve import (
        NightlyCfg,
    )

    d = yaml.safe_load((REPO / "configs" / "learning.yaml").read_text(encoding="utf-8"))
    assert NightlyCfg.from_config(d["nightly"]).max_segments == int(
        d["nightly"]["max_segments"]
    )