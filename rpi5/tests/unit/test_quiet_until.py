"""quiet-until marker: naive and zoned ISO stamps both work (2026-10-12 fix)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from blazend.domains.systems.adapters.rpi5.orchestrator.supervisor import _quiet_until_active


@pytest.mark.parametrize("tz", [UTC, None], ids=["zoned", "naive"])
def test_quiet_until_the_stamp(tz):
    # A zoned stamp used to raise TypeError (naive vs aware).
    now = datetime.now(tz)
    assert _quiet_until_active((now + timedelta(minutes=5)).isoformat(timespec="seconds"))
    assert not _quiet_until_active((now - timedelta(minutes=5)).isoformat(timespec="seconds"))


def test_junk_raises_value_error():
    with pytest.raises(ValueError):
        _quiet_until_active("tomorrow-ish")
