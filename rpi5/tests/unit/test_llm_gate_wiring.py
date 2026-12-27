"""blazen's wiring of the llm_gate package (``blazend.llm_gate_host``, 2026-12-23).

In a blazen process llm_gate must see what the embedded copies saw: blazen's
config stack, the state beside ``BLAZEN_DATA_DIR`` (else ``/var/lib/blazen``),
blazen's runtime directory (the orchestrator's announce spool and language
marker), ``<repo>/models`` and the deployed mesh. Owner notices and questions
are spoken through Jessica: the spool is the orchestrator's, the questions
name "Dżesika", a spoken "Dżesika, tak" is an answer, and ``scripts/jessica``
keeps its subcommands. The gateway serves the names Jessica's clients use.
Re-created from the deleted ``test_owner_notify`` / ``test_cloud_chat`` /
``test_knowledge_rag`` where they covered blazen's side.
"""

from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from llm_gate import config as gate_config
from llm_gate import i18n as gate_i18n
from llm_gate import paths as gate_paths
from llm_gate.gateway.server import Gateway, GatewayError, make_handler, models_from_config
from llm_gate.knowledge import system_state
from llm_gate.llm.mesh_openai import MeshOpenAiLlm
from llm_gate.mesh import deployed_path
from llm_gate.owner import notify as n
from llm_gate.routing.model_router import ModelRouter

import blazend.ipc
from blazend import llm_gate_host
from blazend._paths import repo_root

REPO = Path(__file__).resolve().parents[3]
DAY = datetime(2026, 12, 23, 14, 0, 0)


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in [k for k in os.environ if k.startswith("LLM_GATE_")]:
        monkeypatch.delenv(k)
    gate_i18n._CATALOG = None


# -- the wiring ------------------------------------------------------------------------


def test_importing_blazend_installs_the_wiring() -> None:
    assert gate_config._host_loader is llm_gate_host._load
    assert gate_paths._host["state"] is llm_gate_host.state_dir


