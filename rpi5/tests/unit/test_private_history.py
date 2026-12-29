"""Private turns stay home in the NEXT turn too (security review, 2026-12-24).

A turn answered from the owner's own material (notes, voice memos, a private
knowledge-base passage) is part of the conversation history of the turn after
it. Local models get the whole history; a cloud model never gets that turn, and
neither does the nightly Claude batch. All data here is synthetic.
"""

from __future__ import annotations

import inspect
import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from llm_gate.knowledge.knowledge import KnowledgeContext
from llm_gate.knowledge.store import Hit
from llm_gate.llm.localllm import LlmError
from llm_gate.routing.cloud_budget import CloudBudget
from llm_gate.routing.model_router import ModelRouter

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.command_index import (
    CommandRag,
    HybridCfg,
    IntentMatcher,
)
from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.engine import Assistant, Reply
from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.gemini import GeminiClient
from blazend.domains.ai_orchestrator.adapters.rpi5.brain.__main__ import log_conversation
from blazend.domains.ai_orchestrator.adapters.rpi5.learning import day_review as dr
from blazend.domains.ai_orchestrator.adapters.rpi5.learning.self_improve import (
    ReviewItem,
    ReviewResult,
)
from blazend.domains.context.adapters.rpi5.memory import MemoryStore

REPO = Path(__file__).resolve().parents[3]
INTENTS = yaml.safe_load(
    (REPO / "configs" / "intents" / "system.yaml").read_text(encoding="utf-8")
)["intents"]
SEED = yaml.safe_load((REPO / "configs" / "command-examples.yaml").read_text(encoding="utf-8"))
NOW = datetime(2026, 12, 24, 12, 0)

# The words that must never leave: question, answer, note, passage, file name.
SECRETS = ("furtk", "4711", "skrytk", "sejf")
PRIVATE_Q = "sprawdź dlaczego furtka ma skrytkę"
PRIVATE_A = "Bo kod do furtki to 4711."

# Words only ever heard in the room (owner's voice), never typed or answered.
HEARD = ("garaż", "9931", "notariusz", "spadk")


def _heard(text: str, minute: int) -> dict[str, Any]:
    """One heard segment in the owner's voice."""
    return {
        "ts": f"2026-12-24T10:{minute:02d}:00+00:00",
        "text": text,
        "speaker_sim": 0.9,
        "dur": 2.0,
    }


SEGMENTS = [
    _heard("Dżesika, kod do garażu to 9931", 0),
    _heard("jutro jadę do notariusza w sprawie spadku", 5),
]


class _Model:
    """A backend that records everything it is sent."""

    def __init__(self, *answers: str | None) -> None:
        self.answers = list(answers)
        self.available = True
        self.calls: list[tuple[str, str, list[tuple[str, str]]]] = []

    def chat(self, user: str, *, system: str | None = None, history: Any = None) -> str:
        self.calls.append((user, system or "", list(history or [])))
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if a is None:
            raise LlmError("down")
        return a

    def chat_stream(self, user: str, **kw: Any) -> Any:
        yield self.chat(user, **kw)

    @property
    def seen(self) -> str:
        return json.dumps(self.calls, ensure_ascii=False).lower()


class _Embedder:
    """Notes about the gate match questions about the gate, nothing else."""

    available, name = True, "fake"

    def embed(self, texts: list[str], *, kind: str = "passage") -> list[list[float]]:  # noqa: ARG002
        return [[1.0, 0.0] if "furtk" in t.lower() else [0.0, 1.0] for t in texts]


class _Knowledge:
    """A passage for questions about the gate; private ranks first or second."""

    def __init__(self, *private: bool) -> None:
        self.private = private

    def context_for(self, text: str, *, header: str = "") -> KnowledgeContext:  # noqa: ARG002
        if "furtk" not in text.lower():
            return KnowledgeContext()
        hits = [
            Hit(
                i,
                "s",
                f"/x/{'sejf' if p else 'dev'}.md",
                1,
                2,
                "t",
                "skrytka 4711" if p else "dokumentacja",
                p,
            )
            for i, p in enumerate(self.private)
        ]
        return KnowledgeContext(
            local=" ".join(h.text for h in hits),
            cloud=" ".join(h.text for h in hits if not h.private),
            local_only=hits[0].private,
            hits=hits,
        )


