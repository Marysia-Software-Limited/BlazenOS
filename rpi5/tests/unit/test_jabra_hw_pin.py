"""The Jabra SPEAK 410 hardware stage stays pinned under a softvol (2026-10-12).

On a desktop install the user's volume is the 'JessicaVol' softvol; the
speakerphone's own 'PCM' control must be a fixed 100 % reference, yet the device
keeps dropping it to 3/11 (-24 dB) on its own. Every volume touch re-pins it.
On the appliance (PCM *is* the user's volume) nothing extra is issued.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from blazend.domains.systems.adapters.rpi5.orchestrator import supervisor

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def orch(tmp_path, monkeypatch):
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", str(REPO / "configs"))
    return supervisor.Orchestrator(peers=("wake",), runtime_dir_=tmp_path)


@pytest.mark.parametrize(("mixer", "calls"), [
    pytest.param("JessicaVol", [
        ["amixer", "-c", "USB", "set", "PCM", "100%", "unmute"],
        ["amixer", "-c", "USB", "set", "JessicaVol", "50%"],
    ], id="softvol-repins-hardware-stage"),
    pytest.param("PCM", [["amixer", "-c", "USB", "set", "PCM", "50%"]], id="appliance-touches-only-pcm"),
])
def test_amixer_calls(orch, monkeypatch, mixer, calls):
    monkeypatch.setattr(supervisor, "_JABRA_CARD", "USB")
    monkeypatch.setattr(supervisor, "_JABRA_MIXER", mixer)
    issued: list[list[str]] = []
    monkeypatch.setattr(supervisor.subprocess, "run", lambda cmd, **kw: issued.append(list(cmd)))
    orch._amixer("50%")
    assert issued == calls


def test_the_test_run_itself_has_no_mixer_card():
    """conftest empties BLAZEN_MIXER_CARD: an Orchestrator built in a test must
    not move the volume of the machine the tests run on."""
    assert supervisor._JABRA_CARD == ""
