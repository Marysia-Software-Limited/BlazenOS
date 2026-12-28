"""Unit tests for the shared-memory audio ring (`blazend.domains.voice_input.adapters.rpi5.audio`).

Exercises the Python writer/reader pair; the byte layout must match the Rust
`blazend-audio-in` `ring.rs` producer (header magic/version/fields).
"""

from __future__ import annotations

import numpy as np
import pytest

from blazend.domains.voice_input.adapters.rpi5.audio import (
    HEADER_BYTES,
    MAGIC,
    RingReader,
    RingWriter,
)


def test_header_and_roundtrip(tmp_path):
    path = tmp_path / "ring.shm"
    with RingWriter(path, sample_rate=16_000, channels=1, capacity_frames=8) as w:
        w.push(np.array([1, 2, 3, 4], dtype=np.int16))
        assert w.write_pos == 4

    # header bytes are the cross-language contract
    raw = path.read_bytes()
    assert raw[0:4] == MAGIC
    assert len(raw) == HEADER_BYTES + 8 * 2

    with RingReader(path) as r:
        assert (r.sample_rate, r.channels, r.capacity) == (16_000, 1, 8)
        assert r.write_pos == 4
        assert list(r.read_range(0, 4)) == [1, 2, 3, 4]


@pytest.mark.parametrize(
    ("pushes", "begin", "end", "frames"),
    [
        # [2,6) = the four most recent, in order, after slots 0,1 were overwritten
        pytest.param([[10, 20, 30, 40], [50, 60]], 2, 6, [30, 40, 50, 60], id="wraparound"),
        # asks 10, only 4 survive
        pytest.param([list(range(10))], 0, 10, [6, 7, 8, 9], id="clamped-to-capacity"),
        pytest.param([], 0, 0, [], id="empty"),
    ],
)
def test_read_range_of_a_four_frame_ring(tmp_path, pushes, begin, end, frames):
    path = tmp_path / "ring.shm"
    with RingWriter(path, capacity_frames=4) as w:
        for push in pushes:
            w.push(np.array(push, dtype=np.int16))
        assert w.write_pos == sum(map(len, pushes))
    with RingReader(path) as r:
        assert list(r.read_range(begin, end)) == frames
