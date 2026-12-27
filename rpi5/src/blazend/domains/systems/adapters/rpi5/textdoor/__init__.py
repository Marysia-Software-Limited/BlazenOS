"""The text-command door (2026-12-27, docs/04-VOICE-PIPELINE.md "Typed commands").

``blazend-textdoor`` takes one typed sentence over HTTP, hands it to the
orchestrator through a spool in the runtime directory and returns the answer.
This module is what both sides share: the settings and the spool.

``<runtime>/text-in/<id>.json``   ``{id, text, lang, ts}``          door → orchestrator
``<runtime>/text-out/<id>.json``  ``{reply, intent, handled, lang}``  orchestrator → door

Whoever deletes a request owns it: the orchestrator deletes it to run it, the
door deletes it to withdraw it. So a sentence whose sender was told "not now"
never runs later.
"""

from __future__ import annotations

import ipaddress
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from blazend.config import load

Network = ipaddress.IPv4Network | ipaddress.IPv6Network


@dataclass(frozen=True)
class DoorConfig:
    enabled: bool
    listen: tuple[str, ...]
    port: int
    allow_from: tuple[Network, ...]
    max_chars: int
    timeout_s: float
    max_per_minute: int

    @classmethod
    def from_dict(cls, cfg: Mapping[str, Any]) -> DoorConfig:
        """Raises ValueError on a network that is none: a typo must not open or
        silently close the door."""
        return cls(
            enabled=cfg.get("enabled") is True,
            listen=tuple(str(a) for a in cfg.get("listen") or ["127.0.0.1"]),
            port=int(cfg.get("port", 18110)),
            allow_from=tuple(ipaddress.ip_network(str(n)) for n in cfg.get("allow_from") or []),
            max_chars=int(cfg.get("max_chars", 500)),
            timeout_s=float(cfg.get("timeout_s", 45)),
            max_per_minute=int((cfg.get("rate") or {}).get("max_per_minute", 20)),
        )

    @classmethod
    def load(cls) -> DoorConfig:
        return cls.from_dict(load("textdoor").data)

    def allows(self, address: str) -> bool:
        try:
            ip = ipaddress.ip_address(address.split("%")[0])
        except ValueError:
            return False
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        return any(ip in net for net in self.allow_from)


def inbox(runtime: Path) -> Path:
    return _spool(runtime / "text-in")


def outbox(runtime: Path) -> Path:
    return _spool(runtime / "text-out")


def _spool(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def put(spool: Path, name: str, item: Mapping[str, Any]) -> Path:
    """Write ``<name>.json`` so that no reader sees half of it, readable by the
    service user only."""
    tmp = spool / f"{name}.json.tmp"  # not a dotfile: pathlib's *.json matches those
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(item, f, ensure_ascii=False)
    return tmp.rename(spool / f"{name}.json")


def take(path: Path) -> bool:
    """Delete a spool file; False when the other side was faster."""
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


__all__ = ["DoorConfig", "inbox", "outbox", "put", "take"]