def _assert_clean(model: _Model) -> None:
    for s in SECRETS:
        assert s not in model.seen


def _engine(
    tmp_path: Path,
    cloud: _Model,
    local: _Model,
    *,
    chain: tuple[str, ...] = ("claude", "bocian-s"),
    **kw: Any,
) -> Assistant:
    router = ModelRouter(
        {"routing": {"tasks": {"command": ["bocian-s"], "open_qa": list(chain)}}},
        backends={"claude": cloud, "bocian-s": local},
    )
    return Assistant(
        memory=MemoryStore(tmp_path / "m.json"),
        router=router,
        always_awake=True,
        gemini=kw.pop("gemini", GeminiClient(api_key="")),
        **kw,
    )


def _with_note(a: Assistant) -> Assistant:
    a.memory.add_note("kod do furtki to 4711", now=NOW)
    a._backfill_embeddings()
    return a


def _next(a: Assistant, text: str, minutes: int = 1) -> Reply:
    return a.route(text, now=NOW + timedelta(minutes=minutes))


# -- each way private material enters a turn ------------------------------------------


@pytest.mark.parametrize("private", [(True,), (True, False)])
def test_turn_from_a_private_passage_is_withheld_from_the_next_cloud_call(tmp_path, private):
    cloud, local = _Model("Bo rozprasza światło."), _Model(PRIVATE_A)
    a = _engine(tmp_path, cloud, local, knowledge=_Knowledge(*private))
    assert a.route(PRIVATE_Q, now=NOW).data["engine"] == "bocian-s"
    assert _next(a, "dlaczego niebo jest niebieskie").data["engine"] == "claude"
    _assert_clean(cloud)


def test_private_passage_ranked_second_counts_when_a_local_model_answers(tmp_path):
    # Shareable first → the cloud may be asked (without the private one). It is
    # down, so the local model answers, and that one did read the private one.
    cloud, local = _Model(None, "Bo rozprasza światło."), _Model(PRIVATE_A)
    a = _engine(tmp_path, cloud, local, knowledge=_Knowledge(False, True))
    assert a.route(PRIVATE_Q, now=NOW).data["engine"] == "bocian-s"
    cloud.calls.clear()  # the question itself was a plain one: only turn 2 counts
    assert _next(a, "dlaczego niebo jest niebieskie").data["engine"] == "claude"
    _assert_clean(cloud)


@pytest.mark.parametrize("voice", [False, True])
def test_turn_from_notes_or_voice_memos_is_withheld(tmp_path, voice):
    cloud, local = _Model("Bo rozprasza światło."), _Model(PRIVATE_A)
    a = _engine(tmp_path, cloud, local, embedder=_Embedder())
    if voice:
        a.memory.add_voice_note("/x/a.wav", now=NOW, transcript="kod do furtki to 4711")
    else:
        a.memory.add_note("kod do furtki to 4711", now=NOW)
    # COMMAND task → local chain, with the memory block in its prompt.
    a.route("sprawdź kod furtki", now=NOW)
    assert "4711" in local.calls[0][1]
    assert _next(a, "dlaczego niebo jest niebieskie").data["engine"] == "claude"
    _assert_clean(cloud)


def test_answer_built_on_a_private_turn_is_private_too(tmp_path):
    cloud, local = _Model("Bo rozprasza światło."), _Model(PRIVATE_A, "Czyli 4711, mówiłam.")
    a = _with_note(_engine(tmp_path, cloud, local, embedder=_Embedder()))
    a.route("sprawdź kod furtki", now=NOW)
    _next(a, "powtórz proszę")  # no note matches; the history alone feeds it
    assert "4711" not in local.calls[1][1] and "4711" in str(local.calls[1][2])
    assert _next(a, "dlaczego niebo jest niebieskie", 2).data["engine"] == "claude"
    _assert_clean(cloud)


