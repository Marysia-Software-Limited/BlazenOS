"""Tier 1+ — a typed command through the real parts: HTTP door → spool →
orchestrator → `blazend-nlu --match` → dispatcher → back.

Skips when `blazend-nlu` isn't built (CI runs `make rust` first).
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import threading
import time
from pathlib import Path

import pytest
from test_pipeline_arbitration import _nlu_binary

from blazend.config import load as load_config
from blazend.domains.ai_orchestrator.adapters.rpi5.dispatch import IntentDispatcher, SettingsStore
from blazend.domains.ai_orchestrator.adapters.rpi5.tools import Tools
from blazend.domains.context.adapters.rpi5.memory import MemoryStore
from blazend.domains.systems.adapters.rpi5.orchestrator import text_commands
from blazend.domains.systems.adapters.rpi5.orchestrator.supervisor import Orchestrator
from blazend.domains.systems.adapters.rpi5.textdoor import DoorConfig
from blazend.domains.systems.adapters.rpi5.textdoor.__main__ import TextDoor


@pytest.mark.asyncio
async def test_typed_commands_end_to_end(tmp_path: Path, monkeypatch) -> None:
    nlu = _nlu_binary()
    if nlu is None:
        pytest.skip("blazend-nlu not built — run `make rust`")
    if "--match" not in subprocess.run(
            [str(nlu), "--help"], capture_output=True, text=True, check=False).stdout:
        pytest.skip("blazend-nlu was built before --match existed — run `make rust`")
    monkeypatch.setattr(text_commands, "_NLU", str(nlu))
    dispatcher = IntentDispatcher(
        load_config("intents/system").data, load_config("voice-policy").data,
        SettingsStore(tmp_path / "settings.json"), enabled_langs=("pl", "en"))
    memory = MemoryStore(tmp_path / "memory.json")
    dispatcher._tool_kit = Tools(memory=memory)
    orch = Orchestrator(peers=(), runtime_dir_=tmp_path, dispatcher=dispatcher)
    orch._enabled_langs = ("pl", "en")
    orch._audio_out_up = True
    door = TextDoor(DoorConfig.from_dict(
        {"enabled": True, "allow_from": ["127.0.0.1"], "timeout_s": 15}), "t" * 40,
        runtime=tmp_path)

    async def send(text: str, lang: str) -> dict:
        got: list = []
        t = threading.Thread(target=lambda: got.append(door.command(
            "127.0.0.1", "Bearer " + "t" * 40,
            json.dumps({"text": text, "lang": lang}).encode())))
        t.start()
        end = time.monotonic() + 20
        while t.is_alive() and time.monotonic() < end:
            orch._typed.poll(15)
            await asyncio.sleep(0.02)
        assert got and got[0][0] == 200, got
        return got[0][1]

    pl = await send("przypomnij mi jutro o siódmej o lekach", "pl")
    assert pl["intent"] == "add_reminder" and "jutro o 07:00: o lekach" in pl["reply"]
    en = await send("remind me tomorrow at eight about the tea", "en")
    assert en["intent"] == "add_reminder" and "tomorrow at 08:00: the tea" in en["reply"]
    assert en["lang"] == "en" and len(memory.pending()) == 2
    waiting = await send("zrestartuj system", "pl")
    assert waiting == {"reply": "Czekam na potwierdzenie w domu.", "intent": "reboot",
                       "handled": False, "lang": "pl"}
