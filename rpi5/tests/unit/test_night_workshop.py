"""Tier 0 — the night workshop (2026-12-24, docs/26-NIGHT-WORKSHOP.md): what may
become a task, the ladder's contract, the verdict, and every rule about touching
the live install. Real git and rsync on temporary directories; the ladder, make,
the replay and systemctl are fakes. Synthetic data only."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from blazend.domains.ai_orchestrator.adapters.rpi5.learning import __main__ as entry
from blazend.domains.ai_orchestrator.adapters.rpi5.learning import reports, workshop
from blazend.domains.ai_orchestrator.adapters.rpi5.learning.workshop import (
    HOUSE_RULES,
    Done,
    Result,
    Workshop,
    WorkshopCfg,
    cannot_apply,
    check_units,
    deeper,
    gate_tail,
    is_code_change,
    pick_tasks,
    run_process,
    shareable,
)

REPO = Path(__file__).resolve().parents[3]
DAY = "2026-12-23"
NIGHT = datetime(2026, 12, 24, 3, 0)
PROPOSAL = {
    "obszar": "triggery radia",
    "zmiana": "Dodaj trigger dla „puść stację” w configs/radio.yaml",
    "powod": "Dwa razy nie zadziałało.",
}


def _report(*proposals: dict, **digest) -> dict:  # noqa: ANN003
    return {"day": DAY, "claude": {"proposals": list(proposals)}, "digest": digest}


def _card(ok: bool = True, **replay) -> dict:  # noqa: ANN003
    acc = {"accuracy": 1.0 if ok else 0.5, "held_out": 1.0}
    items = {"seed:radio#aaaaaaaa": [True, ""], "seed:lamp#bbbbbbbb": [ok, ""]}
    return {"replay": {"n": 2, "before": acc, "after": acc, "items": items, **replay}}


# -- picking tasks -------------------------------------------------------------------


def test_only_claudes_proposals_and_the_scorecard_become_tasks():
    report = _report(PROPOSAL, local_proposals=["funkcja kalendarza rodzinnego"], unmet=["x y"])
    report["reviews"] = [{"text": "Dodaj trigger z rozmowy"}]
    tasks = pick_tasks(report, _card(), 3)
    assert [t["id"] for t in tasks] == ["p1"]
    assert "kalendarza" not in json.dumps(tasks, ensure_ascii=False)
    assert tasks[0]["files"] == ["configs/radio.yaml"]
    assert "puść" not in tasks[0]["title"]  # it becomes a commit subject


@pytest.mark.parametrize(
    "change",
    [
        "Napraw kod przy przykładzie learned:radio_play#1f2e3d4c",
        "Dodaj funkcję: przypominanie o lekach babci wieczorem po kolacji",  # five words
        "Dodaj polecenie: plan zajęć",  # a whole short entry
    ],
)
def test_nothing_from_heard_speech_reaches_a_task(change: str):
    report = _report(
        {**PROPOSAL, "zmiana": change},
        local_proposals=["Przypominanie o lekach babci wieczorem"],
        unmet=["Plan zajęć"],
    )
    assert is_code_change({**PROPOSAL, "zmiana": change})
    assert pick_tasks(report, None, 3) == []
    assert not shareable({"instruction": change}, report)


def test_the_scorecard_gives_names_and_counts_of_curated_examples_only():
    card = _card(
        regressed=["seed:radio_play#1f2e3d4c", "learned:lamp_on#aaaabbbb"],
        regressed_tonight=["seed:radio_play#99999999"],
    )
    (task,) = pick_tasks(_report(), card, 3)
    assert "radio_play (2)" in task["instruction"]
    assert "learned" not in json.dumps(task) and "lamp_on" not in json.dumps(task)
    only_learned = _card(regressed=["learned:lamp_on#aaaabbbb"])
    assert pick_tasks(_report(), only_learned, 3) == []


@pytest.mark.parametrize(
    ("change", "ok"),
    [
        ("Dodaj trigger „ciszej proszę”", True),
        ("Popraw próg pytania o potwierdzenie", True),
        ("Add an alias for the station name in the config", True),
        ("Gdy ktoś zapyta o pogodę, dodaj frazę z miastem", True),
        ("Zapytaj właściciela, czy chce polecenie do rolet", False),
        ("Ask the owner whether the command should exist", False),
        ("Właściciel powinien nagrać polecenia jeszcze raz", False),
        ("Kup lepszy mikrofon do poleceń", False),
        ("Przetrenuj model wake na nowych poleceniach (retrening)", False),
        ("Popraw bufor w kodzie Rust", False),
        # the shapes of the first real night (2026-12-22): the job's own data flow
        ("Logować każde wykrycie i odrzucenie wraz z wynikiem", True),
        ("Transkrybować najpierw segmenty z mową właściciela", True),
        ("Przekazywać wygenerowany digest do raportu", True),
        ("Do listy wpisywać tylko pytania skierowane do asystentki", True),
        ("Sprawdzić klasyfikację: jeden licznik pokazuje 10, drugi 200", True),
        ("Mówić milej", False),
        ("", False),
    ],
)
def test_a_proposal_must_be_a_code_change(change: str, ok: bool):
    assert is_code_change({"obszar": "", "zmiana": change, "powod": ""}) is ok


def test_small_tasks_first_limited_and_with_the_house_rules():
    big = {**PROPOSAL, "zmiana": "Popraw kod. " * 40}
    risky = {**PROPOSAL, "zmiana": "Usuń stary trigger"}
    tasks = pick_tasks(_report(big, PROPOSAL, risky), None, 2)
    assert [(t["id"], t["size"], t["risk"]) for t in tasks] == [
        ("p2", "small", "low"),
        ("p3", "small", "high"),
    ]
    known = {"id", "title", "instruction", "files", "depends_on", "size", "risk"}
    assert all(set(t) == known and t["instruction"].endswith(HOUSE_RULES) for t in tasks)
    for rule in ("test that fails", "`pl` and `en`", "protected.yaml"):
        assert rule in HOUSE_RULES


# -- a night against fakes -----------------------------------------------------------


def _git(where: Path, *args: str) -> str:
    who = {f"GIT_{r}_{k}": "t@t" for r in ("AUTHOR", "COMMITTER") for k in ("NAME", "EMAIL")}
    return subprocess.run(
        ["git", "-C", str(where), *args],
        check=True, capture_output=True, text=True, env={**os.environ, **who},
    ).stdout.strip()  # fmt: skip


SRC = "rpi5/src/blazend"


class Rig:
    """A checkout, a live install made from it, and a runner that fakes all but
    git and rsync."""

    def __init__(self, tmp: Path, **cfg) -> None:  # noqa: ANN003
        self.repo, self.state = tmp / "checkout", tmp / "state"
        self.lib, self.defaults = tmp / "lib", tmp / "lib" / "defaults"
        self.live = self.lib / "blazend"
        files = {
            f"{SRC}/__init__.py": "", f"{SRC}/brain.py": "OLD = 1\n",
            "configs/radio.yaml": "stations: []\n", "configs/learning.yaml": "version: 1\n",
            ".llm-gate/checks.yaml": yaml.safe_dump(
                {"checks": [{"name": "g", "command": "make --no-print-directory check-night"}]}),
        }  # fmt: skip
        for name, text in files.items():
            self._write(self.repo / name, text)
        _git(tmp, "init", "-q", "-b", "main", str(self.repo))
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-qm", "base")
        for name in ("__init__.py", "brain.py"):
            self._write(self.live / name, files[f"{SRC}/{name}"])
        for name in ("radio.yaml", "learning.yaml"):
            self._write(self.defaults / name, files[f"configs/{name}"])
        self._write(self.defaults / "own.yaml", "kept: true\n")
        (self.state / "learning").mkdir(parents=True)

        self.calls: list[list[str]] = []
        self.envs: dict[str, dict[str, str]] = {}
        self.commit: dict[str, str] = {
            f"{SRC}/brain.py": "NEW = 2\n",
            "configs/radio.yaml": "stations: [x]\n",
            "rpi5/tests/unit/test_new.py": "def test_x(): pass\n",
        }
        self.result: dict = {}
        self.ladder: Done | None = None
        self.gate = Done(0)
        self.baseline = Done(0)
        self.pins = Done(0, "ruff==0.15.19\n")
        self.card: dict | None = _card()
        self.imports = Done(0)
        self.start_fails: set[str] = set()
        self.health = [0]  # exit codes in turn; the last one stays
        self.running = {"blazend-brain", "blazend-asr", "blazend-nlu"}
        self.slept: list[float] = []
        self.shop = Workshop(
            self.state,
            WorkshopCfg(**{
                "enabled": True, "repo": str(self.repo), "health_cmd": ("check-health",),
                "restart_units": ("blazend-brain",), **cfg}),  # fmt: skip
            run=self.runner, sleep=self.slept.append, now=lambda: NIGHT, live=self.live,
            links=lambda: [".venv"],
            environ={
                "PATH": os.environ["PATH"], "HOME": str(tmp), "PYTHONPATH": str(self.lib),
                "ANTHROPIC_API_KEY": "k", "BLAZEN_GATEWAY_TOKEN": "t",
                "BLAZEN_DATA_DIR": str(self.state / "data"),
                "BLAZEN_CONFIG_ROOT": f"{self.defaults}:{tmp / 'site'}",
            },
        )  # fmt: skip

    @staticmethod
    def _write(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def runner(self, argv, *, cwd=None, env=None, timeout=120.0) -> Done:  # noqa: ANN001
        argv = list(argv)
        self.calls.append(argv)
        what = argv[0]
        if what in ("git", "rsync"):
            return run_process(argv, cwd=cwd, env=env, timeout=timeout)
        self.envs[f"{what} {argv[1]}" if what == "make" else what] = dict(env or {})
        if what == "llm-gate":
            return self.ladder or self._ladder(argv, cwd)
        if what == "make" and argv[-1] == "check-night":
            self.envs["make check-night"] = dict(env or {})
            return self.baseline
        if what == "make":
            return Done(0) if argv[1:] == ["venv"] else self.gate
        if what == "systemctl":
            return self._systemctl(argv[2], argv[3])
        if argv[1:3] == ["-m", "pip"]:
            return self.pins
        if what == "check-health":
            return Done(self.health.pop(0) if len(self.health) > 1 else self.health[0])
        if "_measure_now" in argv[2]:
            return Done(0, "noise\n" + json.dumps(self.card))
        return self.imports

    def _ladder(self, argv: list[str], tree: Path) -> Done:
        branch = argv[argv.index("--branch") + 1]
        if self.commit:
            for name, text in self.commit.items():
                self._write(tree / name, text)
            _git(tree, "add", "-A")
            _git(tree, "commit", "-qm", "night")
            _git(tree, "branch", branch)
            _git(tree, "checkout", "-q", "--detach", "HEAD~1")
        data = {
            "schema": 1, "status": "ok", "exit_code": 0, "error": "",
            "tasks": [{"id": "p1", "title": "t", "status": "ok", "error": ""}],
            "checks": [{"name": "g", "status": "pass"}],
            "chain_end": {"cut": None},
            "cost_by_route": {"subscription": {"calls": 2}},
            "branch": {"name": branch, "written": bool(self.commit), "error": ""},
            **self.result,
        }  # fmt: skip
        return Done(data["exit_code"], json.dumps(data))

    def _systemctl(self, verb: str, unit: str) -> Done:
        if verb == "stop":
            self.running -= {unit, *(["blazend-nlu"] if unit == "blazend-asr" else [])}
        if verb == "start":
            if unit in self.start_fails:
                return Done(1)
            self.running.add(unit)
        return Done(0 if verb != "is-active" or unit in self.running else 3)

    def night(self, report: dict | None = None, card: dict | None = None, **kw) -> Result:  # noqa: ANN003
        return self.shop.night(DAY, report or _report(PROPOSAL), card or _card(), **kw)

    def ran(self, what: str) -> list[list[str]]:
        return [c for c in self.calls if c[0] == what]

    def units(self) -> list[str]:
        return [" ".join(c[2:]) for c in self.ran("systemctl") if c[2] != "is-active"]

    def untouched(self) -> bool:
        return (
            (self.live / "brain.py").read_text() == "OLD = 1\n"
            and (self.defaults / "radio.yaml").read_text() == "stations: []\n"
            and (self.defaults / "own.yaml").exists()
        )


def test_propose_only_leaves_a_judged_branch_and_touches_nothing_live(tmp_path):
    rig = Rig(tmp_path)
    head = _git(rig.repo, "rev-parse", "main")
    res = rig.night()
    assert (res.outcome, res.branch, res.gate) == ("kept", f"night/{DAY}", "pass")
    assert res.card == {"verdict": "same", "reasons": []}
    assert rig.untouched() and rig.units() == []
    assert _git(rig.repo, "rev-parse", "main") == head
    assert _git(rig.repo, "status", "--porcelain") == ""
    assert (rig.state / "learning" / "workshop" / DAY / "tree" / SRC).is_dir()
    assert not any("push" in c for c in rig.calls)


def test_the_ladders_command_line_and_environment(tmp_path):
    rig = Rig(tmp_path, slot="gpu-3090", max_usd=0.0)
    rig.night()
    (cmd,) = rig.ran("llm-gate")
    assert cmd[:3] == ["llm-gate", "code", "--ladder"]
    for flag, value in {
        "--branch": f"night/{DAY}", "--deadline": "05:30", "--purpose": "selfimprove",
        "--max-usd": "0", "--output": "json", "--slot": "gpu-3090",
    }.items():  # fmt: skip
        assert cmd[cmd.index(flag) + 1] == value
    # Word by word, as the project's checks.yaml has it.
    assert "bash:make --no-print-directory check-night" in cmd
    # Single test files may be run too.
    assert "bash:cd" in cmd and "bash:../.venv/bin/python -m pytest" in cmd
    env = rig.envs["llm-gate"]
    assert env["BLAZEN_GATEWAY_TOKEN"] == "t"
    assert "PYTHONPATH" not in env and "ANTHROPIC_API_KEY" not in env
    gate = rig.envs["make -o"]
    assert not any("TOKEN" in k or "KEY" in k or k.startswith("BLAZEN") for k in gate)
    assert "PYTHONPATH" not in gate


def test_without_a_slot_the_sites_own_applies_and_dollars_need_the_key(tmp_path):
    rig = Rig(tmp_path, max_usd=0.5)
    rig.night()
    assert "--slot" not in rig.ran("llm-gate")[0]
    assert rig.envs["llm-gate"]["ANTHROPIC_API_KEY"] == "k"


@pytest.mark.parametrize(
    ("ladder", "outcome", "note"),
    [
        (Done(127, err="no such file"), "failed", "llm-gate"),
        (Done(1, "not json"), "failed", "kod 1"),
        (Done(0, "[]"), "failed", "niezrozumiały"),
        (Done(0, '{"schema": 2, "status": "ok"}'), "failed", "niezrozumiały"),
        (Done(124), "failed", "kod 124"),
        (Done(2, '{"schema": 1, "status": "error", "error": "no cap"}'), "failed", "no cap"),
        (Done(5, '{"schema": 1, "status": "busy", "error": "busy"}'), "busy", ""),
    ],
)
def test_every_ending_of_the_ladder_is_an_outcome(tmp_path, ladder, outcome, note):
    rig = Rig(tmp_path, apply=True)
    rig.ladder = ladder
    res = rig.night()
    assert res.outcome == outcome and note in res.note
    assert rig.untouched() and not rig.units()
    assert (workshop.spoken(res), len(rig.ran("make"))) == ({}, 2)  # the venv and the check before the ladder


@pytest.mark.parametrize(
    ("cut", "words"),
    [
        ({"kind": "time", "why": "", "not_started": ["p2"], "dropped": ["p1"]}, "nie zaczęte: p2"),
        ({"kind": "slot", "why": ""}, "GPU oddane"),
        ({"kind": "new-kind", "not_started": None}, "new-kind"),
    ],
)
def test_a_cut_night_is_still_judged_but_never_applied(tmp_path, cut, words):
    rig = Rig(tmp_path, apply=True)
    rig.result = {"status": "failed", "exit_code": 1, "chain_end": {"cut": cut}}
    res = rig.night()
    assert (res.outcome, res.gate, res.cut) == ("kept", "pass", cut)
    assert words in "\n".join(workshop.section(res))
    assert rig.untouched()


def test_an_unreviewed_risky_change_is_not_applied(tmp_path):
    rig = Rig(tmp_path, apply=True)
    rig.result = {"status": "unreviewed", "exit_code": 3}
    assert rig.night().outcome == "kept" and rig.untouched()


def test_no_commits_end_the_night(tmp_path):
    rig = Rig(tmp_path, apply=True)
    rig.commit = {}
    assert rig.night().outcome == "no_change"
    assert not [c for c in rig.ran("make") if "test-fast" in c]


@pytest.mark.parametrize(("code", "gate"), [(2, "fail"), (124, "timeout")])
def test_a_red_gate_keeps_the_branch(tmp_path, code, gate):
    rig = Rig(tmp_path, apply=True)
    rig.gate = Done(code)
    res = rig.night()
    assert (res.outcome, res.gate, res.card) == ("kept", gate, None)
    assert rig.untouched() and _git(rig.repo, "rev-parse", f"night/{DAY}")


LONG = "FAILED tests/test_a.py::test_x - " + "x" * 300


@pytest.mark.parametrize(
    ("out", "err", "tail"),
    [
        (
            "collected 3\nFAILED tests/a.py::test_one - boom\n\nFAILED tests/b.py::test_two\n1 passed",
            "",
            ["FAILED tests/a.py::test_one - boom", "FAILED tests/b.py::test_two"],
        ),
        (
            "one\n\ntwo\nthree\n",
            "make: *** [test-fast] Error 2\n",
            ["two", "three", "make: *** [test-fast] Error 2"],
        ),
        ("", "ERROR tests/c.py - ImportError\n", ["ERROR tests/c.py - ImportError"]),
        (LONG, "", [LONG[:200]]),
        (
            "\n".join(f"FAILED t::test_{i}" for i in range(7)),
            "",
            [f"FAILED t::test_{i}" for i in range(5)],
        ),
        ("", "", []),
    ],
)
def test_the_tail_of_a_red_gate(out, err, tail):
    assert gate_tail(out, err) == tail


def test_a_red_gate_says_which_check_failed(tmp_path):
    rig = Rig(tmp_path, apply=True)
    rig.gate = Done(2, out="FAILED tests/a.py::test_one - boom\n", err="make: *** Error 2\n")
    res = rig.night()
    assert (res.gate, res.gate_tail) == ("fail", ["FAILED tests/a.py::test_one - boom"])
    said = workshop.section(res)  # a list of lines
    at = said.index("- make test-fast: fail")
    assert said[at + 1] == "  FAILED tests/a.py::test_one - boom"


def test_a_green_gate_has_no_tail(tmp_path):
    res = Rig(tmp_path).night()
    assert (res.gate, res.gate_tail) == ("pass", [])


@pytest.mark.parametrize("card", [_card(ok=False), None, {"replay": None}])
def test_a_worse_or_missing_card_keeps_the_branch(tmp_path, card):
    rig = Rig(tmp_path, apply=True)
    rig.card = card
    assert rig.night().outcome == "kept"
    assert rig.untouched()


def test_the_replay_runs_the_branchs_code_on_a_copy_of_the_examples(tmp_path):
    rig = Rig(tmp_path)
    rig.night()
    env = rig.envs[sys.executable]
    tree = rig.state / "learning" / "workshop" / DAY / "tree"
    assert env["PYTHONPATH"] == str(tree / "rpi5" / "src")
    assert env["BLAZEN_CONFIG_ROOT"].split(":") == [str(tree / "configs"), str(tmp_path / "site")]
    assert not env["BLAZEN_DATA_DIR"].startswith(str(rig.state / "data"))


# -- skipping ------------------------------------------------------------------------


def test_skipped_without_a_repository_tools_or_time(tmp_path):
    assert Rig(tmp_path / "a", repo="").night().outcome == "skipped"
    assert Rig(tmp_path / "b", repo=str(tmp_path / "nowhere")).night().outcome == "skipped"
    rig = Rig(tmp_path / "c")
    rig.shop.links = lambda: []
    assert "worktree.link" in rig.night().note
    late = Rig(tmp_path / "d", deadline="02:30")  # the ladder would take tomorrow's
    assert late.night().outcome == "skipped" and not late.ran("llm-gate")
    assert late.night(nightly=False).outcome == "kept"  # by hand


def test_no_tasks_is_a_quiet_night(tmp_path):
    rig = Rig(tmp_path)
    res = rig.night(_report())
    assert res.outcome == "nothing" and workshop.spoken(res) == {}
    assert not rig.ran("llm-gate") and not rig.ran("make")


def test_an_exception_is_an_outcome(tmp_path):
    rig = Rig(tmp_path)

    def boom(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        raise OSError("disk full")

    rig.shop.run = boom
    assert rig.night().outcome == "failed"


def test_old_workspaces_go_and_branches_stay(tmp_path):
    rig = Rig(tmp_path)
    root = rig.state / "learning" / "workshop"
    old = root / "2026-12-10"
    old.mkdir(parents=True)
    _git(rig.repo, "worktree", "add", "-q", "-b", "night/2026-12-10", str(old / "tree"))
    for name in ("2026-12-20", "cargo-target"):
        (root / name).mkdir()
    rig.shop.prune()
    assert sorted(p.name for p in root.iterdir()) == ["2026-12-20", "cargo-target"]
    assert "2026-12-10" not in _git(rig.repo, "worktree", "list")
    assert _git(rig.repo, "rev-parse", "night/2026-12-10")


def test_the_workspace_gets_the_checkouts_package_versions(tmp_path):
    rig = Rig(tmp_path / "a")
    rig.night()
    pins = Path(rig.envs["make venv"]["PIP_CONSTRAINT"])
    assert pins.read_text() == "ruff==0.15.19\n"
    rig = Rig(tmp_path / "b")
    rig.pins = Done(127)
    assert rig.night().outcome == "failed" and not rig.ran("llm-gate")


def test_the_submodule_comes_from_the_checkout_not_the_network(tmp_path):
    rig = Rig(tmp_path)
    sub = tmp_path / "public"
    _git(tmp_path, "init", "-q", str(sub))
    rig._write(sub / "gate.py", "")
    _git(sub, "add", ".")
    _git(sub, "commit", "-qm", "gate")
    _git(rig.repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub),
         "domains/llm-gate")  # fmt: skip
    _git(rig.repo, "commit", "-qm", "pin")
    _git(rig.repo, "config", "submodule.domains/llm-gate.url", "https://invalid.example/x.git")
    assert rig.night().outcome == "kept"
    tree = rig.state / "learning" / "workshop" / DAY / "tree"
    assert (tree / "domains" / "llm-gate" / "gate.py").exists()


# -- applying ------------------------------------------------------------------------


def test_a_good_branch_goes_live_and_the_checkout_follows(tmp_path):
    rig = Rig(tmp_path, apply=True)
    res = rig.night()
    assert (res.outcome, res.note) == ("applied", "")
    assert (rig.live / "brain.py").read_text() == "NEW = 2\n"
    assert (rig.defaults / "radio.yaml").read_text() == "stations: [x]\n"
    assert (rig.defaults / "own.yaml").exists()  # copied over, like the installer
    assert rig.units() == ["stop blazend-brain", "start blazend-brain"]
    assert rig.slept == [3.0, 20.0]
    assert _git(rig.repo, "rev-parse", "main") == _git(rig.repo, "rev-parse", f"night/{DAY}")
    assert workshop.spoken(res)["en"] == "I also made one change to my own code."


@pytest.mark.parametrize("obstacle", ["dirty", "other branch"])
def test_a_busy_checkout_is_left_alone(tmp_path, obstacle):
    rig = Rig(tmp_path, apply=True)
    head = _git(rig.repo, "rev-parse", "main")
    if obstacle == "dirty":
        (rig.repo / "configs" / "radio.yaml").write_text("mine: 1\n")
    else:
        _git(rig.repo, "checkout", "-qb", "feature")
    res = rig.night()
    assert res.outcome == "applied" and "wyprzedza" in res.notes[-1]
    assert _git(rig.repo, "rev-parse", "main") == head


@pytest.mark.parametrize(
    "broken", ["imports", "start", "health", "inactive"]
)
def test_any_failure_puts_the_backup_back(tmp_path, broken):
    rig = Rig(tmp_path, apply=True)
    head = _git(rig.repo, "rev-parse", "main")
    if broken == "imports":
        rig.imports = Done(1, err="ImportError: x")
    elif broken == "start":
        rig.start_fails = {"blazend-brain"}
    elif broken == "health":
        rig.health = [0, 1, 0]
    else:
        start = rig._systemctl
        rig._systemctl = lambda v, u: Done(0) if v == "start" else start(v, u)
    res = rig.night()
    assert res.outcome == "rolled_back" and res.note
    assert rig.untouched()
    restart = ["stop blazend-brain", "start blazend-brain"]
    assert rig.units() == (restart if broken == "imports" else restart * 2)
    assert _git(rig.repo, "rev-parse", "main") == head
    assert "rolled it back" in workshop.spoken(res)["en"]


def test_nothing_is_applied_to_a_system_that_was_already_unwell(tmp_path):
    rig = Rig(tmp_path, apply=True)
    rig.health = [1]
    res = rig.night()
    assert res.outcome == "kept" and "przed zmianą" in res.note
    assert rig.untouched() and rig.units() == []


def test_live_code_that_is_not_the_deployed_commit_is_never_overwritten(tmp_path):
    rig = Rig(tmp_path, apply=True)
    (rig.live / "hotfix.py").write_text("x = 1\n")
    assert rig.night().outcome == "kept"
    assert (rig.live / "hotfix.py").exists() and rig.units() == []


def test_a_checkout_is_never_taken_for_the_install(tmp_path):
    rig = Rig(tmp_path, apply=True)
    rig.shop.live = rig.repo / SRC
    res = rig.night()
    assert res.outcome == "kept" and "repozytorium git" in res.note


@pytest.mark.parametrize(
    ("path", "applies"),
    [
        (f"{SRC}/domains/x.py", True),
        ("configs/radio.yaml", True),
        ("rpi5/voice-output/tts/src/main.rs", False),
        ("configs/_schema/events/x.json", False),
        ("configs/intents/system.yaml", False),
        ("scripts/x.py", False),
        ("Makefile", False),
        ("rpi5/pyproject.toml", False),
        ("configs/learning.yaml", False),
        ("configs/system.yaml", False),
        (f"{SRC}/domains/ai_orchestrator/adapters/rpi5/learning/workshop.py", False),
    ],
)
def test_what_can_be_installed(path: str, applies: bool):
    # Tests and docs may come along: every task has to bring a test.
    assert (cannot_apply([path, "rpi5/tests/unit/test_x.py", "docs/07.md"]) == "") is applies


def test_tests_alone_are_nothing_to_install(tmp_path):
    rig = Rig(tmp_path, apply=True)
    rig.commit = {"rpi5/tests/unit/test_new.py": "def test_x(): pass\n"}
    assert rig.night().outcome == "kept" and rig.units() == []


@pytest.mark.parametrize(
    "units",
    [
        (),
        *(("blazend-brain", bad) for bad in (
            "blazend.target", "blazend-audio-in", "blazend-audio-in.service", " blazend-audio-in ",
            "blazend-env", "blazend-self-improve", "blazend-self-improve.timer", "blazend-*",
            "sshd", "--all")),
    ],
)  # fmt: skip
def test_no_or_forbidden_units_mean_no_apply(tmp_path, units):
    assert check_units(units)[0] == []
    rig = Rig(tmp_path, apply=True, restart_units=units)
    assert rig.night().outcome == "kept"
    assert rig.untouched() and rig.units() == []


@pytest.mark.parametrize("units", [["blazend-asr"], ["blazend-nlu", "blazend-asr"]])
def test_nlu_is_started_after_asr(tmp_path, units):
    rig = Rig(tmp_path, apply=True, restart_units=tuple(units))
    assert rig.night().outcome == "applied"
    assert rig.units()[-3:] == ["stop blazend-asr", "start blazend-asr", "start blazend-nlu"]
    assert "blazend-nlu" in rig.running
    assert ["systemctl", "--user", "is-active", "blazend-nlu"] in rig.calls


def test_the_import_check_covers_modules_that_exist():
    code = ";".join(f"import {m}" for m in workshop.IMPORTS)
    env = {**os.environ, "PYTHONPATH": str(REPO / "rpi5" / "src")}
    r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


# -- rollback by hand ----------------------------------------------------------------


def test_rollback_restores_that_nights_backup(tmp_path):
    rig = Rig(tmp_path, apply=True)
    assert rig.shop.rollback(DAY) == (False, f"no workshop backup for {DAY}")
    rig.night()
    ok, note = rig.shop.rollback(DAY)
    assert ok, note
    assert rig.untouched()
    assert rig.units() == ["stop blazend-brain", "start blazend-brain"] * 2


def test_rollback_does_not_undo_a_later_deploy_unless_forced(tmp_path):
    rig = Rig(tmp_path, apply=True)
    rig.night()
    (rig.live / "later.py").write_text("x = 1\n")
    assert rig.shop.rollback(DAY)[0] is False and (rig.live / "later.py").exists()
    assert rig.shop.rollback(DAY, force=True)[0] is True and rig.untouched()


def test_a_second_run_keeps_the_first_backup(tmp_path):
    rig = Rig(tmp_path, apply=True)
    rig.night()
    rig.commit = {f"{SRC}/brain.py": "NEWER = 3\n"}
    assert rig.night().branch == f"night/{DAY}-2"
    assert rig.shop.rollback(DAY, force=True)[0] and rig.untouched()


# -- processes, report, command line -------------------------------------------------


def test_run_process_never_raises():
    assert run_process(["/no/such/binary"]).code == 127
    assert run_process(["sh", "-c", "sleep 30 & wait"], timeout=0.2).code == 124
    assert run_process(["sh", "-c", "echo hi; exit 3"]) == Done(3, "hi\n")


def _stored(state: Path, *proposals: dict) -> Path:
    d = reports.reports_dir(state)
    d.mkdir(parents=True, exist_ok=True)
    rep = {**_report(*proposals), "summary": "Zdanie.", "summary_en": "Sentence."}
    (d / f"{DAY}.json").write_text(json.dumps(rep), encoding="utf-8")
    (d / f"{DAY}.md").write_text("# Raport\n\n_Zdanie._\n", encoding="utf-8")
    return d


@pytest.fixture
def configured(tmp_path, monkeypatch):
    def put(**cfg) -> Path:  # noqa: ANN003
        monkeypatch.setattr(workshop, "_config", lambda: WorkshopCfg(**cfg))
        monkeypatch.setenv("BLAZEN_DATA_DIR", str(tmp_path / "data"))
        return _stored(tmp_path, PROPOSAL)

    return put


def test_the_report_and_the_morning_sentence(tmp_path, configured, monkeypatch):
    d = configured(enabled=True)
    res = Result(
        "kept", "powód", [{"id": "p1", "title": "T"}],
        [{"id": "p1", "title": "T", "status": "ok", "error": ""}], 1,
        [{"name": "g", "status": "pass"}], {"subscription": {"calls": 2}}, None,
        f"night/{DAY}", "pass", {"verdict": "same", "reasons": []},
    )  # fmt: skip
    monkeypatch.setattr(Workshop, "night", lambda *_a, **_k: res)
    workshop.nightly(tmp_path, DAY)
    rep, md = json.loads((d / f"{DAY}.json").read_text()), (d / f"{DAY}.md").read_text()
    assert rep["workshop"]["branch"] == f"night/{DAY}" and rep["workshop"]["done"] == 1
    assert rep["summary"].startswith("Zdanie. Przygotowałam też gałąź")
    assert rep["summary_en"].startswith("Sentence. I also prepared a branch")
    for part in ("## Warsztat", "[ok] T", "g: pass", "subscription: calls 2", f"night/{DAY}"):
        assert part in md
    assert md.count("Zdanie.") == 1


def test_a_forced_run_is_not_too_late_for_the_workshop(tmp_path, configured, monkeypatch):
    """26.12: a --force catch-up at noon skipped the workshop ("za późno")."""
    configured(enabled=True)
    seen: list[bool] = []

    def night(_self, _day, _report, _card, *, nightly=True):  # noqa: ANN001, ANN202
        seen.append(nightly)
        return Result("nothing", "", [], [], 0, [], {}, None, "", "", None)

    monkeypatch.setattr(Workshop, "night", night)
    workshop.nightly(tmp_path, DAY)
    workshop.nightly(tmp_path, DAY, by_hand=True)
    assert seen == [True, False]


def test_off_by_default_and_the_shipped_config_is_complete(tmp_path, configured, monkeypatch):
    shipped = yaml.safe_load((REPO / "configs" / "learning.yaml").read_text("utf-8"))
    block = shipped["nightly"]["workshop"]
    assert WorkshopCfg.from_config(block) == WorkshopCfg()
    assert set(block) == set(WorkshopCfg.__dataclass_fields__)
    assert not WorkshopCfg().enabled and not WorkshopCfg().apply
    d = configured()
    before = (d / f"{DAY}.json").read_text()
    workshop.nightly(tmp_path, DAY)
    assert entry.main(["--workshop", "--day", DAY]) == 0
    assert (d / f"{DAY}.json").read_text() == before


def test_dry_run_prints_the_task_file_and_runs_nothing(configured, monkeypatch, capsys):
    configured()
    monkeypatch.setattr(Workshop, "night", lambda *_a, **_k: pytest.fail("ran"))
    assert entry.main(["--workshop-dry-run"]) == 0
    assert [t["id"] for t in json.loads(capsys.readouterr().out)] == ["p1"]
    assert entry.main(["--workshop-dry-run", "--day", "2020-01-01"]) == 2


def test_the_command_line_checks_the_day(configured):
    configured(enabled=True)
    assert entry.main(["--workshop-rollback", "../../etc"]) == 2
    assert entry.main(["--workshop-rollback", DAY]) == 1  # no backup
    assert entry.main(["--workshop", "--day", "../x"]) == 2


def test_the_nightly_run_calls_it_after_the_scorecard():
    source = Path(str(entry.__file__)).read_text(encoding="utf-8")
    assert source.index("scorecard.nightly(state") < source.index("workshop.nightly(state")


def test_a_gate_that_is_red_before_any_change_starts_no_ladder(tmp_path):
    rig = Rig(tmp_path)
    rig.baseline = Done(2, "1 failed, 135 passed")
    res = rig.night()
    assert res.outcome == "failed" and "przed zmianami" in res.note
    assert rig.ran("llm-gate") == []
    env = rig.envs["make check-night"]
    assert not any("TOKEN" in k or "KEY" in k or k.startswith("BLAZEN") for k in env)


def test_a_night_without_a_change_is_tried_once_more_on_the_deep_model(tmp_path):
    rig = Rig(tmp_path)
    rig.commit = {}
    rig.result = {"status": "no_change", "exit_code": 4,
                  "tasks": [{"id": "p1", "title": "t", "status": "no_change", "error": ""}]}  # fmt: skip
    res = rig.night()
    ladders = rig.ran("llm-gate")
    assert res.outcome == "no_change" and len(ladders) == 2
    second = json.loads(Path(ladders[1][ladders[1].index("--tasks") + 1]).read_text())
    assert [t["size"] for t in second] == ["large"]
    assert len([c for c in rig.ran("make") if c[-1] == "check-night"]) == 1  # not twice
    assert any("głębszym" in n for n in res.notes)


def test_a_large_task_is_not_tried_again():
    tasks = [{"id": "p1", "size": "large"}, {"id": "p2", "size": "small"}, {"id": "p3", "size": "small"}]
    results = [{"id": "p1", "status": "no_change"}, {"id": "p2", "status": "ok"},
               {"id": "p3", "status": "no_change"}]  # fmt: skip
    assert deeper(tasks, results) == [{"id": "p3", "size": "large"}]


def test_the_reviewer_is_told_what_keeps_a_proposal_out_of_the_workshop():
    # 2026-12-25: two of four proposals repeated the digest and were dropped; a third
    # asked to "log" mentions that the report already counts.
    from blazend.domains.ai_orchestrator.adapters.rpi5.learning.day_review import CLAUDE_SYSTEM

    assert "nie trafi do nocnego warsztatu" in CLAUDE_SYSTEM
    assert "`none`" in CLAUDE_SYSTEM and "`unlogged`" in CLAUDE_SYSTEM
