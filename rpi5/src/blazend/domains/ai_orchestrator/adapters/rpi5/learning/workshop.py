"""The night workshop (2026-12-24): Jessica works on her own code at night.

The last stage of the nightly run, off by default (``learning.yaml
nightly.workshop``). See docs/26-NIGHT-WORKSHOP.md.

1. **Tasks** — :func:`pick_tasks` turns Claude's own proposals of this night and
   the scorecard's counts into a task file. The ladder's reviewer is Claude, so
   nothing else may go in: :func:`shareable` guards it.
2. **Workspace** — a fresh git worktree of the deployed commit under
   ``<state>/learning/workshop/<day>/tree``, never the owner's checkout.
3. **Ladder** — ``llm-gate code --ladder``: local models write, Claude reviews;
   the result is a branch ``night/<day>``.
4. **Verdict** — ``make test-fast`` on the branch, then the scorecard's replay run
   by the branch's own code, compared with tonight's card.
5. **Apply** — only with ``apply: true`` and only when everything above is good:
   backup, copy, import check, unit restarts, health check; any failure puts the
   backup back. Otherwise the branch waits for the owner. Nothing is ever pushed.

Whatever goes wrong here is an outcome in the report, never a failed night.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import blazend
from blazend.domains.ai_orchestrator.adapters.rpi5.learning import reports, scorecard

log = logging.getLogger(__name__)

DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_RUN_DIR = re.compile(r"(\d{4}-\d{2}-\d{2})(-\d+)?")
_SUBMODULE = "domains/llm-gate"
_LADDER_SCHEMA = 1
_SETTLE_S = 20.0  # units get this long before the health check
_PAUSE_S = 3.0  # between stop and start (a plain restart races, see docs/26)
_MAX_WAIT_H = 12.0  # a nightly run later than this before the deadline missed it


# -- configuration -------------------------------------------------------------------


@dataclass(frozen=True)
class WorkshopCfg:
    enabled: bool = False
    apply: bool = False
    repo: str = ""
    ref: str = "main"
    max_tasks: int = 3
    deadline: str = "05:30"
    purpose: str = "selfimprove"
    max_usd: float = 0.0
    slot: str = ""
    gate_timeout_s: float = 3600.0
    restart_units: tuple[str, ...] = ()
    health_cmd: tuple[str, ...] = ("scripts/llm-gate-health",)
    keep_days: int = 7

    @classmethod
    def from_config(cls, d: dict[str, Any] | None) -> WorkshopCfg:
        d = d or {}
        cmd = d.get("health_cmd", list(cls.health_cmd)) or ()
        return cls(
            enabled=bool(d.get("enabled", False)),
            apply=bool(d.get("apply", False)),
            repo=str(d.get("repo", "") or ""),
            ref=str(d.get("ref", "main") or "main"),
            max_tasks=max(1, min(8, int(d.get("max_tasks", 3)))),  # 8 = the ladder's limit
            deadline=str(d.get("deadline", "05:30")),
            purpose=str(d.get("purpose", "selfimprove")),
            max_usd=float(d.get("max_usd", 0.0)),
            slot=str(d.get("slot", "") or ""),
            gate_timeout_s=float(d.get("gate_timeout_s", 3600)),
            restart_units=tuple(str(u) for u in d.get("restart_units") or ()),
            health_cmd=tuple(shlex.split(cmd) if isinstance(cmd, str) else map(str, cmd)),
            keep_days=max(1, int(d.get("keep_days", 7))),
        )


# -- 1. the tasks --------------------------------------------------------------------

HOUSE_RULES = (
    "House rules, always:\n"
    "- First add a test that fails without the change (rpi5/tests/unit or "
    "rpi5/tests/component), then make it pass. Existing tests may not be changed or removed.\n"
    "- Keep Polish and English in parity: every trigger, phrase and example you add or "
    "change exists in both `pl` and `en`; Polish comes first.\n"
    "- Do not touch the paths listed in .llm-gate/protected.yaml.\n"
    "- Never widen what leaves the device: heard transcripts, notes, memory and other "
    "private sources do not enter any text that is sent to a cloud model.\n"
    "- Make the smallest change that does the job. If the text above is not a change to "
    "this repository's code or configuration, change nothing."
)

# The owner (or a person at the device) has to do it.
_FOR_OWNER = re.compile(
    r"^\W*(ask|zapytaj|spytaj|dopytaj|popro[sś])\b"
    r"|\b(ask|tell|remind) the owner\b|\bthe owner (should|must|needs|has to|decides?)\b"
    r"|\b(za|s|do)pyta\w* (o to )?(właściciel|błazn)\w*|\bpopro\w+ (właściciel|błazn)\w*"
    r"|\bwłaściciel\w* (powin\w+|mus\w+|decyd\w+)|\bdecyzj\w+ właściciel\w*"
    r"|\bustal\w* z (właściciel|błazn)\w*"
    r"|\b(buy|purchase|kup|kupić|dokup\w*|hardware|sprzęt\w*)\b",
    re.IGNORECASE,
)
# A night task may not go there (.llm-gate/protected.yaml), or it is not code.
_OFF_LIMITS = re.compile(
    r"\b(rust\w*|crates?|android\w*|ios|firmware|kernel|jądr\w+|sterownik\w*|drivers?)\b"
    r"|llm-gate|\bwake[- ]?word\b|\bmodel\w* wake\b|\bwake model\b|\bretren\w+|\bretrain\w*"
    r"|\bdotren\w+|\bsystem\.yaml\b",
    re.IGNORECASE,
)
_CODE = re.compile(
    r"trigger|wyzwalacz|reg(ex|uł)|wyrażeni|wzorzec|wzorc|\bkod|\bcode|konfig|config|\.ya?ml|\.py\b"
    r"|pr[oó]g|threshold|funkcj|function|handler|pars(er|ow|ing)|inten(t|cj)|polece|command"
    r"|fraz|phrase|odpowied|repl(y|ies)|prompt|\btest|leksykon|lexicon|synonim|synonym|alias"
    r"|obsłu|obsług|popraw|napraw|\bfix|\bbug|błąd|błęd"
    # what the review of 2026-12-22 really wrote: the job's own data flow
    r"|\blog(ow|u[jg]|\b|ging|s\b)|zapis|przekaz|wpis(yw|a)|transkry|raport|\breport|digest"
    r"|klasyfik|classif|segment|\bpol[eau]\b|\bfield|licz(y|nik|ba|enie)|\bcount",
    re.IGNORECASE,
)
_RISKY = re.compile(
    r"\b(usu[wńn]\w*|kasuj\w*|skasuj\w*|delet\w+|remov\w+|priva\w+|prywatn\w+|token\w*"
    r"|secret\w*|sekret\w*|hasł\w+|password\w*|securit\w+|bezpiecz\w+|restart\w*|systemd|ssh)\b",
    re.IGNORECASE,
)
_PATH = re.compile(r"\b(?:rpi5|configs|docs|scripts)/[\w./-]+\.(?:py|yaml|md)\b")
_QUOTED = re.compile(r"[„\"“«‘'`][^„”\"“«»’'`]*[”\"»’'`]")
_SIZES = ("small", "medium", "large")
_SEED_ID = re.compile(r"seed:([a-z0-9_.]+)#[0-9a-f]+")


def is_code_change(proposal: Mapping[str, Any]) -> bool:
    """Can a coding run do this? Simple rules; when in doubt, no."""
    what = f"{proposal.get('obszar', '')}: {proposal.get('zmiana', '')}"
    if not str(proposal.get("zmiana") or "").strip():
        return False
    if _FOR_OWNER.search(str(proposal["zmiana"]).strip()) or _FOR_OWNER.search(what):
        return False
    return not _OFF_LIMITS.search(what) and bool(_CODE.search(what))


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def shareable(task: Mapping[str, Any], report: Mapping[str, Any]) -> bool:
    """May Claude read this task? Not when it holds an id made from a household
    sentence (``learned:…``) or repeats the local digest of what was heard: a
    whole entry, or five of its words in a row."""
    text = json.dumps(task, ensure_ascii=False)
    if "learned:" in text.lower():
        return False
    words = " ".join(["", *_words(text), ""])
    digest = report.get("digest") or {}
    for entry in [*(digest.get("local_proposals") or []), *(digest.get("unmet") or [])]:
        w = _words(str(entry))
        n = min(5, len(w))
        if n >= 2 and any(
            f" {' '.join(w[i : i + n])} " in words for i in range(len(w) - n + 1)
        ):
            return False
    return True


def _proposal_task(k: int, p: Mapping[str, Any]) -> dict[str, Any]:
    area, change, why = (str(p.get(x) or "").strip() for x in ("obszar", "zmiana", "powod"))
    size = _SIZES[0 if len(change) < 160 else 1 if len(change) < 320 else 2]
    # The title becomes a commit subject: no quoted sentence in it.
    title = " ".join(_QUOTED.sub("", area).split())[:80] or "a proposal of the nightly review"
    return {
        "id": f"p{k}",
        "title": f"Night workshop: {title}",
        "instruction": (
            "A proposal from the nightly review of the voice assistant (in Polish):\n"
            f"Area: {area}\nChange: {change}\nReason: {why}\n\n{HOUSE_RULES}"
        ),
        "files": sorted(set(_PATH.findall(f"{area} {change}"))),
        "depends_on": [],
        "size": size,
        "risk": "high" if _RISKY.search(f"{area} {change}") else "low",
    }


def _scorecard_task(card: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Curated examples (they are in the repository) that are no longer
    recognised. Learned ones are left out: their ids hash what somebody said."""
    rep = (card or {}).get("replay") or {}
    ids = {*(rep.get("regressed") or []), *(rep.get("regressed_tonight") or [])}
    lost = Counter(m[1] for i in ids if (m := _SEED_ID.fullmatch(str(i))))
    if not lost:
        return None
    names = ", ".join(f"{intent} ({n})" for intent, n in sorted(lost.items()))
    return {
        "id": "scorecard",
        "title": "Night workshop: known commands are no longer recognised",
        "instruction": (
            "The nightly scorecard resolves every example sentence of "
            "configs/command-examples.yaml with the triggers and the command index. Examples "
            f"of these commands (how many) are no longer recognised: {names}. Find out why "
            f"and repair it without changing the examples.\n\n{HOUSE_RULES}"
        ),
        "files": ["configs/command-examples.yaml", "configs/intents/system.yaml"],
        "depends_on": [],
        "size": "small",
        "risk": "low",
    }


