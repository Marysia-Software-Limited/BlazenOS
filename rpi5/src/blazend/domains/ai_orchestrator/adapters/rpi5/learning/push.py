"""Push this node's learning material to the learning host (2026-12-21).

``python -m blazend.domains.ai_orchestrator.adapters.rpi5.learning.push`` —
run by ``blazend-learn-push.timer`` (01:30, before the host's 02:00 nightly
run). An appliance behind GSM/NAT (jessica-ts) can't be pulled from; it
reaches paul over Tailscale SSH (``beret@paul-ts``, the same path the
intercom uses), so it pushes:

  <state>/learning/{events.jsonl,clips/}  →  <to>:<remote_dir>/

with ``rsync`` (incremental — the link may be a metered GSM stick). The
host's nightly run learns from ``learning/remote-*/events.jsonl``
(``learning.yaml push``; empty ``to`` = off, the appliance default).
"""

from __future__ import annotations

import logging
import socket
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from blazend.domains.ai_orchestrator.adapters.rpi5.learning.reports import state_root

log = logging.getLogger("blazend.learn_push")

_SSH = "ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=30"


@dataclass(frozen=True)
class PushCfg:
    to: str = ""
    remote_dir: str = ""
    bwlimit_kbps: int = 0

    @classmethod
    def from_config(cls, d: dict[str, Any] | None, node: str | None = None) -> PushCfg:
        d = d or {}
        node = node or socket.gethostname().split(".")[0]
        remote = str(d.get("remote_dir", "") or "") or \
            f".local/share/blazen/learning/remote-{node}"
        return cls(to=str(d.get("to", "") or ""), remote_dir=remote,
                   bwlimit_kbps=int(d.get("bwlimit_kbps", 0) or 0))


def push_cmd(cfg: PushCfg, learn: Path) -> list[str]:
    cmd = ["rsync", "-a", "--partial", "--timeout=120", "-e", _SSH,
           "--rsync-path", f"mkdir -p {cfg.remote_dir} && rsync"]
    if cfg.bwlimit_kbps:
        cmd.append(f"--bwlimit={cfg.bwlimit_kbps}")
    srcs = [str(learn / n) for n in ("events.jsonl", "clips") if (learn / n).exists()]
    return [*cmd, *srcs, f"{cfg.to}:{cfg.remote_dir}/"]


def push(cfg: PushCfg, learn: Path, *, run: Callable[..., Any] = subprocess.run) -> int:
    if not cfg.to:
        log.info("learning push off (learning.yaml push.to)")
        return 0
    if not (learn / "events.jsonl").exists():
        log.info("nothing to push yet")
        return 0
    r = run(push_cmd(cfg, learn), capture_output=True, text=True, timeout=3600, check=False)
    if r.returncode != 0:
        # Offline / GSM down: not an error worth a failed unit — the timer
        # (Persistent=true) tries again; nothing is lost.
        log.warning("push to %s failed (%s): %s", cfg.to, r.returncode,
                    str(r.stderr).strip()[-300:])
        return 0
    log.info("learning pushed to %s:%s", cfg.to, cfg.remote_dir)
    return 0


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    from blazend.config import load

    cfg = PushCfg.from_config(load("learning").get("push", {}))
    return push(cfg, state_root() / "learning")


if __name__ == "__main__":
    sys.exit(main())
