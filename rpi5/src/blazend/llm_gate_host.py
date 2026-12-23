"""blazen's wiring of the ``llm_gate`` package (stage 2, 2026-12-23).

The gateway, the knowledge base, the model router, the spend ledger, the LLM
backends and the owner notices live in the public package ``llm_gate``
(``domains/llm-gate``). Inside a blazen process they must see exactly what the
embedded copies saw before the split, so :func:`install` (run when ``blazend``
is imported) hands llm-gate:

* blazen's config loader (``blazend.config``: ``/usr/share/blazen/defaults`` →
  ``/etc/blazen`` → overrides, or ``BLAZEN_CONFIG_ROOT``) — so ``llm.yaml``,
  ``rag.yaml``, ``notify.yaml`` and ``phrases.yaml`` come from blazen's files,
  which carry every key llm-gate reads (``rpi5/tests/unit/test_llm_gate_config.py``);
* blazen's directories: state = the parent of ``BLAZEN_DATA_DIR`` (else
  ``/var/lib/blazen``), runtime = ``blazend.ipc.runtime_dir()``, models =
  ``BLAZEN_MODELS_DIR`` (else ``<repo>/models``), mesh = ``BLAZEN_MESH`` (else
  ``/etc/blazen/mesh.yaml`` when it exists).

The package's own programs run standalone too (``python -m llm_gate.gateway``,
``python -m llm_gate.knowledge``); they then read ``BLAZEN_CONFIG_ROOT`` and
the ``BLAZEN_*`` directories their units set. ``python -m blazend.llm_gate_host
owner|rag …`` runs a package CLI with this wiring (``scripts/jessica`` uses it).
"""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path
from typing import Any

DEFAULT_MESH = Path("/etc/blazen/mesh.yaml")
_PROGRAMS = {"owner": "llm_gate.owner.cli", "rag": "llm_gate.knowledge.cli"}


def _load(name: str) -> Any:
    from blazend.config import load

    return load(name)


def state_dir() -> Path:
    """``<state>``: beside ``BLAZEN_DATA_DIR`` (``rag/``, ``cloud-spend.jsonl``,
    ``proxy/``), else ``/var/lib/blazen``."""
    d = os.environ.get("BLAZEN_DATA_DIR")
    return Path(d).parent if d else Path("/var/lib/blazen")


def runtime_dir() -> Path:
    from blazend.ipc import runtime_dir as blazen_runtime

    return blazen_runtime()


def models_dir() -> Path:
    from blazend._paths import repo_root

    d = os.environ.get("BLAZEN_MODELS_DIR")
    return Path(d) if d else repo_root() / "models"


def mesh_file() -> Path | None:
    """The deployed mesh registry, or ``None`` (the router then uses no mesh)."""
    if p := os.environ.get("BLAZEN_MESH"):
        return Path(p)
    return DEFAULT_MESH if DEFAULT_MESH.exists() else None


def install() -> None:
    """Point llm-gate at blazen's config loader and directories (idempotent)."""
    from llm_gate import config, paths

    config.set_loader(_load)
    paths.set_host_dirs(state=state_dir, runtime=runtime_dir, models=models_dir, mesh=mesh_file)


def main(argv: list[str] | None = None) -> int:
    """``python -m blazend.llm_gate_host owner|rag [args…]``."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in _PROGRAMS:
        print(f"usage: python -m blazend.llm_gate_host {{{'|'.join(_PROGRAMS)}}} [args…]",
              file=sys.stderr)
        return 2
    install()
    program = importlib.import_module(_PROGRAMS[args[0]])
    return int(program.main(args[1:]))


if __name__ == "__main__":
    raise SystemExit(main())
