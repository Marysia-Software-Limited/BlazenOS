"""System-state snapshots for the RAG ``system`` source (hourly, 2026-12-22).

Writes short, redacted Markdown files under ``<rag>/system/`` so Jessica (and
any client) can answer "co się dzieje z paulem?" from facts: failed units,
the Jessica units, journal error summary, k3s pods, disks, GPUs and the latest
reports of the night jobs. Every command is best-effort with a timeout; a
missing tool just leaves its section out.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from collections import Counter
from datetime import datetime
from pathlib import Path

from blazend.domains.knowledge.core.secrets import redact

_TS = re.compile(r"^\S+\s+\S+\s+\S+\s+")  # "Dec 22 10:00:01 host" prefix → dropped
_NUM = re.compile(r"\b\d+\b")


def _run(cmd: list[str], timeout: float = 20.0) -> str:
    exe = shutil.which(cmd[0])
    if not exe:
        return ""
    try:
        out = subprocess.run([exe, *cmd[1:]], capture_output=True, text=True,  # noqa: S603
                             timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return (out.stdout or "").strip()


def _section(title: str, body: str, limit: int = 6000) -> str:
    body = body.strip()
    if not body:
        return ""
    if len(body) > limit:
        body = body[:limit] + "\n…"
    return f"## {title}\n\n```\n{body}\n```\n"


def journal_summary(text: str, top: int = 40) -> str:
    """Journal lines → unique messages (numbers masked) with counts."""
    c: Counter[str] = Counter()
    for ln in text.splitlines():
        msg = _TS.sub("", ln).strip()
        if msg:
            c[_NUM.sub("N", msg)[:200]] += 1
    return "\n".join(f"{n:5d}× {m}" for m, n in c.most_common(top))


def _latest(dirs: list[Path], pattern: str, limit: int = 4000) -> str:
    files: list[Path] = []
    for d in dirs:
        if d.is_dir():
            files.extend(d.glob(pattern))
    if not files:
        return ""
    newest = max(files, key=lambda p: p.stat().st_mtime)
    try:
        return f"{newest}\n\n" + newest.read_text(encoding="utf-8", errors="replace")[:limit]
    except OSError:
        return ""


def _private_dir(d: Path) -> bool:
    """Jessica's own learning output — never part of a shareable snapshot."""
    parts = d.expanduser().resolve().parts
    return "blazen" in parts and "learning" in parts


def collect(out_dir: Path, *, now: datetime | None = None,
            report_dirs: list[Path] | None = None) -> list[Path]:
    """Write the snapshot files; returns what was written."""
    now = now or datetime.now()
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y-%m-%d %H:%M")
    docs: dict[str, str] = {}

    units = "\n".join(filter(None, [
        _section("Nieudane usługi systemowe (systemctl --failed)",
                 _run(["systemctl", "--failed", "--no-legend", "--plain"]) or "brak"),
        _section("Nieudane usługi użytkownika (systemctl --user --failed)",
                 _run(["systemctl", "--user", "--failed", "--no-legend", "--plain"]) or "brak"),
        _section("Usługi Jessiki (blazend*)", _run(
            ["systemctl", "--user", "list-units", "blazend*", "jessica*", "--all",
             "--no-legend", "--plain"])),
        _section("Timery", _run(["systemctl", "list-timers", "--all", "--no-legend"])),
    ]))
    docs["services.md"] = units

    jr = _run(["journalctl", "-p", "err", "--since", "-24h", "--no-pager", "-o", "short",
               "-q"], timeout=40)
    jr_user = _run(["journalctl", "--user", "-p", "warning", "--since", "-24h",
                    "--no-pager", "-o", "short", "-q"], timeout=40)
    docs["journal.md"] = "\n".join(filter(None, [
        _section("Błędy systemu z ostatnich 24 h (zliczone)", journal_summary(jr)),
        _section("Ostrzeżenia usług użytkownika z ostatnich 24 h (zliczone)",
                 journal_summary(jr_user)),
    ]))

    docs["hardware.md"] = "\n".join(filter(None, [
        _section("Dyski (df -h)", _run(["df", "-h", "-x", "tmpfs", "-x", "devtmpfs",
                                        "-x", "efivarfs"])),
        _section("Pamięć (free -h)", _run(["free", "-h"])),
        _section("GPU NVIDIA (nvidia-smi)", _run(
            ["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total,"
             "temperature.gpu", "--format=csv"])),
        _section("Obciążenie (uptime)", _run(["uptime"])),
        _section("Kernel", _run(["uname", "-r"])),
    ]))

    docs["k3s.md"] = _section("Pody k3s (kubectl get pods -A)",
                              _run(["kubectl", "get", "pods", "-A", "-o", "wide"]))

    # Jessica's learning reports are NOT here: they hold the digest of heard
    # speech and belong to the private `jessica` source.
    rdirs = [d for d in (report_dirs or []) if not _private_dir(d)]
    docs["reports.md"] = "\n".join(filter(None, [
        *(_section(f"Ostatni raport: {d.name}", _latest([d], "*.md")) for d in rdirs),
        _section("Ostatni raport sys-sentinel",
                 _latest([Path("/var/log/sys-sentinel"), Path("/var/lib/sys-sentinel")],
                         "*report*")),
    ]))

    written: list[Path] = []
    for name, body in docs.items():
        if not body.strip():
            continue
        p = out_dir / name
        p.write_text(f"# Stan paula — {name[:-3]} ({stamp})\n\n" + redact(body),
                     encoding="utf-8")
        written.append(p)
    return written


__all__ = ["collect", "journal_summary"]