def pick_tasks(
    report: Mapping[str, Any], card: Mapping[str, Any] | None, limit: int
) -> list[dict[str, Any]]:
    """The night's task file, small ones first. Reads two things only: what
    Claude itself proposed, and the scorecard."""
    found = [t] if (t := _scorecard_task(card)) else []
    for k, p in enumerate((report.get("claude") or {}).get("proposals") or [], 1):
        if isinstance(p, dict) and is_code_change(p):
            found.append(_proposal_task(k, p))
    found = [t for t in found if shareable(t, report)]
    return sorted(found, key=lambda t: _SIZES.index(t["size"]))[:limit]


_DEEP_MIN_S = 1800.0  # a second try needs at least this long before the deadline


def deeper(
    tasks: Sequence[Mapping[str, Any]], results: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """The tasks a ladder ended without a change, sized to start on the deep
    model (agent.yaml ``ladder.large_starts_deep``). None that already did."""
    idle = {str(r.get("id")) for r in results if r.get("status") == "no_change"}
    return [{**t, "size": "large"} for t in tasks if t["id"] in idle and t.get("size") != "large"]


# -- processes -----------------------------------------------------------------------


@dataclass(frozen=True)
class Done:
    code: int
    out: str = ""
    err: str = ""

    def tail(self) -> str:
        lines = (self.err.strip() or self.out.strip()).splitlines()
        return lines[-1][:200] if lines else ""


def gate_tail(out: str, err: str = "") -> list[str]:
    """What a red gate said, shortly: its FAILED and ERROR lines (at most 5, in order),
    else its last 3 lines that are not empty; each cut to 200 characters."""
    lines = [x.strip() for x in f"{out}\n{err}".splitlines() if x.strip()]
    named = [x for x in lines if x.startswith(("FAILED ", "ERROR "))]
    return [x[:200] for x in (named[:5] or lines[-3:])]


class Runner(Protocol):
    def __call__(
        self,
        argv: Sequence[str],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout: float = 120.0,
    ) -> Done: ...


def run_process(
    argv: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float = 120.0,
) -> Done:
    """Never raises: 127 = could not be started, 124 = stopped after ``timeout``
    together with everything it started."""
    try:
        proc = subprocess.Popen(  # noqa: S603 — fixed commands and operator config
            list(argv),
            cwd=cwd,
            env=dict(env) if env is not None else None,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            start_new_session=True,
        )
    except OSError as exc:
        return Done(127, err=f"{argv[0]}: {exc.strerror}")
    try:
        out, err = proc.communicate(timeout=timeout)
        return Done(proc.returncode, out, err)
    except subprocess.TimeoutExpired:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                pass
            try:
                proc.communicate(timeout=30)
                break
            except subprocess.TimeoutExpired:
                continue
        return Done(124, err=f"{argv[0]}: stopped after {timeout:.0f} s")


# What every child may see. PYTHONPATH stays out: it points at the live code.
_BASE_ENV = (
    "HOME", "USER", "LOGNAME", "PATH", "SHELL", "LANG", "LC_ALL", "TZ", "TMPDIR",
    "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
    "DBUS_SESSION_BUS_ADDRESS", "CARGO_HOME", "RUSTUP_HOME",
)  # fmt: skip
# llm-gate's own (its docs/CONFIGURATION.md §2, SLOTS.md §4); each also has a
# BLAZEN_ spelling.
_GATE_ENV = (
    "TOKEN", "URL", "PERMISSIONS", "CONFIG_ROOT", "STATE_DIR", "RUNTIME_DIR", "SLOT_DIR",
    "MESH", "NODE", "HOST",
)  # fmt: skip
_GATE_ENV_OLD = ("BLAZEN_GATEWAY_TOKEN", "BLAZEN_DATA_DIR")


def base_env(environ: Mapping[str, str]) -> dict[str, str]:
    """For git, make and the tests: no key, no token, no path to household data."""
    env = {k: environ[k] for k in _BASE_ENV if k in environ}
    if home := env.get("HOME"):  # a user unit's PATH has neither
        extra = [f"{home}/.local/bin", f"{home}/.cargo/bin"]
        have = env.get("PATH", os.defpath).split(os.pathsep)
        env["PATH"] = os.pathsep.join([*have, *(p for p in extra if p not in have)])
    return env


def gate_env(environ: Mapping[str, str], *, api: bool = False) -> dict[str, str]:
    """For llm-gate. The Anthropic key only when the run may spend API dollars."""
    names = [f"{p}_{n}" for p in ("LLM_GATE", "BLAZEN") for n in _GATE_ENV] + [*_GATE_ENV_OLD]
    if api:
        names.append("ANTHROPIC_API_KEY")
    return base_env(environ) | {k: environ[k] for k in names if k in environ}


# -- files ---------------------------------------------------------------------------


def tree_digest(root: Path, pattern: str = "**/*") -> str:
    """Names and contents under ``root``, without Python caches."""
    h = hashlib.sha256()
    for p in sorted(root.glob(pattern)):
        if p.is_file() and "__pycache__" not in p.parts:
            h.update(f"{p.relative_to(root).as_posix()}\0".encode())
            h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def in_checkout(path: Path) -> bool:
    p = path.resolve()
    return any((q / ".git").exists() for q in (p, *p.parents))


_SRC = "rpi5/src/blazend"
_CONFIG = re.compile(r"configs/[^/]+\.yaml")
# These come with a change but are not installed: they do nothing to the live system.
_INERT = ("rpi5/tests/", "docs/")
# What decides about the workshop itself, and the appliance's defaults: by hand only.
_BY_HAND = (
    "configs/learning.yaml",
    "configs/system.yaml",
    f"{_SRC}/domains/ai_orchestrator/adapters/rpi5/learning/workshop.py",
)


def cannot_apply(paths: Iterable[str]) -> str:
    """Why this change needs the owner, or '' when it can be installed."""
    paths = list(paths)
    if own := sorted(p for p in paths if p in _BY_HAND):
        return f"zmienia zasady pracy nocnej lub ustawienia urządzenia: {', '.join(own)}"
    live = [p for p in paths if p.startswith(f"{_SRC}/") or _CONFIG.fullmatch(p)]
    other = sorted(p for p in paths if p not in live and not p.startswith(_INERT))
    if other:
        return f"zmienia pliki, których nocny warsztat nie instaluje: {', '.join(other[:5])}"
    return "" if live else "same testy lub dokumentacja, nie ma czego instalować"


# -- units ---------------------------------------------------------------------------

_UNIT = re.compile(r"blazend?-[a-z0-9-]+")
# audio-in: whoever reads its ring goes deaf when it restarts. env: rewrites the
# audio devices. self-improve: that is this very process.
_NEVER_UNITS = frozenset({"blazend-audio-in", "blazend-env", "blazend-self-improve"})


def check_units(units: Iterable[str]) -> tuple[list[str], str]:
    """(service names, '') or ([], why not)."""
    out: list[str] = []
    for raw in units:
        name = raw.strip().removesuffix(".service")
        if not _UNIT.fullmatch(name) or name in _NEVER_UNITS:
            return [], f"restart_units: {raw!r} nie wolno restartować z warsztatu"
        if name not in out:
            out.append(name)
    return (out, "") if out else ([], "restart_units jest puste")


def with_nlu(units: Sequence[str]) -> list[str]:
    """nlu requires asr: it stops with it and does not come back by itself."""
    extra = "blazend-asr" in units and "blazend-nlu" not in units
    return [*units, "blazend-nlu"] if extra else list(units)


# -- the night -----------------------------------------------------------------------

SKIPPED, BUSY, NOTHING, FAILED = "skipped", "busy", "nothing", "failed"
NO_CHANGE, KEPT, APPLIED, ROLLED_BACK = "no_change", "kept", "applied", "rolled_back"

_OUTCOME_PL = {
    SKIPPED: "pominięty",
    BUSY: "pominięty tej nocy: GPU zajęte",
    NOTHING: "brak zadań",
    FAILED: "nieudany",
    NO_CHANGE: "bez zmian w kodzie",
    KEPT: "gałąź czeka na właściciela",
    APPLIED: "zmiany działają na żywo",
    ROLLED_BACK: "zmiany wycofane",
}


@dataclass
class Result:
    outcome: str = NOTHING
    note: str = ""
    offered: list[dict[str, str]] = field(default_factory=list)
    tasks: list[dict[str, str]] = field(default_factory=list)
    done: int = 0
    checks: list[dict[str, str]] = field(default_factory=list)
    cost_by_route: dict[str, Any] = field(default_factory=dict)
    cut: dict[str, Any] | None = None
    branch: str = ""
    gate: str = ""  # pass / fail / timeout
    gate_tail: list[str] = field(default_factory=list)  # of a gate that did not pass
    card: dict[str, Any] | None = None  # the replay verdict against tonight's card
    notes: list[str] = field(default_factory=list)

    def end(self, outcome: str, note: str = "") -> Result:
        self.outcome, self.note = outcome, note
        return self


def _dict(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


def _dicts(v: Any) -> list[dict[str, Any]]:
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


_JOB = (
    "Small improvements to a voice assistant, found by its own nightly review. Each task "
    "stands alone. Prefer leaving a task undone to guessing."
)

# Every Python entry point the units run; importing one starts nothing.
IMPORTS = (
    "blazend.domains.ai_orchestrator.adapters.rpi5.brain.__main__",
    "blazend.domains.ai_orchestrator.adapters.rpi5.learning.__main__",
    "blazend.domains.voice_input.adapters.rpi5.asr.__main__",
    "blazend.domains.voice_input.adapters.rpi5.listen.__main__",
    "blazend.domains.systems.adapters.rpi5.orchestrator.__main__",
)

# Run by the branch's own code. Prints a full card: ids and counts, no sentences.
_REPLAY = (
    "import json\n"
    "from pathlib import Path\n"
    "import os\n"
    "from blazend.domains.ai_orchestrator.adapters.rpi5.learning import scorecard as s\n"
    "state = Path(os.environ['BLAZEN_DATA_DIR']).parent\n"
    "print(json.dumps(s._measure_now(state, s.ScorecardCfg())))\n"
)


def _live_code() -> Path:
    return Path(str(blazend.__file__)).resolve().parent


@dataclass
class Workshop:
    state: Path
    cfg: WorkshopCfg
    run: Runner = run_process
    sleep: Callable[[float], None] = time.sleep
    now: Callable[[], datetime] = datetime.now
    environ: Mapping[str, str] = field(default_factory=lambda: dict(os.environ))
    live: Path = field(default_factory=_live_code)
    python: str = sys.executable
    links: Callable[[], list[str]] = lambda: _worktree_links()

    # .. places ..

    @property
    def root(self) -> Path:
        return self.state / "learning" / "workshop"

    @property
    def repo(self) -> Path:
        return Path(self.cfg.repo).expanduser()

    def _roots(self) -> list[Path]:
        value = self.environ.get("BLAZEN_CONFIG_ROOT", "")
        return [Path(p) for p in value.split(os.pathsep) if p]

    def _git(self, where: Path, *args: str, timeout: float = 120.0) -> Done:
        return self.run(
            ["git", "-C", str(where), *args], env=base_env(self.environ), timeout=timeout
        )

    # .. the whole stage ..

    def night(
        self,
        day: str,
        report: Mapping[str, Any],
        card: Mapping[str, Any] | None,
        *,
        nightly: bool = True,
    ) -> Result:
        res = Result()
        try:
            return self._night(res, day, report, card, nightly)
        except Exception as exc:  # noqa: BLE001 — the workshop never fails the night
            log.exception("the night workshop failed")
            return res.end(FAILED, f"błąd warsztatu: {type(exc).__name__}: {exc}"[:300])

    def _night(
        self,
        res: Result,
        day: str,
        report: Mapping[str, Any],
        card: Mapping[str, Any] | None,
        nightly: bool,
    ) -> Result:
        cfg = self.cfg
        if not cfg.repo or not (self.repo / ".git").exists():
            return res.end(SKIPPED, "brak repozytorium (nightly.workshop.repo)")
        left = self._until_deadline()
        if left is None:
            return res.end(SKIPPED, f"deadline {cfg.deadline!r} nie jest godziną GG:MM")
        if nightly and left > _MAX_WAIT_H * 3600:
            return res.end(SKIPPED, f"za późno: minęła {cfg.deadline}")
        self.prune()
        tasks = pick_tasks(report, card, cfg.max_tasks)
        if not tasks:
            return res.end(NOTHING)
        res.offered = [{"id": t["id"], "title": t["title"]} for t in tasks]
        if ".venv" not in self.links():
            # Otherwise no task has the tools its checks need.
            return res.end(SKIPPED, "agent.yaml worktree.link nie zawiera .venv")

        name, branch = self._free_name(day)
        run_dir = self.root / name
        run_dir.mkdir(parents=True, mode=0o700)
        tree = run_dir / "tree"
        base, why = self._workspace(tree)
        if why:
            return res.end(FAILED, why)
        installed = self._sources(tree)

        file = run_dir / "tasks.json"
        file.write_text(json.dumps(tasks, ensure_ascii=False, indent=1), encoding="utf-8")
        stop = self._ladder(res, tree, file, branch, run_dir)
        if stop is not None and stop.outcome == NO_CHANGE and not stop.note:
            # 2026-12-25: the fast model read 36 files and changed nothing, and a
            # ladder ends there. One more try, started on the deep model.
            again = deeper(tasks, res.tasks)
            if again and (self._until_deadline() or 0.0) > _DEEP_MIN_S:
                res.notes.append("druga próba na głębszym modelu: " + ", ".join(t["id"] for t in again))
                file = run_dir / "tasks-deep.json"
                file.write_text(json.dumps(again, ensure_ascii=False, indent=1), encoding="utf-8")
                stop = self._ladder(res, tree, file, branch, run_dir, second=True)
        if stop:
            return stop
        tip = self._git(tree, "rev-parse", "--verify", "-q", f"refs/heads/{branch}").out.strip()
        if not tip or tip == base:
            return res.end(NO_CHANGE)
        res.branch = branch

        if why := self._judge(res, tree, branch, card):
            return res.end(KEPT, why)
        if not cfg.apply:
            return res.end(KEPT, "tylko propozycja (apply: false)")
        return self._apply(res, run_dir, base, tip, installed)

    def _until_deadline(self) -> float | None:
        """Seconds to the next ``deadline`` (the ladder reads it the same way)."""
        m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", self.cfg.deadline.strip())
        if not m:
            return None
        now = self.now().replace(tzinfo=None)
        at = now.replace(hour=int(m[1]), minute=int(m[2]), second=0, microsecond=0)
        return ((at if at > now else at + timedelta(days=1)) - now).total_seconds()

    # .. 2. workspace ..

    def _free_name(self, day: str) -> tuple[str, str]:
        """A second run of the same day must not touch the first one's backup."""
        for k in range(1, 100):
            name = day if k == 1 else f"{day}-{k}"
            ref = f"refs/heads/night/{name}"
            taken = self._git(self.repo, "rev-parse", "--verify", "-q", ref).code == 0
            if not taken and not (self.root / name).exists():
                return name, f"night/{name}"
        raise RuntimeError(f"too many workshop runs for {day}")

    def _workspace(self, tree: Path) -> tuple[str, str]:
        """(base commit, '') or ('', why not)."""
        r = self._git(self.repo, "worktree", "add", "--detach", str(tree), self.cfg.ref)
        if r.code != 0:
            return "", f"git worktree: {r.tail()}"
        base = self._git(tree, "rev-parse", "HEAD").out.strip()
        if (tree / ".gitmodules").exists():  # from the checkout's copy, not the network
            r = self._git(
                tree,
                *("-c", "protocol.file.allow=always"),
                *("-c", f"submodule.{_SUBMODULE}.url={self.repo.resolve() / _SUBMODULE}"),
                *("submodule", "update", "--", _SUBMODULE),
                timeout=300,
            )
            if r.code != 0:
                return "", f"git submodule: {r.tail()}"
        # A virtualenv of its own: `make venv` in a linked one would point the
        # owner's editable installs at this tree.
        env = self._make_env()
        # The checkout's versions: a newer ruff alone turns the whole gate red.
        pip = self.repo.resolve() / ".venv" / "bin" / "python"
        r = self.run(
            [str(pip), "-m", "pip", "list", "--format=freeze", "--exclude-editable"], env=env
        )
        if r.code != 0 or not r.out.strip():
            return "", f"wersje pakietów z {pip}: {r.tail()}"
        pins = tree.parent / "constraints.txt"
        pins.write_text(r.out, encoding="utf-8")
        env["PIP_CONSTRAINT"] = str(pins)
        r = self.run(["make", "venv"], cwd=tree, env=env, timeout=1800)
        return (base, "") if r.code == 0 else ("", f"make venv: {r.tail()}")

    def _make_env(self) -> dict[str, str]:
        # One Rust build cache for all nights: a cold one costs minutes and gigabytes.
        return base_env(self.environ) | {"CARGO_TARGET_DIR": str(self.root / "cargo-target")}

    def prune(self) -> None:
        """Workspaces and backups older than ``keep_days``; branches stay."""
        oldest = (self.now() - timedelta(days=self.cfg.keep_days)).date().isoformat()
        for d in sorted(self.root.iterdir()) if self.root.is_dir() else []:
            m = _RUN_DIR.fullmatch(d.name)
            if m is None or m[1] >= oldest or d.is_symlink():
                continue
            self._git(self.repo, "worktree", "remove", "--force", str(d / "tree"))
            shutil.rmtree(d, ignore_errors=True)
        self._git(self.repo, "worktree", "prune")

    # .. 3. the ladder ..

    def _ladder(
        self, res: Result, tree: Path, tasks: Path, branch: str, run_dir: Path, *, second: bool = False
    ) -> Result | None:
        """Run it and read its answer; a :class:`Result` when the night ends here.
        The ``second`` run (the deep model) skips the gate that just passed."""
        cfg = self.cfg
        # A gate that is red before any change can pass no task (2026-12-24: the
        # ladder still worked half an hour on one); `-o venv` as in the verdict.
        if not second:
            r = self.run(
                ["make", "-o", "venv", "check-night"],
                cwd=tree,
                env=self._make_env(),
                timeout=cfg.gate_timeout_s,
            )
            if r.code != 0:
                return res.end(FAILED, f"bramka czerwona przed zmianami: {r.tail()}"[:400])
        argv = ["llm-gate", "code", "--ladder", "-p", _JOB, "--tasks", str(tasks)]
        argv += ["--branch", branch, "--deadline", cfg.deadline, "--purpose", cfg.purpose]
        argv += ["--max-usd", f"{cfg.max_usd:g}", "--output", "json"]
        for command in _check_commands(tree):
            argv += ["--allow", f"bash:{command}"]
        if cfg.slot:  # not `slot run`: only a ladder with its own slot gives way to a person
            argv += ["--slot", cfg.slot]
        # The deadline ends the run; this only stops one that hangs.
        limit = (self._until_deadline() or 0.0) + 1800
        env = gate_env(self.environ, api=cfg.max_usd > 0)
        r = self.run(argv, cwd=tree, env=env, timeout=limit)
        name = "result-deep.json" if second else "result.json"
        (run_dir / name).write_text(r.out, encoding="utf-8")
        if r.code == 127:
            return res.end(FAILED, f"nie można uruchomić llm-gate: {r.tail()}")
        try:
            data = _dict(json.loads(r.out))
        except ValueError:
            data = {}
        if data.get("status") == "busy" or (r.code == 5 and "tasks" not in data):
            return res.end(BUSY)
        if data.get("schema") != _LADDER_SCHEMA:
            return res.end(FAILED, f"llm-gate: niezrozumiały wynik (kod {r.code}) {r.tail()}")
        if data.get("status") == "error":
            return res.end(FAILED, f"llm-gate: {str(data.get('error'))[:300]}")
        made = _dict(data.get("branch"))
        res.tasks = [
            {k: str(t.get(k) or "")[:300] for k in ("id", "title", "status", "error")}
            for t in _dicts(data.get("tasks"))
        ]
        res.done = sum(1 for t in res.tasks if t["status"] == "ok")
        res.checks = [
            {k: str(c.get(k) or "") for k in ("name", "status")} for c in _dicts(data.get("checks"))
        ]
        res.cost_by_route = _dict(data.get("cost_by_route"))
        res.cut = _dict(_dict(data.get("chain_end")).get("cut")) or None
        if res.cut:
            res.notes.append(_cut_note(res.cut))
        if data.get("status") != "ok":
            # LADDER.md §4: a failed ladder is never applied. `unreviewed` means
            # that a change it calls risky was not read by the reviewer.
            res.notes.append(f"drabina: {data.get('status')} {data.get('error') or ''}".strip())
        self._ladder_ok = data.get("status") == "ok"
        if not made.get("written"):
            note = str(made.get("error") or "")[:300]
            return res.end(FAILED if note else NO_CHANGE, note)
        return None

    _ladder_ok: bool = field(default=False, init=False)

    # .. 4. the verdict ..

    def _judge(
        self, res: Result, tree: Path, branch: str, tonight: Mapping[str, Any] | None
    ) -> str:
        """'' when the branch may go live, else why it stays a branch."""
        # Detached: a checked-out branch could not be checked out by the owner.
        r = self._git(tree, "checkout", "--detach", "-q", branch)
        if r.code != 0:
            return f"git checkout: {r.tail()}"
        # `-o venv`: a branch does not get to install packages.
        r = self.run(
            ["make", "-o", "venv", "test-fast"],
            cwd=tree,
            env=self._make_env(),
            timeout=self.cfg.gate_timeout_s,
        )
        res.gate = "pass" if r.code == 0 else "timeout" if r.code == 124 else "fail"
        if res.gate != "pass":
            res.gate_tail = gate_tail(r.out, r.err)
            return f"make test-fast: {res.gate}"
        card = self._replay(tree)
        if not (tonight or {}).get("replay") or not card.get("replay"):
            return "powtórki poleceń nie dało się porównać z dzisiejszą kartą"
        verdict = scorecard.compare(dict(tonight or {}), card)
        res.card = verdict.to_json()
        if verdict.verdict == scorecard.WORSE:
            return "karta wyników gorsza niż dzisiejsza"
        return "" if self._ladder_ok else "drabina nie skończyła wszystkiego z dobrym wynikiem"

    def _replay(self, tree: Path) -> dict[str, Any]:
        """The scorecard's replay by the branch's code and defaults, on a copy of
        the learned examples (the live state is not shown to it)."""
        with tempfile.TemporaryDirectory(prefix="replay-", dir=self.root) as tmp:
            learn = Path(tmp) / "learning"
            learn.mkdir()
            (Path(tmp) / "data").mkdir()
            examples = self.state / "learning" / "command-examples.jsonl"
            if examples.exists():
                shutil.copy2(examples, learn / examples.name)
            keep = ("BLAZEN_MODELS_DIR", "ORT_DYLIB_PATH", "LD_LIBRARY_PATH")
            roots = [tree / "configs", *self._roots()[1:]]
            env = base_env(self.environ) | {k: v for k, v in self.environ.items() if k in keep}
            env |= {
                "PYTHONPATH": str(tree / "rpi5" / "src"),
                "BLAZEN_CONFIG_ROOT": os.pathsep.join(map(str, roots)),
                "BLAZEN_DATA_DIR": str(Path(tmp) / "data"),
            }
            r = self.run([self.python, "-c", _REPLAY], cwd=Path(tmp), env=env, timeout=1200)
        try:
            return _dict(json.loads(r.out.strip().splitlines()[-1]))
        except (ValueError, IndexError):
            log.warning("replay on the branch failed (exit %d)", r.code)
            return {}

    # .. 5. apply ..

    def _sources(self, tree: Path) -> tuple[str, dict[str, bytes]]:
        return tree_digest(tree / _SRC), {
            p.name: p.read_bytes() for p in (tree / "configs").glob("*.yaml")
        }

    def _defaults(self) -> Path | None:
        roots = self._roots()
        return roots[0].resolve() if roots and roots[0].is_dir() else None

    def _targets(self) -> tuple[Path | None, str]:
        """(defaults directory, '') or (None, why the live install is off limits)."""
        defaults = self._defaults()
        if defaults is None:
            return None, "nie znam katalogu ustawień domyślnych (BLAZEN_CONFIG_ROOT)"
        for p in (self.live, defaults):
            if in_checkout(p):
                return None, f"{p} leży w repozytorium git, to nie jest instalacja"
        return defaults, ""

    def _apply(
        self,
        res: Result,
        run_dir: Path,
        base: str,
        tip: str,
        installed: tuple[str, dict[str, bytes]],
    ) -> Result:
        tree = run_dir / "tree"
        diff = self._git(tree, "diff", "--name-only", "--no-renames", "-z", base, tip)
        if diff.code != 0:
            return res.end(KEPT, f"git diff: {diff.tail()}")
        if why := cannot_apply(p for p in diff.out.split("\0") if p):
            return res.end(KEPT, why)
        units, why = check_units(self.cfg.restart_units)
        if why:
            return res.end(KEPT, why)
        defaults, why = self._targets()
        if defaults is None:
            return res.end(KEPT, why)
        # Copying over anything else would drop the difference without a word.
        code, configs = installed
        if tree_digest(self.live) != code or any(
            not (defaults / n).is_file() or (defaults / n).read_bytes() != b
            for n, b in configs.items()
        ):
            return res.end(KEPT, f"działający kod to nie {self.cfg.ref}: najpierw wdrożenie")
        if why := self._unhealthy(units, tree):
            return res.end(KEPT, f"system nie był zdrowy przed zmianą: {why}")

        backup = run_dir / "backup"
        for src, name in ((self.live, "blazend"), (defaults, "defaults")):
            r = self._copy(src, backup / name)
            if r.code != 0:
                return res.end(KEPT, f"kopia zapasowa: {r.tail()}")
        why = ""
        try:
            self._remember(backup, defaults, units, installed=False)
            why = self._install(tree, defaults)
            self._remember(backup, defaults, units, installed=True)
            why = why or self._imports() or self._restart(units)
            if not why:
                self.sleep(_SETTLE_S)
                why = self._unhealthy(units, tree)
        except Exception as exc:  # noqa: BLE001 — whatever happened, put the backup back
            log.exception("apply failed")
            why = f"{type(exc).__name__}: {exc}"
        if why:
            if bad := self._restore(backup, defaults, units, tree):
                res.notes.append(f"UWAGA: po wycofaniu nadal źle: {bad}")
            return res.end(ROLLED_BACK, why[:300])
        res.notes.append(self._fast_forward(base, res.branch))
        return res.end(APPLIED)

    def _copy(self, src: Path, dst: Path) -> Done:
        """What installer/install.sh does with the package, and ``--checksum``:
        plain rsync takes a file of the same size and time for unchanged."""
        dst.mkdir(parents=True, exist_ok=True)
        return self.run(
            ["rsync", "-a", "--checksum", "--delete", f"{src}/", f"{dst}/"],
            env=base_env(self.environ),
            timeout=300,
        )

    def _install(self, tree: Path, defaults: Path) -> str:
        r = self._copy(tree / _SRC, self.live)
        if r.code != 0:
            return f"rsync: {r.tail()}"
        for f in sorted((tree / "configs").glob("*.yaml")):
            shutil.copy(f, defaults / f.name)
        return ""

    def _remember(
        self, backup: Path, defaults: Path, units: list[str], *, installed: bool
    ) -> None:
        """For ``--workshop-rollback``: where it goes, and what is there now
        (``after`` stays null when the job was killed while copying)."""
        meta = {
            "live": str(self.live),
            "defaults": str(defaults),
            "units": units,
            "after": [tree_digest(self.live), tree_digest(defaults)] if installed else None,
        }
        (backup / "applied.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")

    def _imports(self) -> str:
        env = {**self.environ, "PYTHONPATH": str(self.live.parent)}
        code = "import importlib\n" + "".join(
            f"importlib.import_module({m!r})\n" for m in IMPORTS
        )
        r = self.run([self.python, "-c", code], cwd=self.live.parent, env=env, timeout=180)
        return f"import: {r.tail()}" if r.code != 0 else ""

    def _systemctl(self, *args: str) -> Done:
        cmd = shlex.split(self.environ.get("BLAZEN_SYSTEMCTL", "systemctl --user"))
        return self.run([*cmd, *args], env=self.environ, timeout=120)

    def _restart(self, units: Sequence[str]) -> str:
        """One at a time; every unit gets its turn even when one fails."""
        bad = []
        for unit in units:
            self._systemctl("stop", unit)
            self.sleep(_PAUSE_S)
            started = [unit, "blazend-nlu"] if unit == "blazend-asr" else [unit]
            bad += [u for u in started if self._systemctl("start", u).code != 0]
        return f"nie wystartowały: {', '.join(bad)}" if bad else ""

    def _unhealthy(self, units: Sequence[str], where: Path) -> str:
        """'' when every unit is active and the health command agrees."""
        down = [u for u in with_nlu(units) if self._systemctl("is-active", u).code != 0]
        if down:
            return f"nie działa: {', '.join(down)}"
        if self.cfg.health_cmd:
            env = gate_env(self.environ)
            r = self.run(self.cfg.health_cmd, cwd=where, env=env, timeout=180)
            if r.code != 0:
                return f"{self.cfg.health_cmd[0]}: kod {r.code}"
        return ""

    def _restore(self, backup: Path, defaults: Path, units: Sequence[str], where: Path) -> str:
        bad = []
        for name, dst in (("blazend", self.live), ("defaults", defaults)):
            r = self._copy(backup / name, dst)
            if r.code != 0:
                bad.append(f"{name}: {r.tail()}")
        why = self._restart(units)
        self.sleep(_SETTLE_S)
        return "; ".join([*bad, *filter(None, [why, self._unhealthy(units, where)])])

    def _fast_forward(self, base: str, branch: str) -> str:
        """The owner's checkout follows the live code, when nothing is in the way."""
        ahead = f"działający kod wyprzedza repozytorium; zmiany są na gałęzi {branch}"
        on = self._git(self.repo, "symbolic-ref", "--short", "-q", "HEAD").out.strip()
        dirty = self._git(self.repo, "status", "--porcelain", "--untracked-files=no")
        if on != self.cfg.ref or dirty.code != 0 or dirty.out.strip():
            return ahead
        if self._git(self.repo, "rev-parse", "HEAD").out.strip() != base:
            return ahead
        if self._git(self.repo, "merge", "--ff-only", branch).code != 0:
            return ahead
        return f"{on} przesunięty na {branch} (bez wypychania)"

    # .. rollback by hand ..

    def rollback(self, day: str, *, force: bool = False) -> tuple[bool, str]:
        """Put back what was live before the workshop of ``day``."""
        runs = [day, *(f"{day}-{k}" for k in range(2, 100))]
        backup = next(
            (b for n in runs if (b := self.root / n / "backup" / "applied.json").is_file()), None
        )
        if backup is None:
            return False, f"no workshop backup for {day}"
        meta = json.loads(backup.read_text(encoding="utf-8"))
        live, defaults = Path(meta["live"]), Path(meta["defaults"])
        units, why = check_units(meta["units"])
        if why or live != self.live or not defaults.is_dir() or in_checkout(live):
            return False, f"the backup is of another install: {live}"
        now = [tree_digest(live), tree_digest(defaults)]
        if meta["after"] is not None and now != meta["after"] and not force:
            return False, "the live code has changed since that night; --force restores anyway"
        tree = backup.parent.parent / "tree"
        why = self._restore(
            backup.parent, defaults, units, tree if tree.is_dir() else self.repo
        )
        note = f"restored the live code from before {day}; the checkout was not changed"
        return not why, note + (f"; PROBLEM: {why}" if why else "")


def _worktree_links() -> list[str]:
    from blazend.config import load

    return [str(x) for x in load("agent").get("worktree.link", []) or []]


def _check_commands(tree: Path) -> list[str]:
    """The project's checks, word for word: a permission rule matches the first
    words of a command, so ``make check-night`` does not cover ``make -s check-night``."""
    import yaml

    # `cd` and the linked interpreter: one test file at a time, from rpi5/.
    out = ["make check-night", "cd", "../.venv/bin/python -m pytest", ".venv/bin/python -m pytest"]
    try:
        data = yaml.safe_load((tree / ".llm-gate" / "checks.yaml").read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return out
    return out + [str(c["command"]) for c in _dicts(_dict(data).get("checks")) if c.get("command")]


def _cut_note(cut: Mapping[str, Any]) -> str:
    what = {"slot": "GPU oddane człowiekowi", "time": "koniec czasu"}
    kind = str(cut.get("kind") or "?")
    lost = [
        f"{label}: {', '.join(map(str, ids))}"
        for key, label in (("not_started", "nie zaczęte"), ("dropped", "przerwane"))
        if isinstance(ids := cut.get(key), list) and ids
    ]
    return "; ".join([f"przerwane — {what.get(kind, kind)}", *lost])


# -- report + morning summary --------------------------------------------------------


def section(r: Result) -> list[str]:
    """The report section (the reports are Polish)."""
    lines = ["## Warsztat", f"- wynik: {_OUTCOME_PL[r.outcome]}" + (f" — {r.note}" if r.note else "")]
    if r.offered:
        lines.append(f"- zadania: {len(r.offered)}, zrobione: {r.done}")
        state = {t["id"]: t for t in r.tasks}
        for t in r.offered:
            got = state.get(t["id"], {})
            error = f" — {got['error']}" if got.get("error") else ""
            lines.append(f"  - [{got.get('status') or 'nie uruchomione'}] {t['title']}{error}")
    if r.checks:
        lines.append("- sprawdziany: " + ", ".join(f"{c['name']}: {c['status']}" for c in r.checks))
    if r.gate:
        lines.append(f"- make test-fast: {r.gate}")
        lines += [f"  {x}" for x in r.gate_tail]
    if r.card:
        reasons = f" ({'; '.join(r.card['reasons'])})" if r.card["reasons"] else ""
        lines.append(f"- karta wyników gałęzi: {r.card['verdict']}{reasons}")
    for route, used in sorted(r.cost_by_route.items()):
        parts = ", ".join(f"{k} {v}" for k, v in sorted(_dict(used).items()))
        lines.append(f"- koszt, {route}: {parts or used}")
    if r.branch:
        lines.append(f"- gałąź: {r.branch}")
    return lines + [f"- {n}" for n in r.notes]


def spoken(r: Result) -> dict[str, str]:
    """The morning clause; nothing when nothing happened."""
    from blazend.i18n import msg, plural

    if r.outcome == APPLIED:
        n = max(1, r.done)
        return {lang: plural("workshop_applied", n, lang) for lang in ("pl", "en")}
    if r.outcome in (KEPT, ROLLED_BACK):
        return {lang: msg(f"learning.workshop_{r.outcome}", lang) for lang in ("pl", "en")}
    return {}


def _attach(state: Path, day: str, r: Result) -> None:
    reports.attach(day, "workshop", asdict(r), section(r), [spoken(r)], state)


def _config() -> WorkshopCfg:
    from blazend.config import load

    return WorkshopCfg.from_config(load("learning").get("nightly.workshop", {}))


def _read_report(state: Path, day: str) -> dict[str, Any]:
    try:
        path = reports.reports_dir(state) / f"{day}.json"
        return _dict(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {}


def nightly(state: Path, day: str, *, by_hand: bool = False) -> None:
    """The step after the scorecard. Best-effort. ``by_hand`` (a ``--force`` run during
    the day, 2026-12-26) is not "too late": its deadline is the next one."""
    try:
        cfg = _config()
        if cfg.enabled:
            card = scorecard.read_card(state, day)
            result = Workshop(state, cfg).night(
                day, _read_report(state, day), card, nightly=not by_hand)
            log.info("workshop: %s %s", result.outcome, result.note)
            _attach(state, day, result)
    except Exception:  # noqa: BLE001
        log.exception("workshop failed")


# -- command line --------------------------------------------------------------------


def _day_or_latest(state: Path, day: str | None) -> str:
    return day or str((reports.latest(state) or {}).get("day", ""))


def cli_dry_run(state: Path, day: str | None) -> int:
    """Print the task file of ``day`` (default: the last report); run nothing."""
    day = _day_or_latest(state, day)
    if not DAY.fullmatch(day) or not (report := _read_report(state, day)):
        print(f"no report for {day or 'any day'}", file=sys.stderr)
        return 2
    tasks = pick_tasks(report, scorecard.read_card(state, day), _config().max_tasks)
    print(json.dumps(tasks, ensure_ascii=False, indent=1))
    return 0


def cli_run(state: Path, day: str | None) -> int:
    """Just this stage, as configured. Exit 1 = failed or rolled back."""
    cfg = _config()
    if not cfg.enabled:
        print("the workshop is off (learning.yaml nightly.workshop.enabled)")
        return 0
    day = _day_or_latest(state, day)
    if not DAY.fullmatch(day) or not (report := _read_report(state, day)):
        print(f"no report for {day or 'any day'}", file=sys.stderr)
        return 2
    card = scorecard.read_card(state, day)
    result = Workshop(state, cfg).night(day, report, card, nightly=False)
    _attach(state, day, result)
    print("\n".join(section(result)))
    return 1 if result.outcome in (FAILED, ROLLED_BACK) else 0


def cli_rollback(state: Path, day: str, *, force: bool = False) -> int:
    if not DAY.fullmatch(day):
        print(f"not a day (YYYY-MM-DD): {day}", file=sys.stderr)
        return 2
    ok, note = Workshop(state, _config()).rollback(day, force=force)
    print(note)
    return 0 if ok else 1
