"""Tier 0 — the internet-radio directory (resolves spoken names to streams).

Runs against the shipped ``configs/radio.yaml`` so it also guards the catalogue.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.radio import RadioDirectory

REPO = Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def _config_root(monkeypatch):
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", str(REPO / "configs"))


def test_default_station_is_trojka():
    d = RadioDirectory()
    assert d.default_station() is not None and d.default_station().id == "trojka"


@pytest.mark.parametrize(("said", "station"), [
    ("włącz trójkę", "trojka"),
    ("puść trojka", "trojka"),  # accent-insensitive
    ("puść Radio Kraków", "radio-krakow"),
    ("włącz off radio kraków", "off-radio-krakow"),  # beats the shorter "radio kraków"
    ("włącz radio", None),
])
def test_resolve(said, station):
    found = RadioDirectory().resolve(said)
    assert (found.id if found else None) == station


def test_every_station_has_a_url():
    for s in RadioDirectory().stations:
        assert s.url.startswith("http")


def test_offer_includes_headliners():
    names = [s.name for s in RadioDirectory().offer()]
    assert "Trójka" in names and "Radio Kraków" in names


def test_empty_directory_without_config(monkeypatch):
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", "/nonexistent-dir-xyz")
    d = RadioDirectory()
    assert not d.available and d.resolve("trójka") is None
