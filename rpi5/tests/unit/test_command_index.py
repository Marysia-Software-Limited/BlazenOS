"""Tier 0 — commands as vectors + hybrid recognition (2026-12-21): the index,
the direct/LLM/chat policy, the Python mirror of the Rust regex router and
the engine path (a miss becomes a command or a conversation, never just
"not understood")."""

from __future__ import annotations

import json
import zlib
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest
import yaml

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.command_index import (
    CommandIndex,
    CommandRag,
    Hit,
    HybridCfg,
    IntentMatcher,
    claims_unrun_action,
    decide,
    llm_system_prompt,
    load_examples,
    parse_llm_command,
)

REPO = Path(__file__).resolve().parents[3]
INTENTS = yaml.safe_load((REPO / "configs" / "intents" / "system.yaml").read_text(
    encoding="utf-8"))["intents"]
SEED = yaml.safe_load((REPO / "configs" / "command-examples.yaml").read_text(
    encoding="utf-8"))


class _BowEmbedder:
    """Deterministic bag-of-words stand-in for e5 (hashing trick)."""

    def embed(self, texts, *, kind="passage"):  # noqa: ANN001, ARG002
        out = []
        for t in texts:
            v = np.zeros(256)
            for w in t.lower().replace(",", " ").split():
                # crc32, not hash(): str hashes are salted per process, so
                # collisions (and the candidate list) changed run to run.
                v[zlib.crc32(w.encode()) % 255] += 1.0
            v[255] += 0.1  # never all-zero
            out.append(v.tolist())
        return out


CFG = HybridCfg(enabled=True, accept=0.9, margin=0.05, consider=0.3, top_k=5)


# -- seed asset ----------------------------------------------------------------


def test_seed_names_only_existing_intents():
    names = {i["name"] for i in INTENTS}
    assert set(SEED["intents"]) <= names


def test_seed_never_reaches_system_or_destructive_intents():
    banned = {"reboot", "shutdown", "enable_ssh", "disable_ssh", "cloud_kill_switch",
              "cloud_re_enable", "call_peer", "call_accept", "call_reject",
              "apply_change", "cancel_change", "switch_voice", "memory_delete_last",
              "reminder_delete"}
    assert not banned & set(SEED["intents"])
    assert not any(n.startswith(("fabric_", "facebook_", "email_", "gemini_"))
                   for n in SEED["intents"])


def test_seed_keeps_pl_and_en_examples():
    for name, langs in SEED["intents"].items():
        assert langs.get("pl") and langs.get("en"), name


def test_regex_examples_route_to_their_own_intent_or_are_paraphrases():
    """Every seed sentence the regexes DO match must map to its own intent —
    a sentence matched elsewhere would teach the index a wrong label."""
    m = IntentMatcher(INTENTS)
    wrong = []
    for name, langs in SEED["intents"].items():
        for lang, sentences in langs.items():
            for s in sentences:
                hit = m.match(s, lang)
                if hit is not None and hit[0] != name:
                    wrong.append((s, name, hit[0]))
    assert wrong == []


# -- index + policy -----------------------------------------------------------


def test_learned_examples_join_only_allowed_intents(tmp_path):
    learned = tmp_path / "l.jsonl"
    learned.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in [
        {"intent": "radio_play", "text": "weź puść tę trójkę"},
        {"intent": "reboot", "text": "zrestartuj się"},  # never by meaning
    ]), encoding="utf-8")
    pairs = load_examples(SEED, learned)
    assert ("radio_play", "weź puść tę trójkę") in pairs
    assert all(i != "reboot" for i, _ in pairs)


def test_search_returns_best_example_per_intent(tmp_path):
    idx = CommandIndex.build([("what_time", "która godzina"),
                              ("what_time", "ile jest godzin"),
                              ("news_brief", "jakie wieści")], _BowEmbedder())
    idx.save(tmp_path / "ci")
    idx = CommandIndex.load(tmp_path / "ci", _BowEmbedder())
    hits = idx.search("która godzina", 5)
    assert [h.intent for h in hits] == ["what_time", "news_brief"]
    assert hits[0].example == "która godzina" and hits[0].score > 0.99


def test_decide_direct_llm_chat():
    params = {"radio_play"}
    clear = [Hit("what_time", 0.97, "x"), Hit("what_date", 0.80, "y")]
    close = [Hit("what_time", 0.95, "x"), Hit("what_date", 0.93, "y")]
    with_params = [Hit("radio_play", 0.99, "x"), Hit("radio_stop", 0.5, "y")]
    far = [Hit("what_time", 0.2, "x")]
    assert decide(clear, CFG, params).kind == "direct"
    assert decide(close, CFG, params).kind == "llm"         # no clear winner
    assert decide(with_params, CFG, params).kind == "llm"   # needs its parameters
    assert decide(far, CFG, params).kind == "chat"
    assert decide([], CFG, params).kind == "chat"


