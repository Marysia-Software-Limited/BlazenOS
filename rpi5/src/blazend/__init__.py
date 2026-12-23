"""blazen_os Python sources.

Component layout:
    blazend.config         — shared YAML loader (used by every Python unit).
    blazend.events         — IPC envelope + topic constants (mirrors domains/blazend-ipc).
    blazend.ipc            — async Unix-socket client/server.
    blazend.domains.systems.adapters.rpi5.state          — /run/blazen/state.json writer.
    blazend.domains.systems.adapters.rpi5.orchestrator   — pipeline supervisor (Python unit).
    blazend.domains.voice_input.adapters.rpi5.asr            — speech recognition (Python unit).
    blazend.domains.ai_orchestrator.adapters.rpi5.brain          — LLM engine selector (Python unit).
    blazend.domains.systems.adapters.rpi5.bootstrap      — first-boot pairing (Python unit).

    blazend.llm_gate_host  — wiring of the llm_gate package (gateway, knowledge base,
                             router, backends, owner notices): blazen's config + dirs.

Each unit's entrypoint is `python -m blazend.<unit>`.
See docs/14-RUST-PYTHON-SPLIT.md for the language boundary.
"""

__version__ = "0.0.1"

# llm_gate (domains/llm-gate) reads blazen's configs and directories in every
# blazen process, exactly as the embedded copies did before 2026-12-23.
from blazend import llm_gate_host as _llm_gate_host  # noqa: E402

_llm_gate_host.install()