def test_streamed_private_turn_is_withheld(tmp_path):
    cloud, local = _Model("Bo rozprasza światło."), _Model(PRIVATE_A)
    a = _with_note(_engine(tmp_path, cloud, local, embedder=_Embedder()))
    said: list[str] = []
    a.route("sprawdź kod furtki", now=NOW, on_sentence=lambda t, _l: said.append(t))
    a.route("dlaczego niebo jest niebieskie", now=NOW, on_sentence=lambda t, _l: said.append(t))
    assert len(said) == 2 and cloud.calls
    _assert_clean(cloud)


def test_memory_commands_never_enter_the_history(tmp_path):
    cloud, local = _Model("Bo rozprasza światło."), _Model("ok")
    a = _engine(tmp_path, cloud, local)
    for said in (
        "zapamiętaj że kod do furtki to 4711",
        "co pamiętasz",
        "przypomnij mi za 5 minut sprawdzić sejf",
        "jakie mam przypomnienia",
    ):
        assert a.route(said, now=NOW).private
    _next(a, "sprawdź dlaczego niebo jest niebieskie")
    assert cloud.calls
    _assert_clean(cloud)


# -- what must keep working -----------------------------------------------------------


def test_local_model_gets_the_full_history_and_cloud_the_plain_turns(tmp_path):
    cloud, local = _Model("Bo rozprasza światło."), _Model(PRIVATE_A, "Lokalnie.")
    a = _with_note(_engine(tmp_path, cloud, local, embedder=_Embedder()))
    _next(a, "sprawdź dlaczego niebo jest niebieskie", 0)
    _next(a, "kod furtki", 1)
    _next(a, "dlaczego trawa jest zielona", 2)
    plain = ("dlaczego niebo jest niebieskie", "Bo rozprasza światło.")
    assert cloud.calls[-1][2] == [plain]
    _assert_clean(cloud)
    _next(a, "powtórz proszę", 3)
    assert local.calls[-1][2] == [
        plain,
        ("kod furtki", PRIVATE_A),
        ("dlaczego trawa jest zielona", "Bo rozprasza światło."),
    ]


def test_owner_opt_in_share_with_cloud_keeps_the_thread(tmp_path):
    cloud, local = _Model("Bo rozprasza światło."), _Model(PRIVATE_A)
    a = _with_note(
        _engine(tmp_path, cloud, local, embedder=_Embedder(), notes_share_with_cloud=True)
    )
    a.route("sprawdź kod furtki", now=NOW)
    _next(a, "dlaczego niebo jest niebieskie")
    assert ("kod furtki", PRIVATE_A) in cloud.calls[0][2]


# -- the hybrid path (paul) and the chains without a router ---------------------------


class _Rag(CommandRag):
    def __init__(self) -> None:  # the index itself plays no part here
        self.examples, self.matcher = {}, IntentMatcher([])
        self.cfg = HybridCfg(enabled=True)

    def decide(self, text: str) -> Any:  # noqa: ARG002
        return SimpleNamespace(kind="llm", candidates=(), intent="", score=0.0)


def test_hybrid_turn_from_private_material_is_withheld(tmp_path):
    cloud, local = _Model("Bo rozprasza światło."), _Model("Decyzja.", PRIVATE_A, "Decyzja.")
    a = _engine(tmp_path, cloud, local, knowledge=_Knowledge(True))
    a.commands, a.router.chat_task = _Rag(), "open_qa"
    r = a.route("opowiedz o furtkach", now=NOW)
    assert r.text == PRIVATE_A and r.private and cloud.calls == []
    # An open thread goes through _chat; _hybrid itself must hold the rule too.
    assert a._hybrid("opowiedz o gwiazdach", "pl").data["engine"] == "claude"
    assert _next(a, "dlaczego niebo jest niebieskie").data["engine"] == "claude"
    _assert_clean(cloud)