def test_param_intents_come_from_named_groups():
    m = IntentMatcher(INTENTS)
    assert {"radio_play", "volume_set", "weather_query"} <= m.param_intents
    assert "what_time" not in m.param_intents


def test_matcher_extracts_params_like_the_rust_router():
    m = IntentMatcher(INTENTS)
    assert m.match("ustaw głośność na 40 procent") == ("volume_set", {"value": "40"})
    name, params = m.match("włącz trójkę")  # type: ignore[misc]
    assert name == "radio_play" and params.get("query", "").lower().startswith("tr")


@pytest.mark.parametrize(("answer", "command"), [
    ("POLECENIE: włącz trójkę", "włącz trójkę"),
    ("Polecenie: „puść radio Kraków”.", "puść radio Kraków”."),
    ("Jasne, chętnie porozmawiam.", None),
    ("", None),
    ("POLECENIE: co teraz gra<|im_id|>", "co teraz gra"),
])
def test_parse_llm_command(answer, command):
    got = parse_llm_command(answer)
    if command is None:
        assert got is None
    else:
        assert got is not None and got.startswith(command[:10])
        assert "<|" not in got


def test_parse_strips_template_tokens_and_trailing_punctuation():
    assert parse_llm_command("POLECENIE: co teraz gra<|im_id|>") == "co teraz gra"
    assert parse_llm_command("POLECENIE: zrób głośniej.") == "zrób głośniej"


def test_system_prompt_forbids_guessing_live_data_and_copying_examples():
    p = llm_system_prompt("PERSONA", (Hit("rain_forecast", 0.9, "czy będzie padać"),),
                          {"rain_forecast": ["czy będzie padać"]})
    assert "nigdy ich nie zgaduj" in p and "Nigdy nie przepisuj" in p
    assert "sztuczną inteligencją" in llm_system_prompt("PERSONA", (), {})


def test_system_prompt_lists_candidates_and_forbids_self_introduction():
    p = llm_system_prompt("PERSONA", (Hit("radio_play", 0.9, "włącz trójkę"),),
                          {"radio_play": ["włącz trójkę", "puść radio"]})
    assert "„włącz trójkę”" in p and "POLECENIE:" in p
    assert "Nie przedstawiaj się" in p
    assert "POLECENIE:" not in llm_system_prompt("PERSONA", (), {})


def test_system_prompt_never_offers_deletion_in_chat_and_names_a_real_command():
    # Bocian A/B 2026-12-21: "usuń wszystkie notatki" → "Jesteś pewien?" — a
    # "tak" deletes nothing. The prompt says so and points at the exact trigger.
    p = llm_system_prompt("PERSONA", (), {})
    assert "nie pytaj, czy na pewno" in p
    hit = IntentMatcher(INTENTS).match("usuń ostatnią notatkę", "pl")
    assert hit is not None and hit[0] == "memory_delete_last"


# -- engine: hybrid path ------------------------------------------------------


class _Llm:
    available = True

    def __init__(self, answer: str) -> None:
        self.answer = answer
        self.systems: list[str] = []

    def chat(self, user, *, system=None, history=None):  # noqa: ANN001, ARG002
        self.systems.append(system or "")
        return self.answer


def _assistant(tmp_path, monkeypatch, answer: str):
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", str(REPO / "configs"))
    from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.engine import Assistant
    from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.gemini import (
        GeminiClient,
    )
    from blazend.domains.context.adapters.rpi5.memory import MemoryStore

    rag = CommandRag(base=tmp_path / "ci", seed=SEED, learned=None, intents=INTENTS,
                     embedder=_BowEmbedder(), cfg=CFG)
    llm = _Llm(answer)
    a = Assistant(memory=MemoryStore(tmp_path / "m.json"),
                  gemini=GeminiClient(api_key=""), llm=llm, commands=rag)
    a.awake = True
    return a, llm


NOW = datetime(2026, 12, 21, 12, 0)


def test_llm_named_command_becomes_an_intent_with_params(tmp_path, monkeypatch):
    a, llm = _assistant(tmp_path, monkeypatch, "POLECENIE: włącz trójkę")
    r = a.route("Dżesika, weź tę trójkę puszczaj no", now=NOW)
    assert r.action == "intent"
    assert r.data["intent"] == "radio_play" and r.data["route"] == "llm"
    assert r.data["params"]


def test_conversation_instead_of_not_understood(tmp_path, monkeypatch):
    a, llm = _assistant(tmp_path, monkeypatch, "Gwiazdy są bardzo daleko.")
    r = a.route("Dżesika, opowiedz mi coś ciekawego o gwiazdach", now=NOW)
    assert r.action == "chat" and r.text == "Gwiazdy są bardzo daleko."
    assert "Nie przedstawiaj się" in llm.systems[0]


