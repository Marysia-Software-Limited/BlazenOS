"""Tier 0 — the depth-independent repo-root helper.

Guards against the fixed-``parents[N]`` bug: modules can move within the domain
tree without breaking repo-relative path math (the dev fallback for models/).
"""

from __future__ import annotations

from blazend._paths import repo_root


def test_repo_root_finds_monorepo():
    root = repo_root()
    # The marker the helper looks for, plus a sibling, must both be present.
    assert (root / "rpi5" / "pyproject.toml").is_file()
    assert (root / "configs").is_dir()