def test_hybrid_decided_reply_is_private_when_no_local_model_reads_the_passage(tmp_path):
    cloud, local = _Model("Bo rozprasza światło."), _Model("Nie wiem.", None)
    a = _engine(tmp_path, cloud, local, knowledge=_Knowledge(True))
    a.commands, a.router.chat_task = _Rag(), "open_qa"
    r = a.route("opowiedz o furtkach", now=NOW)
    assert r.text == "Nie wiem." and r.private  # the question alone is private
    assert _next(a, "dlaczego niebo jest niebieskie").data["engine"] == "claude"
    _assert_clean(cloud)


def test_hybrid_command_chain_with_a_cloud_backend_gets_no_notes(tmp_path):
    cloud, local = _Model("Nie wiem."), _Model("ok")
    a = _with_note(_engine(tmp_path, cloud, local, embedder=_Embedder()))
    a.commands = _Rag()
    a.router._tasks["command"] = ["claude", "bocian-s"]
    a.route("coś o furtkach", now=NOW)
    assert cloud.calls and "4711" not in cloud.seen


def test_gemini_fallback_gets_neither_private_history_nor_a_private_question(tmp_path):
    gemini, local = _Model("Z chmury."), _Model(PRIVATE_A, None)
    a = _engine(tmp_path, _Model(None), local, gemini=gemini, knowledge=_Knowledge(True))
    a.route(PRIVATE_Q, now=NOW)
    # Local down + best passage private → an honest refusal, no cloud.
    r = _next(a, PRIVATE_Q)
    assert r.data.get("needs_key") and "prywat" in r.text.lower() and gemini.calls == []
    assert _next(a, "dlaczego niebo jest niebieskie", 2).data["engine"] == "gemini"
    _assert_clean(gemini)


def test_openai_fallback_without_a_router_gets_no_private_history(tmp_path):
    openai, local = _Model("Z chmury."), _Model(PRIVATE_A, None)
    a = _with_note(
        Assistant(
            memory=MemoryStore(tmp_path / "m.json"),
            llm=local,
            openai=openai,
            gemini=GeminiClient(api_key=""),
            embedder=_Embedder(),
            always_awake=True,
        )
    )
    a.route("sprawdź kod furtki", now=NOW)
    assert _next(a, "dlaczego niebo jest niebieskie").data["engine"] == "openai"
    _assert_clean(openai)


# -- the nightly Claude batch ---------------------------------------------------------


def _nightly_prompt(
    tmp_path: Path,
    learn: Path,
    verdicts: list[ReviewResult],
    remote: dict[str, list[dict[str, Any]]] | None = None,
    transcripts: list[dict[str, Any]] | None = None,
    whole: bool = False,
    local_chat: Any = None,
) -> str:
    sent: list[str] = []

    class _Claude(dr.ClaudeBatch):
        def available(self) -> bool:
            return True

        def run(self, prompt: str, max_tokens: int, stop: Any = None) -> Any:  # noqa: ARG002
            sent.append(prompt)
            return None, "ok"

    b = CloudBudget(path=tmp_path / "spend.jsonl", clock=lambda: NOW)
    dr.review_day(
        learn=learn,
        day="2026-12-24",
        since=None,
        remote=remote or {},
        transcripts=transcripts or [],
        verdicts=verdicts,
        report={},
        ccfg=dr.ClaudeCfg(enabled=True),
        owner_sim=0.45,
        allowed=set(),
        deps=dr.DayReviewDeps(
            seed=SEED,
            matcher=IntentMatcher(INTENTS),
            local_chat=local_chat,
            budget=b,
            claude=_Claude(dr.ClaudeCfg(enabled=True), b),
        ),
    )
    if whole:
        return sent[0].lower()
    return sent[0].split("## Historia dnia")[1].lower()