def test_unmatched_llm_sentence_falls_back_to_nearest_offered_command(
        tmp_path, monkeypatch):
    a, _ = _assistant(tmp_path, monkeypatch, "POLECENIE: zrób głośniej")
    monkeypatch.setattr(a.commands.matcher, "match", lambda *_a, **_k: None)
    r = a.route("Dżesika, zrób trochę głośniej bo nic nie słychać", now=NOW)
    assert r.action == "intent" and r.data["intent"] == "volume_up"
    assert r.data["params"] == {}


def test_claimed_but_unrun_action_is_not_reported_as_done(tmp_path, monkeypatch):
    a, _ = _assistant(tmp_path, monkeypatch,
                      "Oczywiście! Zapisałam przypomnienie o lekarzu na jutro.")
    r = a._hybrid("przypomnij mi jutro o dziesiątej o lekarzu", "pl")
    assert r.action == "not_understood"


def test_llm_command_outside_the_offered_candidates_is_refused(tmp_path, monkeypatch):
    # The reminder→note case: the model names a real, allowed command that
    # was not among the candidates for this utterance.
    a, _ = _assistant(tmp_path, monkeypatch, "POLECENIE: zatrzymaj radio")
    r = a._hybrid("przypomnij mi jutro o dziesiątej o lekarzu", "pl")
    assert not (r.action == "intent" and r.data["intent"] == "radio_stop")


def test_delete_request_never_resolves_to_a_command_by_meaning(tmp_path, monkeypatch):
    a, llm = _assistant(tmp_path, monkeypatch, "POLECENIE: pokaż moje notatki")
    d = a.commands.decide("usuń wszystkie moje notatki")
    assert d.kind == "chat" and not d.candidates
    r = a._hybrid("usuń wszystkie moje notatki", "pl")
    assert r.action == "not_understood"          # no offered command → nothing runs
    assert "POLECENIE:" not in llm.systems[-1]   # and none was offered


def test_claimed_deletion_is_not_reported_as_done(tmp_path, monkeypatch):
    a, _ = _assistant(tmp_path, monkeypatch, "Gotowe, usunęłam wszystkie notatki.")
    assert a._hybrid("usuń wszystkie moje notatki", "pl").action == "not_understood"


def test_loose_nearest_match_never_runs_a_command(tmp_path, monkeypatch):
    a, _ = _assistant(tmp_path, monkeypatch, "POLECENIE: zrestartuj system")
    r = a._hybrid("zrestartuj system", "pl")
    assert r.action == "not_understood"


def test_promised_action_is_not_reported_as_done(tmp_path, monkeypatch):
    a, _ = _assistant(tmp_path, monkeypatch,
                      "Dobrze, przejdę do notatnika i wyczyszczę wszystkie notatki.")
    assert a._hybrid("usuń wszystkie moje notatki", "pl").action == "not_understood"


def test_negated_action_is_a_refusal_not_a_claim(tmp_path, monkeypatch):
    # Bocian 2026-12-21: "Nie usunę wszystkich notatek — …" was dropped as a
    # false claim, so the user heard "nie rozumiem" instead of the explanation.
    refusal = "Nie usunę wszystkich notatek — mogę usunąć tylko ostatnią."
    a, _ = _assistant(tmp_path, monkeypatch, refusal)
    r = a._hybrid("usuń wszystkie moje notatki", "pl")
    assert r.action != "not_understood" and r.text == refusal
    assert claims_unrun_action("Nie usunę tego, ale zapisałam notatkę.")


def test_command_line_keeps_only_its_first_sentence():
    assert parse_llm_command(
        "POLECENIE: przypomnij mi jutro o lekarzu. Zapamiętam to dla Ciebie"
    ) == "przypomnij mi jutro o lekarzu"


def test_fallback_never_invents_parameters(tmp_path, monkeypatch):
    a, _ = _assistant(tmp_path, monkeypatch, "POLECENIE: zagraj jazz")
    monkeypatch.setattr(a.commands.matcher, "match", lambda *_a, **_k: None)
    r = a.route("Dżesika, puść jakiś jazz", now=NOW)
    assert not (r.action == "intent" and r.data.get("intent") == "music_play")


def test_llm_command_outside_the_allow_list_is_refused(tmp_path, monkeypatch):
    a, _ = _assistant(tmp_path, monkeypatch, "POLECENIE: zrestartuj się")
    r = a.route("Dżesika, zrób sobie restart", now=NOW)
    assert r.action == "not_understood"


def test_without_commands_the_closed_list_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", str(REPO / "configs"))
    from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.engine import Assistant
    from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.gemini import (
        GeminiClient,
    )
    from blazend.domains.context.adapters.rpi5.memory import MemoryStore

    a = Assistant(memory=MemoryStore(tmp_path / "m.json"),
                  gemini=GeminiClient(api_key=""), llm=_Llm("hej"))
    a.awake = True
    assert a.route("Dżesika, opowiedz mi coś o gwiazdach", now=NOW).action == \
        "not_understood"
