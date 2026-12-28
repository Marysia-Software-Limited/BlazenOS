"""blazen's configs drive the llm_gate package (stage 2, 2026-12-23).

In a blazen process llm_gate reads ``llm.yaml``, ``rag.yaml``, ``notify.yaml``
and ``phrases.yaml`` through blazen's loader, and the standalone package
programs on paul read them through ``BLAZEN_CONFIG_ROOT`` — which REPLACES the
package defaults. So blazen's four files must carry every key llm_gate reads:
a missing key would silently fall to a code default and change behaviour. The
few package keys blazen leaves out on purpose are listed with the reason.

Also pins the shipped values that were hard-coded in the embedded copies:
the served model names, the wake word in spoken answers, the system snapshot
(units, report folders, private folders, title), the transcript sources, and
the shipped-off switches.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from llm_gate.config import PACKAGE_DEFAULTS
from llm_gate.config import load as gate_load
from llm_gate.gateway.server import models_from_config
from llm_gate.knowledge import system_state
from llm_gate.knowledge.sources import load_sources
from llm_gate.llm.localllm import LocalLlm, resolve_model_path
from llm_gate.routing.model_router import ModelRouter, Task

REPO = Path(__file__).resolve().parents[3]
CONFIGS = REPO / "configs"
NAMES = ("llm", "rag", "notify", "phrases")

# Package keys blazen's files leave out on purpose (prefix match on the dotted path).
INTENTIONALLY_ABSENT = {
    # Decision 2026-08-09 (Bielik 1.5B only, the Pi never routes to paul's
    # Ollama): these backends are not in blazen's catalogue; nothing routes there.
    "llm": ("routing.backends.bielik-4.5b", "routing.backends.ollama-11b",
            # Renamed: blazen serves jessica-command / jessica-chat / paul-rag.
            "gateway.models.gate-"),
    # The package's example sources; blazen's own are jessica / heard / nas / ….
    "rag": ("sources.notes", "sources.transcripts"),
    "notify": (),
    "phrases": (),
}


def _yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    assert isinstance(data, dict)
    return data


def _paths(node: Any, prefix: str = "") -> Iterator[tuple[str, Any]]:
    if isinstance(node, dict):
        for k, v in node.items():
            p = f"{prefix}.{k}" if prefix else str(k)
            yield p, v
            yield from _paths(v, p)


@pytest.fixture(autouse=True)
def _repo_configs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", str(CONFIGS))


@pytest.mark.parametrize("name", NAMES)
def test_every_key_llm_gate_reads_is_in_blazens_file(name: str) -> None:
    pkg, own = _yaml(PACKAGE_DEFAULTS / f"{name}.yaml"), _yaml(CONFIGS / f"{name}.yaml")
    own_paths = dict(_paths(own))
    missing = [p for p, _v in _paths(pkg)
               if p not in own_paths and not p.startswith(INTENTIONALLY_ABSENT[name])]
    assert missing == [], f"configs/{name}.yaml lacks llm_gate keys: {missing}"
    # A mapping in the package stays a mapping here (a scalar would hide its keys).
    for p, v in _paths(pkg):
        if p in own_paths and isinstance(v, dict):
            assert isinstance(own_paths[p], dict), f"configs/{name}.yaml: {p} is not a mapping"


def test_the_exceptions_are_still_package_keys() -> None:
    """An exception that no longer matches a package key is stale — drop it."""
    for name, prefixes in INTENTIONALLY_ABSENT.items():
        pkg = [p for p, _v in _paths(_yaml(PACKAGE_DEFAULTS / f"{name}.yaml"))]
        for prefix in prefixes:
            assert any(p.startswith(prefix) for p in pkg), (name, prefix)


def test_llm_gate_reads_blazens_files_in_a_blazen_process() -> None:
    for name in NAMES:
        assert gate_load(name).sources == [CONFIGS / f"{name}.yaml"]


# -- the shipped behaviour, unchanged ---------------------------------------------------


def test_shipped_switches_stay_off() -> None:
    llm, rag, notify = gate_load("llm"), gate_load("rag"), gate_load("notify")
    assert rag.get("enabled") is False  # the knowledge base: paul turns it on
    assert notify.get("enabled") is False  # notices: paul turns them on
    assert llm.get("budget") is None  # no metering on the appliance (paul spends)
    gw = llm.get("gateway")
    assert gw["anthropic"] == {"models": {}, "max_tokens_cap": 32768}  # nothing mapped
    assert gw["code_models"] == {} and gw["private_from"] == ["127.0.0.1", "::1"]
    assert gw["ollama"]["enabled"] is False
    assert gw["listen"] == ["127.0.0.1"] and gw["port"] == 18100


def test_served_model_names_are_blazens() -> None:
    served = models_from_config(gate_load("llm").get("gateway.models"))
    assert served == {"jessica-command": Task.COMMAND, "jessica-chat": Task.OPEN_QA,
                      "paul-rag": Task.CODE}
    assert gate_load("llm").get("gateway.language") == "pl"


def test_default_config_routes_everything_local() -> None:
    """POLICY (2026-07-13, node-local processing): with the repo's llm.yaml every
    task routes to the on-device bielik-1.5b — even with an Ollama up and an
    OpenAI key present. No LLM hop leaves the Pi."""

    class _Up:
        available = True

        def chat(self, user: str, **_kw: Any) -> str:
            return user

        def chat_stream(self, user: str, **_kw: Any) -> Iterator[str]:
            yield user

    r = ModelRouter(ollama=_Up(), openai=_Up(), local_factory=lambda _m: _Up())
    for task in (Task.COMMAND, Task.RECOMMEND, Task.OPEN_QA, Task.CODE):
        first = r.first(task)
        assert first is not None and first[0] == "bielik-1.5b"


def test_the_local_model_speaks_as_jessica_from_blazens_llm_yaml(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class _Backend:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str]] = []

        def generate(self, *, system: str, user: str) -> str:
            self.calls.append((system, user))
            return "hej"

    fake = _Backend()
    llm = LocalLlm(backend=fake)
    assert "Dżesika" in llm.system_prompt and "Jessica" in llm.system_prompt
    llm.chat("co słychać?")
    assert "Jessica" in fake.calls[0][0]
    # The GGUF path follows the install layout under BLAZEN_MODELS_DIR.
    monkeypatch.delenv("BLAZEN_LLM_MODEL", raising=False)
    monkeypatch.setenv("BLAZEN_MODELS_DIR", str(tmp_path))
    cfg = gate_load("llm")
    active = cfg.get("active_model")
    file = cfg.get("models", {})[active]["cpu"]["file"]
    assert resolve_model_path(cfg) == tmp_path / "llm" / active / file
    assert LocalLlm().available is False  # the GGUF is absent there


def test_spoken_answers_drop_the_wake_word_as_before() -> None:
    words = gate_load("notify").get("questions.wake_words")
    # The regex the embedded notify.py hard-coded until 2026-12-23.
    assert "(" + "|".join(words) + ")" == r"(d[żz]esik|dziesik|jessic|jessik|jesik)"
    assert gate_load("notify").get("speak") == {"spool_dir": "", "language_file": ""}


def test_the_system_snapshot_keeps_its_units_reports_and_title() -> None:
    system = gate_load("rag").get("sources.system")
    assert system["units"] == ["blazend*", "jessica*"]
    assert system["title"] == "Stan paula"
    specs = system_state.report_specs(system["report_dirs"])
    assert [(s.dirs, s.pattern, s.heading) for s in specs] == [
        ((Path("/var/log/sys-sentinel"), Path("/var/lib/sys-sentinel")), "*report*",
         "Ostatni raport sys-sentinel")]
    assert system["private"] is False and system["collect"] == "system"


def test_transcript_and_memory_sources() -> None:
    cfg = gate_load("rag").data
    sources = {s.name: s for s in load_sources(cfg)}
    heard = cfg["sources"]["heard"]
    assert heard["private"] is True and heard["format"] == "transcripts"
    assert heard["max_kb"] * 1024 >= 2 * 1024 * 1024  # a day is ~1.2 MB
    assert sources["heard"].fmt == "transcripts" and sources["heard"].private
    # Jessica's memory is ordinary private files (never the transcript format).
    assert sources["jessica"].fmt == "" and sources["jessica"].private
    assert all(not s.enabled for s in sources.values())


def test_nas_default_indexes_documents_only(tmp_path: Path) -> None:
    from llm_gate.knowledge.sources import iter_files

    cfg = _yaml(CONFIGS / "rag.yaml")
    nas_cfg = dict(cfg["sources"]["nas"], paths=[str(tmp_path)], enabled=True)
    for name in ["SKAN.PDF", "umowa.docx", "notes.txt", "main.c", "build.log", "a.odt"]:
        (tmp_path / name).write_bytes(b"x")
    nas = next(s for s in load_sources({"sources": {"nas": nas_cfg}}) if s.name == "nas")
    assert sorted(p.name for _r, p in iter_files(nas)) == ["SKAN.PDF", "a.odt", "umowa.docx"]


def test_a_confirmation_is_worded_as_llm_gate_ships_it() -> None:
    """Said back to the owner, then heard by the microphone: llm-gate tests that
    no piece of its sentences reads as a yes. Ours must be those sentences."""
    ours = yaml.safe_load((CONFIGS / "phrases.yaml").read_text(encoding="utf-8"))
    package = yaml.safe_load((PACKAGE_DEFAULTS / "phrases.yaml").read_text(encoding="utf-8"))
    for key in ("proxy.confirm_value", "proxy.confirm_yes_no", "proxy.confirm_again"):
        assert ours["messages"][key] == package["messages"][key], key


def test_blazens_phrases_name_the_wake_word() -> None:
    from llm_gate import i18n

    i18n._CATALOG = None
    try:
        assert i18n.msg("proxy.how_yes_no", "pl") == "Powiedz: Dżesika, tak, albo: Dżesika, nie."
        assert re.search("zasobów paula", i18n.msg("prompts.knowledge_context.header", "pl"))
    finally:
        i18n._CATALOG = None