def test_directories_are_blazens(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("BLAZEN_DATA_DIR", str(tmp_path / "share" / "data"))
    monkeypatch.setenv("BLAZEN_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("BLAZEN_MODELS_DIR", str(tmp_path / "models"))
    monkeypatch.setenv("BLAZEN_MESH", str(tmp_path / "mesh.yaml"))
    assert gate_paths.state_root() == tmp_path / "share"
    assert gate_paths.runtime_dir() == blazend.ipc.runtime_dir() == tmp_path / "run"
    assert gate_paths.models_dir() == tmp_path / "models"
    assert deployed_path() == tmp_path / "mesh.yaml"
    for k in ("BLAZEN_DATA_DIR", "BLAZEN_MODELS_DIR", "BLAZEN_MESH"):
        monkeypatch.delenv(k)
    assert gate_paths.state_root() == Path("/var/lib/blazen")  # the appliance layout
    assert gate_paths.models_dir() == repo_root() / "models"  # the dev fallback
    monkeypatch.setattr(llm_gate_host, "DEFAULT_MESH", tmp_path / "absent.yaml")
    assert llm_gate_host.mesh_file() is None
    monkeypatch.setattr(llm_gate_host, "DEFAULT_MESH", tmp_path / "mesh.yaml")
    (tmp_path / "mesh.yaml").write_text("nodes: {}\n")
    assert llm_gate_host.mesh_file() == tmp_path / "mesh.yaml"


def test_the_knowledge_store_and_ledger_sit_beside_the_data_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from llm_gate.knowledge.knowledge import default_root
    from llm_gate.routing.cloud_budget import default_ledger_path

    monkeypatch.setenv("BLAZEN_DATA_DIR", str(tmp_path / "blazen" / "data"))
    assert default_root() == tmp_path / "blazen" / "rag"
    assert default_ledger_path() == tmp_path / "blazen" / "cloud-spend.jsonl"


def test_blazens_overrides_reach_llm_gate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """blazen's loader (with its overrides/ and BLAZEN_* env map) is the one used."""
    site = tmp_path / "site"
    (site / "overrides").mkdir(parents=True)
    (site / "overrides" / "admin.yaml").write_text("questions:\n  max_options: 3\n")
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", f"{REPO / 'configs'}{os.pathsep}{site}")
    monkeypatch.setenv("BLAZEN_LLM_MODEL", "tinyllama-1.1b-q4_k_m")
    assert n.config()["questions"]["max_options"] == 3
    assert gate_config.load("llm").get("active_model") == "tinyllama-1.1b-q4_k_m"


# -- owner notices and questions spoken through Jessica ---------------------------------


@pytest.fixture
def node(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Notices switched on: runtime, state and site config under tmp."""
    site = tmp_path / "site"
    site.mkdir()
    (site / "notify.yaml").write_text("enabled: true\n", encoding="utf-8")
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", f"{REPO / 'configs'}{os.pathsep}{site}")
    monkeypatch.setenv("BLAZEN_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("BLAZEN_DATA_DIR", str(tmp_path / "state" / "data"))
    (tmp_path / "run").mkdir()
    return tmp_path


def _spooled(node: Path) -> list[dict[str, Any]]:
    return [json.loads(f.read_text(encoding="utf-8"))
            for f in sorted((node / "run" / "announce").glob("*.json"))]


def test_repo_default_is_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", str(REPO / "configs"))
    monkeypatch.setenv("BLAZEN_RUNTIME_DIR", str(tmp_path / "run"))
    monkeypatch.setenv("BLAZEN_DATA_DIR", str(tmp_path / "state" / "data"))
    assert n.notify("Build finished", now=DAY) == {"status": "dropped", "reason": "disabled"}
    assert not (tmp_path / "run" / "announce").exists()


def test_a_notice_lands_on_the_orchestrators_spool_in_jessicas_language(node: Path) -> None:
    (node / "run" / "language").write_text("en", encoding="utf-8")  # the orchestrator's marker
    assert n.notify(key="proxy.node_down", params={"node": "rachel"}, kind="node",
                    now=DAY)["status"] == "queued"
    (node / "run" / "language").write_text("pl", encoding="utf-8")
    n.notify(key="proxy.node_up", params={"node": "rachel"}, kind="node", now=DAY)
    en, pl = _spooled(node)
    assert en["lang"] == "en" and "rachel stopped responding" in en["text"]
    assert pl["lang"] == "pl" and "rachel znowu odpowiada" in pl["text"]
    assert (node / "state" / "proxy").is_dir()  # history beside the data dir


def test_a_question_tells_how_to_answer_jessica(node: Path) -> None:
    q = n.ask("Deploy the gateway now?", now=DAY)
    assert "Powiedz: Dżesika, tak, albo: Dżesika, nie." in _spooled(node)[0]["text"]
    assert n.pending_question(now=DAY.timestamp())["id"] == q["id"]
    n.ask("The tests fail. What now?", ["retry", "rollback"], now=DAY)
    assert "Powiedz: Dżesika, opcja i numer." in _spooled(node)[-1]["text"]


@pytest.mark.parametrize(("said", "expected"), [
    ("Tak.", "yes"), ("Dżesika, tak", "yes"), ("Dzesika tak", "yes"), ("Yes", "yes"),
    ("Jessica, yes.", "yes"), ("Dziesika, nie", "no"), ("Nie", "no"),
    ("no", None),  # alone it is "well" in Polish, the language of this test
    ("Później", n.LATER), ("not now", n.LATER),
    ("włącz radio", None), ("what time is it", None), ("", None),
])
def test_spoken_yes_no_pl_and_en(said: str, expected: str | None) -> None:
    assert n.classify_answer(said, {"options": []}) == expected


def test_a_bare_no_is_an_answer_in_english(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(n, "current_language", lambda: "en")
    assert n.classify_answer("no", {"options": []}) == "no"
    assert n.classify_answer("No.", {"options": []}) == "no"


@pytest.mark.parametrize(("said", "expected"), [
    ("opcja druga", "2"), ("Dżesika, opcja 1", "1"), ("option two", "2"),
    ("Jessica, number three", "3"), ("wybieram opcję trzecią", "3"), ("rollback", "2"),
    ("opcja czwarta", None), ("tak", None), ("później", n.LATER),
])
def test_spoken_options_pl_and_en(said: str, expected: str | None) -> None:
    assert n.classify_answer(said, {"options": ["retry", "rollback", "wait"]}) == expected


def test_jessica_cli_keeps_its_subcommands(node: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """``scripts/jessica`` = ``python -m blazend.llm_gate_host owner``."""
    run = llm_gate_host.main
    assert run(["owner", "say", "Obiad", "gotowy"]) == 0
    said = _spooled(node)[0]
    assert said["text"] == "Obiad gotowy" and said["priority"] == "normal"
    assert run(["owner", "lang"]) == 0 and capsys.readouterr().out.split()[-1] == "pl"
    assert run(["owner", "lang", "en"]) == 0
    assert _spooled(node)[-1] == {"set_language": "en"}
    q = n.ask("Push the branch?")
    assert run(["owner", "questions"]) == 0
    assert q["id"] in capsys.readouterr().out
    assert run(["owner", "answer", q["id"], "maybe"]) == 1
    assert run(["owner", "answer", q["id"], "yes"]) == 0
    assert n.get_question(q["id"])["answer"] == "yes"
    assert run(["owner", "notices", "-n", "5"]) == 0
    assert run(["owner", "quiet", "on"]) == 0
    assert n.notify("Held by the switch", now=DAY) == {"status": "held"}
    assert run(["owner", "quiet", "off"]) == 0
    assert run(["nonsense"]) == 2


def test_the_jessica_script_runs_the_owner_cli() -> None:
    text = (REPO / "scripts" / "jessica").read_text(encoding="utf-8")
    # Imported and called (not `-m`): runpy warns when the package already imported it.
    assert "from blazend.llm_gate_host import main" in text
    assert ' owner "$@"' in text


# -- the system snapshot: Jessica's learning reports stay out ---------------------------


def _old_rule(d: Path) -> bool:
    """The embedded system_state.py rule until 2026-12-23."""
    parts = d.expanduser().resolve().parts
    return "blazen" in parts and "learning" in parts


@pytest.mark.parametrize("rel", [
    ".local/share/blazen/learning/reports", ".local/share/blazen/blazend/learning",
    "var/lib/blazen/data/learning/reports", "blazen/learning", "x/learning/y/blazen/z",
    ".local/share/blazen/rag/system", "var/log/sys-sentinel", "learning/reports",
    "blazen-backups/learning", "data/blazen", "srv/learning-notes/blazen2",
])
def test_private_report_folders_match_the_old_rule(rel: str, tmp_path: Path) -> None:
    private = [str(p) for p in gate_config.load("rag").get("sources.system.private_dirs")]
    d = tmp_path / rel
    assert system_state._private_dir(d, private) is _old_rule(d)


def test_the_sys_sentinel_report_spans_both_folders() -> None:
    spec = system_state.report_specs(gate_config.load("rag").get("sources.system.report_dirs"))
    assert [(s.dirs, s.pattern, s.heading) for s in spec] == [
        ((Path("/var/log/sys-sentinel"), Path("/var/lib/sys-sentinel")), "*report*",
         "Ostatni raport sys-sentinel")]


# -- the gateway serves the names Jessica's clients use ---------------------------------


class _Fake:
    def __init__(self, answer: str) -> None:
        self.answer, self.available = answer, True
        self.calls: list[str] = []

    def chat(self, user: str, **_kw: Any) -> str:
        self.calls.append(user)
        return self.answer

    def chat_stream(self, user: str, **kw: Any):  # noqa: ANN201
        yield self.chat(user, **kw)


def _gateway() -> tuple[Gateway, _Fake, _Fake]:
    bocian, claude = _Fake("lokalnie"), _Fake("z chmury")
    router = ModelRouter({"routing": {"tasks": {
        "command": ["bocian-s"], "open_qa": ["claude", "bocian-s"], "code": ["bocian-s"]}}},
        backends={"bocian-s": bocian, "claude": claude})
    served = models_from_config(gate_config.load("llm").get("gateway.models"))
    return Gateway(router, None, models=served), bocian, claude


def test_gateway_maps_jessicas_models_to_task_chains() -> None:
    gw, _bocian, claude = _gateway()
    engine, _resp = gw.complete({"model": "jessica-command",
                                 "messages": [{"role": "user", "content": "hej"}]})
    assert engine == "bocian-s" and claude.calls == []
    engine, resp = gw.complete({"model": "jessica-chat",
                                "messages": [{"role": "user", "content": "hej"}]})
    assert engine == "claude" and resp["choices"][0]["message"]["content"] == "z chmury"
    assert [m["id"] for m in gw.models()["data"]][:3] == [
        "jessica-command", "jessica-chat", "paul-rag"]
    with pytest.raises(GatewayError) as e:
        gw.complete({"model": "gate-chat", "messages": [{"role": "user", "content": "x"}]})
    assert e.value.status == 404


def test_a_pi_client_reaches_jessica_chat_over_http() -> None:
    gw, _b, _c = _gateway()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(gw, "s3cret"))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(f"{url}/v1/models", timeout=5)
        assert e.value.code == 401
        assert not MeshOpenAiLlm(url, model="jessica-chat").available  # no token
        client = MeshOpenAiLlm(url, model="jessica-chat", token="s3cret")
        assert client.available
        assert client.chat("hej", system="S", history=[("a", "b")]) == "z chmury"
    finally:
        srv.shutdown()


# -- unit files start modules that exist ------------------------------------------------


def test_every_unit_starts_a_module_that_exists() -> None:
    """The gateway and the knowledge-base timers moved to the llm_gate package;
    no unit may still start a deleted module."""
    import importlib.util
    import re

    found: set[str] = set()
    for root in (REPO / "installer" / "templates", REPO / "rpi5" / "stage-blazen"):
        for f in root.rglob("*.service*"):
            found |= set(re.findall(r"python3? -m ([A-Za-z0-9_.]+)",
                                    f.read_text(encoding="utf-8")))
    assert {"llm_gate.gateway", "llm_gate.knowledge"} <= found
    missing = sorted(m for m in found if importlib.util.find_spec(m) is None)
    assert missing == []
