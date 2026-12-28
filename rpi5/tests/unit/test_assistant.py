"""Tier 0 — the assistant prototype (offline, deterministic).

Covers name/wake detection, the PL+EN time parser, the persistent
notes/reminders store, and engine routing (remember / remind / recall /
news / chat) with a fake Gemini transport and an injected clock.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest
from llm_gate.llm.localllm import LocalLlm
from llm_gate.llm.openai import OpenAiClient

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant import wake
from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.engine import Assistant, detect_lang
from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.gemini import GeminiClient, GeminiError
from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.news import NewsClient
from blazend.domains.context.adapters.rpi5.embeddings import EmbedderError
from blazend.domains.context.adapters.rpi5.memory import MemoryStore
from blazend.domains.context.adapters.rpi5.timeparse import parse_when

NOW = datetime(2026, 6, 12, 14, 0, 0)
REPO = Path(__file__).resolve().parents[3]


# --- wake / name -----------------------------------------------------------
def test_wake_detection_pl_en():
    assert wake.is_wake("Hej Jessico, jaka godzina?")
    assert wake.is_wake("jessica what time is it")
    assert wake.is_wake("ok Jess")
    assert not wake.is_wake("jaka jest pogoda")


def test_strip_wake():
    assert wake.strip_wake("Hej Jessico, jaka godzina?") == "jaka godzina?"
    assert wake.strip_wake("Jessica what time is it") == "what time is it"
    assert wake.strip_wake("Jessica") == "Jessica"  # bare name, nothing to route


# --- time parsing ----------------------------------------------------------
@pytest.mark.parametrize(("text", "due"), [
    ("za 10 minut", NOW + timedelta(minutes=10)),
    ("in 2 hours", NOW + timedelta(hours=2)),
    ("za godzinę", NOW + timedelta(hours=1)),
    ("za 5 sekund", NOW + timedelta(seconds=5)),
    ("o 15:30", NOW.replace(hour=15, minute=30)),
    # 09:00 is in the past relative to 14:00 → rolls to tomorrow.
    ("o 9", NOW.replace(hour=9) + timedelta(days=1)),
    ("jutro o 8:00", NOW.replace(hour=8) + timedelta(days=1)),
    ("at 3pm", NOW.replace(hour=15)),
    ("kompletny bełkot", None),
])
def test_timeparse(text, due):
    assert parse_when(text, NOW) == due


# --- memory store ----------------------------------------------------------
def test_memory_notes_and_reminders(tmp_path):
    store = MemoryStore(tmp_path / "mem.json")
    store.add_note("kod do bramy to 4729", now=NOW)
    assert [n.text for n in store.recall("kod")] == ["kod do bramy to 4729"]
    assert store.recall("nieistnieje") == []

    store.add_reminder("zadzwoń do mamy", due=NOW + timedelta(seconds=5), now=NOW)
    assert store.due(NOW) == []  # not yet
    fired = store.due(NOW + timedelta(seconds=6))
    assert [r.text for r in fired] == ["zadzwoń do mamy"]
    assert store.due(NOW + timedelta(seconds=7)) == []  # fires once

    # persisted across reopen
    assert len(MemoryStore(tmp_path / "mem.json").notes()) == 1


def test_detect_lang():
    assert detect_lang("jaka jest godzina") == "pl"
    assert detect_lang("what is the time") == "en"


@pytest.mark.parametrize(("said", "lang"), [
    ("set an alarm in 10 minutes", "en"),
    ("remind me in an hour to call mum", "en"),
    ("set a timer for five minutes", "en"),
    ("wake me up at seven", "en"),
    ("ustaw alarm za 10 minut", "pl"),
    ("nastaw budzik na siodma", "pl"),
    ("przypomnij mi za godzine", "pl"),
    ("to jest alarm", "pl"),
    ("a co z alarmem", "pl"),
    ("timer na piec minut", "pl"),
    ("zagraj call me maybe", "pl"),
    ("graj set fire to the rain", "pl"),
    ("zagraj in the end", "pl"),
    ("play call me maybe", "en"),
])
def test_detect_lang_sentences(said, lang):
    assert detect_lang(said) == lang


# --- engine routing --------------------------------------------------------
def _fake_transport(reply_text):
    def transport(_url, _body):
        return {"candidates": [{"content": {"parts": [{"text": reply_text}]}}]}
    return transport


def _assistant(tmp_path, *, gemini_reply=None, news_xml=""):
    gem = GeminiClient(
        api_key="test-key" if gemini_reply is not None else "",
        transport=_fake_transport(gemini_reply or ""),
    )
    # Inject an OFFLINE news client (empty feed by default) so news routing in
    # tests never touches the live network. Pass news_xml for an RSS fixture.
    news = NewsClient(transport=lambda _url: news_xml)
    return Assistant(memory=MemoryStore(tmp_path / "mem.json"), gemini=gem, news=news)


def test_engine_requires_wake(tmp_path):
    a = _assistant(tmp_path)
    assert a.route("jaka godzina", now=NOW).action == "asleep"
    assert a.route("Jessica", now=NOW).action == "wake"
    # now awake → follow-ups route without the name
    assert a.route("zapamiętaj że lubię kawę", now=NOW).action == "note"


def test_asleep_brushoff_speaks_only_for_command_like_utterances(tmp_path):
    # Short wake-less utterance while asleep — plausibly the user with the wake
    # word dropped by whisper — still gets the audible not-activated notice
    # (reworded 2026-08-29: states the situation + the real wake word)…
    a = _assistant(tmp_path)
    short = a.route("włącz trójkę", now=NOW)
    assert short.action == "asleep" and "dżesika" in short.text

    # …but ambient prose (overheard TV after a false wake; live captures
    # 2026-07-13) is answered with SILENCE — empty text is never spoken.
    for tv in ("Dziesięć katastrof, dziesięć zasad. Żadna z nich nie narodziła "
               "się w Sztabie.",
               "przebicia, jak na przykład Amerykanie i Abramsy i na przykład "
               "komponenty to chyba.",
               "The previous owner sold it last year. Nobody knew why at the time."):
        amb = a.route(tv, now=NOW)
        assert amb.action == "asleep" and amb.text == "", tv
    assert not a.awake  # ambient speech never wakes her


def test_engine_remember_and_recall(tmp_path):
    a = _assistant(tmp_path)
    a.awake = True
    a.route("zapamiętaj, że hasło do wifi to lato2026", now=NOW)
    rec = a.route("co pamiętasz?", now=NOW)
    assert rec.action == "recall" and "lato2026" in rec.text


@pytest.mark.parametrize(("said", "title", "stored", "spoken"), [
    # a title is spoken back, not the long body
    ("zapamiętaj: plan na weekend. Chcę pojechać w góry i odpocząć",
     "plan na weekend", "góry", "plan na weekend"),
    ("zapamiętaj: czy kupić mleko? tak, dwa litry", "czy kupić mleko", "dwa litry", ""),
    ("zapamiętaj, że hasło do wifi to lato2026", "", "lato2026", "lato2026"),
    ("zapamiętaj że hasło do wifi to lato2026", "", "lato2026", "lato2026"),
], ids=["title", "title-with-question-mark", "untitled-comma", "untitled"])
def test_remember_splits_title_and_content(tmp_path, said, title, stored, spoken):
    a = _assistant(tmp_path)
    a.awake = True
    r = a.route(said, now=NOW)
    assert r.action == "note" and r.data["title"] == title
    assert stored in r.data["text"] and spoken in r.text
    assert not title or title not in r.data["text"]


@pytest.mark.parametrize("said", [
    "przypomnij mi żeby wyjąć pranie za 5 sekund",
    "przypomnij mi za 5 sekund, że pranie",
])
def test_engine_reminder_fires(tmp_path, said):
    a = _assistant(tmp_path)
    a.awake = True
    r = a.route(said, now=NOW)
    assert r.action == "reminder" and "pranie" in r.text
    assert a.due_reminders(NOW) == []
    fired = a.due_reminders(NOW + timedelta(seconds=6))
    assert len(fired) == 1 and "pranie" in fired[0].text
    assert fired[0].text.startswith("Przypominam") and "⏰" not in fired[0].text


def test_engine_news_without_gemini_reads_rss_never_the_chat_llm(tmp_path):
    # No Gemini key → the keyless RSS fallback still gives a brief; the local
    # LLM / OpenAI chat layer must NOT answer news.
    a = Assistant(
        memory=MemoryStore(tmp_path / "m.json"),
        gemini=GeminiClient(api_key=""),
        llm=LocalLlm(backend=_FakeLlm("local")),
        openai=_openai("openai"),
        news=NewsClient(transport=lambda _url: (
            "<rss><channel><title>F</title>"
            "<item><title>Świeży nagłówek</title></item></channel></rss>"
        )),
    )
    a.awake = True
    r = a.route("co w wiadomościach?", now=NOW)
    assert r.action == "news" and r.data.get("source") == "rss"
    assert "Świeży nagłówek" in r.text
    assert r.data.get("engine") not in ("local", "openai")
    assert "local" not in r.text and "openai" not in r.text


def test_engine_news_grounded_with_key(tmp_path):
    a = _assistant(tmp_path, gemini_reply="Dziś główna wiadomość to...")
    a.awake = True
    r = a.route("Jessica, sprawdź wiadomości", now=NOW)
    assert r.action == "news" and r.text.startswith("Dziś główna wiadomość")
    assert r.data.get("focus") == "krakow-poland"  # Kraków + Poland focused


def test_engine_news_falls_back_to_rss_when_gemini_errors(tmp_path):
    from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.news import NewsClient

    def boom(_url, _body):  # Gemini transport that fails (e.g. 429/billing)
        raise GeminiError("Gemini HTTP 429: credits depleted")
    gem = GeminiClient(api_key="test-key", transport=boom)
    rss = NewsClient(transport=lambda url: (
        "<rss><channel><title>F</title>"
        "<item><title>Wiadomość jeden</title></item>"
        "<item><title>Wiadomość dwa</title></item></channel></rss>"
    ))
    a = Assistant(memory=MemoryStore(tmp_path / "m.json"), gemini=gem, news=rss)
    a.awake = True
    r = a.route("co w wiadomościach", now=NOW)
    assert r.action == "news" and r.data.get("source") == "rss"
    assert "Wiadomość jeden" in r.text
    # Crucially: the raw Gemini error is NOT read aloud.
    assert "429" not in r.text and "http" not in r.text.lower()


def test_engine_news_short_error_when_all_unavailable(tmp_path):
    from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.news import NewsClient, NewsError

    class _DeadNews(NewsClient):
        def headlines(self, lang, limit=None):
            raise NewsError("all feeds down")
    a = Assistant(
        memory=MemoryStore(tmp_path / "m.json"),
        gemini=GeminiClient(api_key=""),  # no Gemini
        news=_DeadNews(transport=lambda url: ""),
    )
    a.awake = True
    r = a.route("co w wiadomościach", now=NOW)
    assert r.action == "error" and len(r.text) < 80  # short, spoken-friendly


def _local_assistant(tmp_path, *, weather=None):
    """An awake assistant whose chat model must stay out of the answer."""
    a = Assistant(
        memory=MemoryStore(tmp_path / "m.json"), gemini=GeminiClient(api_key=""),
        llm=LocalLlm(backend=_FakeLlm("SHOULD NOT BE CALLED")), weather=weather,
    )
    a.awake = True
    return a


@pytest.mark.parametrize(("said", "action", "lang", "station", "spoken"), [
    ("włącz Trójkę", "radio_play", "pl", "trojka", "Trójk"),
    ("puść Radio Kraków", "radio_play", "pl", "radio-krakow", ""),
    ("play the radio, channel three", "radio_play", "en", "trojka", ""),
    ("włącz radio", "radio_offer", "pl", None, "Trójka"),   # no station named → asks
    ("wyłącz radio", "radio_stop", "pl", None, ""),
])
def test_engine_radio(tmp_path, monkeypatch, said, action, lang, station, spoken):
    monkeypatch.setenv("BLAZEN_CONFIG_ROOT", str(REPO / "configs"))
    r = _local_assistant(tmp_path).route(said, now=NOW)
    assert (r.action, r.language) == (action, lang)
    assert spoken in r.text and "SHOULD NOT" not in r.text
    if action == "radio_play":
        assert r.data["id"] == station and r.data["url"].startswith("http")
    if action == "radio_offer":
        assert "?" in r.text


def _weather_client(*, temp=18.0, feels=17.0, code=3, wind=12.0, geo=None):
    from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.weather import WeatherClient

    def transport(url):
        if "geocoding-api" in url:
            return {"results": geo if geo is not None else []}
        return {"current": {
            "temperature_2m": temp, "apparent_temperature": feels,
            "weather_code": code, "wind_speed_10m": wind,
        }}
    return WeatherClient(transport=transport)


_LONDON = [{"name": "London", "latitude": 51.5, "longitude": -0.12}]


@pytest.mark.parametrize(("said", "lang", "client", "spoken"), [
    # no city → default Kraków
    ("jaka jest pogoda", "pl", {"temp": 18.4, "code": 3}, ["Kraków", "18", "pochmurno", "°C"]),
    ("pogoda", "pl", {"temp": 5.0, "code": 0}, ["Kraków", "5"]),
    ("what's the weather in London", "en", {"temp": 9.0, "code": 61, "geo": _LONDON},
     ["London", "rain"]),
])
def test_engine_weather_now(tmp_path, said, lang, client, spoken):
    # Weather must be answered by the weather client, never the chat model.
    r = _local_assistant(tmp_path, weather=_weather_client(**client)).route(said, now=NOW)
    assert r.action == "weather" and r.language == lang
    assert all(s in r.text for s in spoken) and "SHOULD NOT" not in r.text


@pytest.mark.parametrize(("text", "action", "said"), [   # NOW is a Friday
    ("jaka pogoda jutro", "weather", "Kraków, jutro: szansa opadów 10%, bezchmurnie, od 8 do 9°C."),
    ("jaka pogoda w Gdańsku jutro", "weather",
     "Gdańsk, jutro: szansa opadów 10%, bezchmurnie, od 8 do 9°C."),
    ("what's the weather in Gdansk tomorrow", "weather",
     "Gdańsk, tomorrow: chance of rain 10%, clear sky, 8 to 9°C."),
    ("jaka pogoda w niedzielę", "weather",
     "Kraków, w niedzielę: szansa opadów 40%, lekki deszcz, od 2 do 7°C."),
    ("jaka pogoda w Gdańsku w niedzielę", "weather",
     "Gdańsk, w niedzielę: szansa opadów 40%, lekki deszcz, od 2 do 7°C."),
    ("jaka pogoda w niedzielę w Gdańsku", "weather",
     "Gdańsk, w niedzielę: szansa opadów 40%, lekki deszcz, od 2 do 7°C."),
    ("what's the weather in Gdansk on Sunday", "weather",
     "Gdańsk, on Sunday: chance of rain 40%, light rain, 2 to 7°C."),
    ("jaka pogoda we wtorek", "error", "Nie mam prognozy pogody na wtorek."),
])
def test_engine_weather_on_a_day(tmp_path, text, action, said):
    from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.weather import WeatherClient

    def transport(url):
        if "geocoding-api" in url:
            # the day is not in the name; "Gdańsk" is the geocoder's try at the basic form
            assert any(f"name={n}&" in url for n in ("Gda%C5%84sku", "Gda%C5%84sk", "Gdansk")), url
            return {"results": [{"name": "Gdańsk", "latitude": 54.35, "longitude": 18.65}]}
        return {"current": {"temperature_2m": 15.0, "weather_code": 3},
                "daily": {"precipitation_probability_max": [70, 10, 40], "weather_code": [3, 0, 61],
                          "temperature_2m_max": [24.0, 9.0, 7.4], "temperature_2m_min": [15.0, 8.0, 2.0]}}

    r = _local_assistant(tmp_path, weather=WeatherClient(transport=transport)).route(text, now=NOW)
    assert (r.action, r.text) == (action, said)


# --- local LLM (first) + OpenAI (second layer) -----------------------------
class _FakeLlm:
    """LlmBackend Protocol stand-in for the on-device model."""

    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.last_system: str | None = None

    def generate(self, *, system: str, user: str) -> str:
        self.last_system = system
        return self.reply


def _openai(reply):
    def transport(_url, _headers, _body):
        return {"choices": [{"message": {"content": reply}}]}
    return OpenAiClient(api_key="test-key", transport=transport)


@pytest.mark.parametrize(("llm", "openai", "gemini", "engine", "text"), [
    ("Mam się świetnie.", "z OpenAI", None, "local", "Mam się świetnie."),
    (None, "Cześć z OpenAI.", None, "openai", "Cześć z OpenAI."),
    (None, None, "Mam się dobrze, dziękuję!", None, "Mam się dobrze, dziękuję!"),
], ids=["local-first", "openai-second", "gemini-key-only"])
def test_engine_chat_ladder(tmp_path, llm, openai, gemini, engine, text):
    a = Assistant(
        memory=MemoryStore(tmp_path / "m.json"),
        gemini=GeminiClient(api_key="test-key" if gemini else "",
                            transport=_fake_transport(gemini or "")),
        llm=LocalLlm(backend=_FakeLlm(llm)) if llm else None,
        openai=_openai(openai) if openai else None,
    )
    a.awake = True
    r = a.route("sprawdź jak się masz?", now=NOW)
    assert r.action == "chat" and r.text == text
    assert engine is None or r.data.get("engine") == engine


def test_engine_chat_canned_when_nothing(tmp_path):
    a = _assistant(tmp_path)  # no key, no llm, no openai
    a.awake = True
    r = a.route("sprawdź jak się masz?", now=NOW)
    assert r.action == "chat" and r.data.get("needs_key")


@pytest.mark.parametrize(("said", "minute", "action", "lang", "spoken"), [   # NOW = 2026-06-12 14:00
    # Polish time-words, not digits: 14:00 → "czternasta". See assistant/plnum.py.
    ("która godzina", 0, "time", "pl", ["godzina", "czternasta"]),
    ("która jest godzina?", 0, "time", "pl", ["godzina", "czternasta"]),
    ("która godzina", 5, "time", "pl", ["czternasta zero pięć"]),
    ("która godzina", 40, "time", "pl", ["czternasta czterdzieści"]),
    ("która godzina", 37, "time", "pl", ["czternasta trzydzieści siedem"]),
    ("what time is it", 0, "time", "en", ["time", "2:00 pm"]),
    ("jaki dziś dzień", 0, "date", "pl", ["12", "czerwca", "2026"]),
    ("what's the date", 0, "date", "en", ["june", "12", "2026"]),
])
def test_engine_clock_answers_locally(tmp_path, said, minute, action, lang, spoken):
    # The clock must be answered locally — never punted to the model.
    r = _local_assistant(tmp_path).route(said, now=NOW.replace(minute=minute))
    assert (r.action, r.language) == (action, lang)
    assert all(s in r.text.lower() for s in spoken) and "SHOULD NOT" not in r.text


class _FakeStreamLlm(_FakeLlm):
    """Local backend that streams the reply token-by-token."""

    def __init__(self, chunks: list[str]) -> None:
        super().__init__("".join(chunks))
        self.chunks = chunks

    def generate_stream(self, *, system: str, user: str):
        self.last_system = system
        yield from self.chunks


def test_engine_streams_local_chat_sentence_by_sentence(tmp_path):
    backend = _FakeStreamLlm(["Mam się ", "świetnie", ". ", "A Ty", "?"])
    a = Assistant(
        memory=MemoryStore(tmp_path / "m.json"),
        gemini=GeminiClient(api_key=""),
        llm=LocalLlm(backend=backend),
    )
    a.awake = True
    spoken: list[tuple[str, str]] = []
    tokens = {"n": 0}
    r = a.route(
        "sprawdź jak się masz?", now=NOW,
        on_sentence=lambda s, lang: spoken.append((lang, s)),
        on_token=lambda: tokens.__setitem__("n", tokens["n"] + 1),
    )
    # Each completed sentence dispatched the instant it finished, in order.
    assert spoken == [("pl", "Mam się świetnie."), ("pl", "A Ty?")]
    assert tokens["n"] == 1                       # on_token fires once (first token)
    assert r.action == "chat" and r.data == {"engine": "local", "streamed": True}
    assert r.text == "Mam się świetnie. A Ty?"   # full reply still returned


def test_engine_non_chat_path_ignores_streaming_hooks(tmp_path):
    # A command (remember) must not invoke the streaming sentence sink.
    a = Assistant(memory=MemoryStore(tmp_path / "m.json"), gemini=GeminiClient(api_key=""))
    a.awake = True
    spoken: list[str] = []
    r = a.route("zapamiętaj że kod to 4729", now=NOW,
                on_sentence=lambda s, lang: spoken.append(s))
    assert r.action == "note" and spoken == []
    assert not r.data.get("streamed")


# --- user's name (S2) ------------------------------------------------------
def test_engine_set_and_get_name_pl(tmp_path):
    a = _assistant(tmp_path)
    a.awake = True
    r = a.route("mam na imię Paweł", now=NOW)
    assert r.action == "profile" and r.data.get("name") == "Paweł" and "Paweł" in r.text
    g = a.route("jak mam na imię?", now=NOW)
    assert g.action == "profile" and "Paweł" in g.text


def test_engine_set_name_en_persists_across_instances(tmp_path):
    path = tmp_path / "mem.json"
    a = Assistant(memory=MemoryStore(path), gemini=GeminiClient(api_key=""))
    a.awake = True
    a.route("my name is Alex", now=NOW)
    a2 = Assistant(memory=MemoryStore(path), gemini=GeminiClient(api_key=""))
    a2.awake = True
    g = a2.route("what's my name?", now=NOW)
    assert g.action == "profile" and "Alex" in g.text


def test_engine_get_name_unknown(tmp_path):
    a = _assistant(tmp_path)
    a.awake = True
    r = a.route("jak mam na imię?", now=NOW)
    assert r.action == "profile" and r.data.get("name") is None


def test_engine_greets_by_name_on_wake(tmp_path):
    a = _assistant(tmp_path)
    a.awake = True
    a.route("mów do mnie Ola", now=NOW)
    r = a.route("Jessica", now=NOW)
    assert r.action == "wake" and "Ola" in r.text


def test_engine_chat_injects_name_into_system_prompt(tmp_path):
    fake = _FakeLlm("ok")
    a = Assistant(
        memory=MemoryStore(tmp_path / "m.json"),
        gemini=GeminiClient(api_key=""),
        llm=LocalLlm(backend=fake),
    )
    a.awake = True
    a.route("mam na imię Zofia", now=NOW)
    a.route("sprawdź opowiedz coś o kawie", now=NOW)
    assert "Zofia" in (fake.last_system or "")


# --- titled notes + semantic recall (RAG) ----------------------------------
class _FakeEmbedder:
    """Deterministic 3-axis embedder (weekend / wifi / generic) for tests."""

    name = "fake-emb"
    available = True

    def embed(self, texts, *, kind="passage"):
        return [self._vec(t) for t in texts]

    @staticmethod
    def _vec(t):
        t = t.lower()
        weekend = 1.0 if ("weekend" in t or "gór" in t) else 0.0
        wifi = 1.0 if ("wifi" in t or "hasło" in t) else 0.0
        return [weekend, wifi, 0.1]


def test_chat_injects_relevant_note_into_system_prompt(tmp_path):
    fake = _FakeLlm("ok")
    a = Assistant(
        memory=MemoryStore(tmp_path / "m.json"),
        gemini=GeminiClient(api_key=""),
        llm=LocalLlm(backend=fake),
        embedder=_FakeEmbedder(),
    )
    a.awake = True
    a.route("zapamiętaj: plan na weekend. Chcę pojechać w góry", now=NOW)
    a.route("zapamiętaj że hasło do wifi to lato2026", now=NOW)
    a.route("sprawdź co planuję w weekend?", now=NOW)
    system = fake.last_system or ""
    assert "góry" in system        # the relevant note was retrieved + injected
    assert "lato2026" not in system  # the irrelevant note was filtered by score


def test_chat_no_note_context_when_embedder_absent(tmp_path):
    # No embedder → lexical fallback, nothing injected into the system prompt.
    fake = _FakeLlm("ok")
    a = Assistant(
        memory=MemoryStore(tmp_path / "m.json"),
        gemini=GeminiClient(api_key=""),
        llm=LocalLlm(backend=fake),
    )
    a.awake = True
    a.route("zapamiętaj: plan na weekend. góry", now=NOW)
    a.route("sprawdź co planuję?", now=NOW)
    assert fake.last_system is not None  # the model was asked
    system = fake.last_system.lower()
    assert "notatki użytkownika" not in system and "saved notes" not in system


def test_remember_survives_embedder_failure(tmp_path):
    class _BoomEmbedder:
        name = "boom"
        available = True

        def embed(self, texts, *, kind="passage"):
            raise EmbedderError("onnx blew up")

    a = Assistant(
        memory=MemoryStore(tmp_path / "m.json"),
        gemini=GeminiClient(api_key=""),
        embedder=_BoomEmbedder(),
    )
    a.awake = True
    r = a.route("zapamiętaj że kod do bramy to 4729", now=NOW)
    assert r.action == "note" and "4729" in r.data["text"]  # stored despite embed error


def test_assistant_backfills_existing_notes_on_init(tmp_path):
    p = tmp_path / "m.json"
    mem = MemoryStore(p)
    mem.add_note("góry weekend", now=NOW)  # pre-existing, no embedding yet
    assert mem.notes_missing_embeddings(model="fake-emb") == mem.notes()
    # Constructing an Assistant with an embedder backfills the missing vectors.
    Assistant(memory=MemoryStore(p), gemini=GeminiClient(api_key=""), embedder=_FakeEmbedder())
    assert MemoryStore(p).notes_missing_embeddings(model="fake-emb") == []


def test_chat_context_respects_top_k(tmp_path):
    fake = _FakeLlm("ok")
    a = Assistant(
        memory=MemoryStore(tmp_path / "m.json"),
        gemini=GeminiClient(api_key=""),
        llm=LocalLlm(backend=fake),
        embedder=_FakeEmbedder(),
        notes_top_k=2,
    )
    a.awake = True
    for i in range(6):  # six equally-relevant weekend notes
        a.route(f"zapamiętaj że weekend numer {i}", now=NOW)
    a.route("sprawdź co o weekend?", now=NOW)
    system = fake.last_system or ""
    assert "numer" in system and system.count("numer") <= 2  # capped at top_k


def test_notes_context_respects_char_budget(tmp_path):
    a = Assistant(
        memory=MemoryStore(tmp_path / "m.json"),
        gemini=GeminiClient(api_key=""),
        embedder=_FakeEmbedder(),
        notes_top_k=10,
        notes_max_chars=20,
    )
    a.awake = True
    a.route("zapamiętaj że weekend aaa", now=NOW)  # short — fits the budget
    a.route("zapamiętaj że weekend " + "b" * 30, now=NOW)  # long — overflows it
    ctx = a._notes_context("co o weekend?", "pl")
    assert "aaa" in ctx and "bbbb" not in ctx  # long note dropped by the char budget


# --- reminders / alarms / events (S4) --------------------------------------
def test_engine_reminder_task_text_is_clean(tmp_path):
    a = _assistant(tmp_path)
    a.awake = True
    r = a.route("Hej Jessico, przypomnij mi za godzinę, że muszę otworzyć pokój", now=NOW)
    assert r.action == "reminder"
    assert r.data["text"] == "muszę otworzyć pokój"  # no stray "Hej"/commas
    assert "," not in r.text.split(":")[1]  # task half has no orphan commas


@pytest.mark.parametrize(("said", "category", "stored", "spoken"), [
    ("ustaw alarm za 10 minut", "alarm", "", "budzik"),
    ("set an alarm in 10 minutes", "alarm", "", ""),
    ("dodaj wydarzenie spotkanie z Anną o 15:00", "event", "spotkanie z Anną", ""),
])
def test_engine_reminder_category(tmp_path, said, category, stored, spoken):
    a = _assistant(tmp_path)
    a.awake = True
    r = a.route(said, now=NOW)
    assert r.action == "reminder" and r.data["category"] == category
    assert stored in r.data["text"] and spoken in r.text.lower()


def test_engine_alarm_language(tmp_path):
    a = _assistant(tmp_path)
    a.awake = True
    r = a.route("set an alarm in 10 minutes", now=NOW)
    assert r.language == "en" and r.action == "reminder"
    assert "budzik" not in r.text.lower()
    p = a.route("ustaw alarm za 10 minut", now=NOW)
    assert p.language == "pl"


def test_engine_recall_reminders_broadened(tmp_path):
    a = _assistant(tmp_path)
    a.awake = True
    a.route("ustaw alarm za 10 minut", now=NOW)
    r = a.route("co mam zaplanowane", now=NOW)
    assert r.action == "recall" and "budzik" in r.text  # the broadened phrase lists it


# --- voice notes (S3) ------------------------------------------------------
def test_memory_voice_notes_persist(tmp_path):
    p = tmp_path / "m.json"
    MemoryStore(p).add_voice_note(tmp_path / "x.wav", now=NOW, duration_s=3.5, transcript="hej")
    vns = MemoryStore(p).voice_notes()
    assert len(vns) == 1 and vns[0].duration_s == 3.5 and vns[0].audio_path.endswith("x.wav")


def test_engine_voice_note_record_intent(tmp_path):
    a = _assistant(tmp_path)
    a.awake = True
    assert a.route("nagraj notatkę głosową", now=NOW).action == "voice_note_record"
    assert a.route("record a voice note", now=NOW).action == "voice_note_record"


@pytest.mark.parametrize(("said", "stored"), [("odtwórz notatki", 0), ("play my voice notes", 1)])
def test_engine_voice_note_play_lists_what_is_stored(tmp_path, said, stored):
    mem = MemoryStore(tmp_path / "m.json")
    for i in range(stored):
        mem.add_voice_note(tmp_path / f"{i}.wav", now=NOW, duration_s=2.0)
    a = Assistant(memory=mem, gemini=GeminiClient(api_key=""), always_awake=True)
    r = a.route(said, now=NOW)
    assert r.action == "voice_note_play" and len(r.data["paths"]) == stored


def test_engages_probe_is_pure_and_matches_route_gating(tmp_path):
    """`engages()` predicts whether route() will reach a real handler (the slow
    path worth a "Chwileczkę." cue) WITHOUT mutating awake state — so the brain
    can cue before routing, and never cues an asleep brush-off or a bare wake."""
    a = _assistant(tmp_path)
    # Asleep: a plain command must not engage (route would answer "Śpię…").
    assert not a.engages("jaka godzina")
    assert not a.awake  # pure probe — no state change
    # A bare wake engages nothing (route answers "Tak? Słucham." instantly).
    assert not a.engages("Jessica")
    assert not a.engages("")
    # Wake + the explicit AI-query command engages even from asleep; a
    # wake-prefixed utterance the closed list will NOT understand does not —
    # "Chwileczkę, już to sprawdzam" before "Nie zrozumiałam" promised work
    # that never starts (live 2026-09-11).
    assert a.engages("Jessica, sprawdź opowiedz mi o Krakowie")
    assert not a.engages("Jessica, opowiedz mi o Krakowie")  # → not_understood
    assert not a.awake  # still pure
    # Awake: the AI-query command engages; ladder commands answer fast and
    # never needed the cue; unmatched speech must stay silent.
    a.awake = True
    assert a.engages("sprawdź opowiedz mi o Krakowie")
    assert not a.engages("jaka godzina")  # fast ladder answer, no cue
    assert not a.engages("opowiedz mi o Krakowie")  # → not_understood
    # An ESTABLISHED conversation engages prefix-free follow-ups.
    a._chat_history.append(("q", "a"))
    assert a.engages("a co dalej?")
    assert not a.engages("")  # empty transcript never engages


# --- memory privacy: cloud backends don't see notes (share_with_cloud) -----
class _CapBackend:
    """Fake router backend that records the system prompt it was given."""

    def __init__(self) -> None:
        self.seen: str | None = None
        self.available = True

    def chat(self, text: str, system: str = "") -> str:
        self.seen = system
        return "ok"


class _OneBackendRouter:
    def __init__(self, name: str, backend: _CapBackend) -> None:
        self._route = [(name, backend)]

    def route(self, task):  # noqa: ANN001, ANN201 — mirrors ModelRouter.route
        return list(self._route)


def _with_memories(a: Assistant) -> Assistant:
    a._notes_context = lambda text, lang: " PAMIĘĆ: sekretna notatka."  # type: ignore[method-assign]
    return a


@pytest.mark.parametrize(("backend_name", "knob", "sees_memories"), [
    ("bielik-1.5b", {}, True),
    ("gpt-5.5", {}, False),   # the default: a cloud model gets no memories
    ("gpt-5.5", {"notes_share_with_cloud": True}, True),
], ids=["local", "cloud-denied-by-default", "cloud-opted-in"])
def test_who_receives_the_memory_block(tmp_path, backend_name, knob, sees_memories):
    backend = _CapBackend()
    a = _with_memories(Assistant(
        memory=MemoryStore(tmp_path / "m.json"), gemini=GeminiClient(api_key=""),
        router=_OneBackendRouter(backend_name, backend), **knob))
    a._chat("jak działa filtr?", "pl")
    assert backend.seen is not None and ("sekretna notatka" in backend.seen) is sees_memories
    assert "Dżesika" in backend.seen or "Jessica" in backend.seen  # persona intact


def test_gemini_chat_fallback_is_denied_memories_by_default(tmp_path):
    import json as _json
    seen: dict = {}

    def transport(url, body):  # noqa: ANN001, ANN202
        seen["body"] = body
        return {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}

    gem = GeminiClient(api_key="test-key", transport=transport)
    a = _with_memories(Assistant(
        memory=MemoryStore(tmp_path / "m.json"), gemini=gem,
        news=NewsClient(transport=lambda _url: "")))
    a._chat("opowiedz coś ciekawego", "pl")
    assert seen and "sekretna notatka" not in _json.dumps(seen["body"], ensure_ascii=False)


def test_openai_retries_without_temperature_for_reasoning_models():
    """gpt-5.6-sol-style models 400 on any non-default `temperature`; the client
    must drop the param and retry once instead of failing the cloud path."""
    from llm_gate.llm.openai import OpenAiError

    calls: list[dict] = []

    def transport(_url, _headers, body):  # noqa: ANN001, ANN202
        calls.append(body)
        if "temperature" in body:
            raise OpenAiError(
                "OpenAI HTTP 400: Unsupported value: 'temperature' does not "
                "support 0.4 with this model."
            )
        return {"choices": [{"message": {"content": "ok"}}]}

    c = OpenAiClient(api_key="test-key", model="gpt-5.6-sol", transport=transport)
    assert c.chat("ping") == "ok"
    assert len(calls) == 2 and "temperature" not in calls[1]


def test_openai_does_not_retry_other_errors():
    from llm_gate.llm.openai import OpenAiError

    def transport(_url, _headers, _body):  # noqa: ANN001, ANN202
        raise OpenAiError("OpenAI HTTP 401: bad key")

    c = OpenAiClient(api_key="test-key", model="gpt-5.6-sol", transport=transport)
    try:
        c.chat("ping")
        raise AssertionError("expected OpenAiError")
    except OpenAiError as e:
        assert "401" in str(e)


def test_notify_wake_opens_and_expires_conversation_window(tmp_path):
    """The REAL wake signal (wake.detected via the brain) wakes the engine even
    when whisper mangles the wake word out of the transcript — the fix for the
    absurd "I'm asleep — say Jessica" right after the user said it
    (2026-08-29). The window expires like the orchestrator's."""
    from datetime import timedelta

    a = _assistant(tmp_path)
    assert a.route("włącz trójkę", now=NOW).action == "asleep"
    # Real wake fired; the mangled transcript carries no wake word — routes anyway.
    a.notify_wake(NOW)
    assert a.route("włącz trójkę", now=NOW).action != "asleep"
    # Window long expired → asleep again (acted-on turns extended it, so jump far).
    late = NOW + timedelta(minutes=10)
    assert a.route("włącz trójkę", now=late).action == "asleep"


def test_radio_needs_intent_not_just_a_station_name(tmp_path):
    """Overnight 2026-08-30 01:11: garbled ambient speech containing "Trójka"
    (no verb, 6 words) started the radio inside a false-wake window. A play
    needs an action verb or a short direct ask; babble falls through."""
    a = _assistant(tmp_path)
    a.notify_wake(NOW)
    babble = a.route("Dmyt, Trójka, Wojkowe, Ciachowe, Nowotrichka, Nowo-Azutka.",
                     now=NOW)
    assert babble.action != "radio_play"
    # Real asks still play: verb…
    assert a.route("włącz trójkę", now=NOW).action == "radio_play"
    # …and the short direct form.
    assert a.route("trójka", now=NOW).action == "radio_play"
