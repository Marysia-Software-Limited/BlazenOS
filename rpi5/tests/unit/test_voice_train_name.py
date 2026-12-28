"""Unit tests for the voice-training finale: learning how to address the owner.

`_extract_address` turns the spoken answer to "jak mam się do ciebie zwracać?"
into the profile address form. Offline, no audio. PL + EN parity per
CLAUDE.md §8.
"""

from __future__ import annotations

import pytest

from blazend.domains.systems.adapters.rpi5.orchestrator.supervisor import _extract_address


@pytest.mark.parametrize(("spoken", "expected"), [
    ("Błazen", "Błazen"),
    ("błazen.", "Błazen"),
    ("Mów mi Błazen.", "Błazen"),
    ("mów do mnie Błazen", "Błazen"),
    ("nazywaj mnie Błazen", "Błazen"),
    ("zwracaj się do mnie per pan doktor", "Pan doktor"),
    ("mam na imię Marek", "Marek"),
    ("jestem Marek", "Marek"),
    ("Ben", "Ben"),
    ("call me Ben", "Ben"),
    ("my name is Ben", "Ben"),
    ("I'm Ben", "Ben"),
])
def test_address_is_taken_from_the_answer(spoken, expected):
    assert _extract_address(spoken) == expected


@pytest.mark.parametrize("spoken", [
    # More than four words is a mis-capture, not an address — the caller
    # retries instead of storing a sentence as the owner's name.
    "no wiesz, to zależy od dnia i pory roku",
    "", "  .,! ",
    # Live 2026-09-08 15:56: an empty name window transcribed to whisper's
    # stock "Dziękuje za uwagę" and Jessica addressed the owner with it.
    "Dziękuje za uwagę", "Dziękuję za oglądanie.", "Zapraszam na kolejny film",
])
def test_no_address_in_the_answer(spoken):
    assert _extract_address(spoken) == ""