def test_private_turns_do_not_reach_the_nightly_claude_batch(tmp_path):
    cloud, local = _Model("Bo rozprasza światło."), _Model(PRIVATE_A)
    a = _with_note(_engine(tmp_path, cloud, local, embedder=_Embedder()))
    for said in ("sprawdź kod furtki", "co pamiętasz", "dlaczego niebo jest niebieskie"):
        log_conversation(said, a.route(said, now=NOW), {}, root=tmp_path, now=NOW)
    learn = tmp_path / "learning"
    rows = [
        json.loads(x)
        for x in next((learn / "conversations").glob("*.jsonl"))
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert [r["private"] for r in rows] == [True, True, False]
    prompt = _nightly_prompt(tmp_path, learn, [])
    assert "rozprasza" in prompt
    assert not [s for s in SECRETS if s in prompt]


def test_notes_dictated_as_commands_do_not_reach_the_nightly_batch(tmp_path):
    learn = tmp_path / "learning"
    learn.mkdir()
    ts = "2026-12-24T10:00:00+00:00"
    rows = [
        {
            "ts": ts,
            "outcome": "executed",
            "intent": "remember_note",
            "text": "Dżesika, zapamiętaj że sejf to 4711",
        },
        {
            "ts": ts,
            "outcome": "denied",
            "intent": "add_reminder",
            "text": "przypomnij mi jutro o skrytce",
        },
        # missed by the triggers; the local review saw a note in it
        {"ts": ts, "outcome": "not_understood", "text": "Dżesika, zapamietywaj furtka 4711"},
        {"ts": ts, "outcome": "executed", "intent": "radio_play", "text": "włącz Trójkę"},
    ]
    (learn / "events.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    verdicts = [
        ReviewResult(
            ReviewItem("zapamietywaj furtka 4711", "not_understood"),
            "accepted",
            "remember_note",
            "zapamiętaj furtka 4711",
        ),
        ReviewResult(
            ReviewItem("daj jazz", "not_understood"), "accepted", "music_play", "zagraj jazz"
        ),
    ]
    prompt = _nightly_prompt(tmp_path, learn, verdicts, {"jessica-ts": [rows[0]]})
    assert "trójkę" in prompt and "zagraj jazz" in prompt
    assert not [s for s in SECRETS if s in prompt]


def test_heard_segments_alone_do_not_reach_the_nightly_batch(tmp_path):
    learn = tmp_path / "learning"
    learn.mkdir()
    prompt = _nightly_prompt(tmp_path, learn, [], transcripts=SEGMENTS, whole=True)
    assert not [w for w in HEARD if w in prompt]


def test_a_chat_turn_reaches_the_nightly_batch_and_the_heard_segments_do_not(tmp_path):
    cloud, local = _Model("Bo rozprasza światło."), _Model(PRIVATE_A)
    a = _with_note(_engine(tmp_path, cloud, local, embedder=_Embedder()))
    # An explicit query command opens the conversation; a bare question with no
    # history before it is a learning-loop candidate, not a chat turn.
    said = "zapytaj dlaczego niebo jest niebieskie"
    log_conversation(said, a.route(said, now=NOW), {}, root=tmp_path, now=NOW)
    prompt = _nightly_prompt(tmp_path, tmp_path / "learning", [], transcripts=SEGMENTS, whole=True)
    assert "rozprasza" in prompt
    assert not [w for w in HEARD if w in prompt]


def test_the_history_for_the_batch_is_read_without_heard_transcripts():
    assert list(inspect.signature(dr.load_history).parameters) == ["learn", "since", "remote"]


HONEST = "zakupy"


def _quoting_chat(user: str, system: str) -> str:  # noqa: ARG001
    """A local model that quotes: every heard sentence word for word in each list it is
    asked for, and one short topic in its own words."""
    said = [s["text"] for s in SEGMENTS]
    if "niespelnione" in system:
        return json.dumps({"niespelnione": said}, ensure_ascii=False)
    return json.dumps(
        {"tematy": [*said, HONEST], "propozycje": said}, ensure_ascii=False
    )


def _runs(text: str, n: int = 3) -> list[str]:
    """Every run of ``n`` consecutive words of ``text``, lower case, joined by one space."""
    w = [x.lower() for x in re.findall(r"\w+", text)]
    return [" ".join(w[i : i + n]) for i in range(len(w) - n + 1)]


def test_a_local_model_that_quotes_puts_no_heard_wording_into_the_nightly_batch(tmp_path):
    learn = tmp_path / "learning"
    learn.mkdir()
    prompt = _nightly_prompt(
        tmp_path, learn, [], transcripts=SEGMENTS, whole=True, local_chat=_quoting_chat
    )
    words = " ".join(x.lower() for x in re.findall(r"\w+", prompt))
    found = [run for s in SEGMENTS for run in _runs(s["text"]) if run in words]
    assert found == []
    assert HONEST in prompt


def _short_quotes(*quotes: str) -> Any:
    """A local model that puts these short quotes of heard speech into its topics and its
    proposals, each inside a sentence of its own words."""

    def chat(user: str, system: str) -> str:  # noqa: ARG001
        if "niespelnione" in system:
            return json.dumps({"niespelnione": []})
        return json.dumps(
            {
                "tematy": [*(f"rozmowa: {q}" for q in quotes), HONEST],
                "propozycje": [f"pomoc gdy mowa: {q}" for q in quotes],
            },
            ensure_ascii=False,
        )

    return chat


@pytest.mark.parametrize(
    "quote",
    ["do notariusza w sprawie", "garażu to 9931"],
    ids=["four words", "three words ending in a heard number"],
)
def test_a_short_quote_of_heard_speech_does_not_reach_the_nightly_batch(tmp_path, quote):
    learn = tmp_path / "learning"
    learn.mkdir()
    prompt = _nightly_prompt(
        tmp_path, learn, [], transcripts=SEGMENTS, whole=True, local_chat=_short_quotes(quote)
    )
    words = " ".join(x.lower() for x in re.findall(r"\w+", prompt))
    assert " ".join(x.lower() for x in re.findall(r"\w+", quote)) not in words
    assert HONEST in prompt


def _unmet_quotes(entry: str) -> Any:
    """A local model that names this entry as a request that was not met, and one topic in
    its own words."""

    def chat(user: str, system: str) -> str:  # noqa: ARG001
        if "niespelnione" in system:
            return json.dumps({"niespelnione": [entry]}, ensure_ascii=False)
        return json.dumps({"tematy": [HONEST], "propozycje": []}, ensure_ascii=False)

    return chat


@pytest.mark.parametrize(
    ("entry", "heard"),
    [
        ("prośba: kod do garażu to", "kod do garażu to"),
        ("prośba: garażu to 9931", "garażu to 9931"),
        ("prośba: garażu, to: 9931", "9931"),
    ],
    ids=["four words", "three words ending in a heard number", "split by punctuation"],
)
def test_a_short_quote_in_the_unmet_requests_does_not_reach_the_nightly_batch(
    tmp_path, entry, heard
):
    learn = tmp_path / "learning"
    learn.mkdir()
    prompt = _nightly_prompt(
        tmp_path, learn, [], transcripts=SEGMENTS, whole=True, local_chat=_unmet_quotes(entry)
    )
    words = " ".join(x.lower() for x in re.findall(r"\w+", prompt))
    assert " ".join(x.lower() for x in re.findall(r"\w+", heard)) not in words
    assert HONEST in prompt


def test_conversation_rows_from_before_the_flag_count_as_private(tmp_path):
    conv = tmp_path / "learning" / "conversations"
    conv.mkdir(parents=True)
    old = [
        {
            "ts": "2026-12-24T10:00:00",
            "text": "kod furtki",
            "reply": PRIVATE_A,
            "engine": "bocian-s",
        },
        {"ts": "2026-12-24T10:01:00", "text": "niebo", "reply": "Rayleigh.", "engine": "claude"},
    ]
    (conv / "2026-12-24.jsonl").write_text("".join(json.dumps(r) + "\n" for r in old))
    prompt = _nightly_prompt(tmp_path, tmp_path / "learning", [])
    assert "rayleigh" in prompt and not [s for s in SECRETS if s in prompt]
