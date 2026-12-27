"""Regression guard for over-broad intent triggers (2026-07-10).

A false wake let ambient room speech reach the NLU, and bare-keyword track-nav
triggers (`\\b(poprzedni\\w*|…)\\b.*`) matched a keyword buried in an unrelated
sentence — so "…z poprzedniej rodziny…" fired `music_prev` and started music.
The triggers are now anchored to the whole utterance; assert the ambient sentences
no longer match while real commands still do.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[3]
INTENTS = REPO / "configs" / "intents" / "system.yaml"


def _triggers(name: str, lang: str = "pl") -> list[re.Pattern[str]]:
    data = yaml.safe_load(INTENTS.read_text(encoding="utf-8"))
    for intent in data["intents"]:
        if intent.get("name") == name:
            return [re.compile(p, re.IGNORECASE) for p in intent["triggers"][lang]]
    raise AssertionError(f"intent {name!r} not found")


def _matches(name: str, text: str, lang: str = "pl") -> bool:
    return any(p.search(text) for p in _triggers(name, lang))


# -- the actual false positive that started music from room chatter -----------
def test_ambient_sentence_does_not_fire_music_prev():
    assert not _matches("music_prev", "A wtedy z poprzedniej rodziny też są zaproszeni?")


def test_ambient_sentences_do_not_fire_music_next():
    for s in ("Następnym razem zrobię to inaczej, obiecuję.",
              "No i tak dalej, dalej nie wiem co powiedzieć.",
              "To był kolejny nudny dzień w pracy."):
        assert not _matches("music_next", s), s


# -- real commands must still work --------------------------------------------
@pytest.mark.parametrize("cmd", ["poprzedni", "poprzedni utwór", "cofnij", "wstecz",
                                 "Jessica, poprzedni", "dżesiko poprzedni utwór"])
def test_real_prev_commands_match(cmd):
    assert _matches("music_prev", cmd)


@pytest.mark.parametrize("cmd", ["następny", "następny utwór", "dalej", "pomiń",
                                 "coś innego", "zagraj coś innego", "kolejny kawałek",
                                 "Jessica, następny", "dżesika następny utwór"])
def test_real_next_commands_match(cmd):
    assert _matches("music_next", cmd)


@pytest.mark.parametrize("cmd,ok", [("previous", True), ("next", True), ("skip", True),
                                    ("go back", True), ("the previous owner sold it", False)])
def test_english_next_prev(cmd, ok):
    assert (_matches("music_prev", cmd, "en") or _matches("music_next", cmd, "en")) is ok


# -- rain forecast owns rain questions; weather_query keeps general weather ----
def _named(name: str, text: str, group: str, lang: str = "pl") -> str | None:
    for p in _triggers(name, lang):
        m = p.search(text)
        if m and group in (m.groupdict() or {}):
            return m.group(group)
    return None


@pytest.mark.parametrize("q", ["czy będzie padać", "czy będzie padać?", "kiedy będzie padać",
                               "będzie deszcz", "opady dzisiaj", "czy wziąć parasol",
                               "czy potrzebuję parasola"])
def test_rain_questions_fire_rain_forecast(q):
    assert _matches("rain_forecast", q), q


@pytest.mark.parametrize("q", ["will it rain", "is it going to rain", "when will it rain",
                               "do I need an umbrella", "is it raining"])
def test_english_rain_questions_fire_rain_forecast(q):
    assert _matches("rain_forecast", q, "en"), q


@pytest.mark.parametrize("q", ["czy jutro będzie padać", "czy będzie padać jutro",
                               "jutro deszcz"])
def test_rain_tomorrow_is_captured(q):
    assert _named("rain_forecast", q, "when") == "jutro", q


@pytest.mark.parametrize(("q", "lang", "when"), [
    ("czy pojutrze będzie padać", "pl", "pojutrze"), ("czy będzie padać pojutrze", "pl", "pojutrze"),
    ("pojutrze deszcz", "pl", "pojutrze"), ("prognoza opadów na pojutrze", "pl", "pojutrze"),
    ("will it rain the day after tomorrow", "en", "the day after tomorrow"),
    ("will it rain tomorrow", "en", "tomorrow"),
])
def test_rain_the_day_after_is_captured(q, lang, when):
    assert _named("rain_forecast", q, "when", lang) == when, q


def test_rain_with_a_word_in_between_and_with_day_and_place():
    for q in ("czy będzie dzisiaj padać", "czy dzisiaj będzie padać", "czy będzie dziś padało", "czy teraz pada"):
        assert _matches("rain_forecast", q), q
    for q in ("mam padaczkę", "padam z nóg"):
        assert not _matches("rain_forecast", q), q
    for q in ("czy będzie padać pojutrze w Gdańsku", "czy pojutrze będzie padać w Gdańsku"):
        assert _named("rain_forecast", q, "when") == "pojutrze", q
        assert _named("rain_forecast", q, "place") == "Gdańsku", q
    assert _named("rain_forecast", "czy będzie padać w Gdańsku", "place") == "Gdańsku"


def test_rain_place_is_captured():
    assert _named("rain_forecast", "czy będzie padać w Gdańsku", "place") == "Gdańsku"
    assert _named("rain_forecast", "will it rain in London", "place", "en") == "London"


def test_ambient_listopadzie_does_not_fire_rain():
    # Live false positive 2026-07-13: a false wake transcribed TV speech and
    # "pad\w*" matched inside "listoPADzie" → an unprompted rain forecast.
    # The stems are now \b-anchored; mid-word hits must not match.
    for s in ("czy przeciwnika. Zasadę tę zastosowano w listopadzie 1918 roku",
              "spotkamy się w listopadzie w Warszawie",
              "wypadek na autostradzie w Gdańsku"):
        assert not _matches("rain_forecast", s), s


def test_general_weather_does_not_hijack_to_rain():
    # "jaka pogoda" / temperature go to weather_query, not rain_forecast.
    for q in ("jaka jest pogoda", "jaka pogoda w Krakowie", "jaka temperatura"):
        assert _matches("weather_query", q), q
        assert not _matches("rain_forecast", q), q


def test_weather_without_the_word_and_without_a_place():
    """Night review 2026-12-26: such a question went unanswered; the default
    location answers it."""
    for q in ("jaka dziś aura", "jaka będzie aura jutro", "ile jest stopni", "ile stopni",
              "jak jest na dworze", "co tam na zewnątrz", "czy jest zimno", "czy będzie jutro mróz"):
        assert _matches("weather_query", q), q
        assert not _matches("rain_forecast", q), q
    for q in ("how cold is it", "how many degrees", "what's it like outside", "is it cold outside"):
        assert _matches("weather_query", q, "en"), q
    # not weather: a word that only contains "aur"; heat somewhere that is not outside
    assert not _matches("weather_query", "restauracja jest otwarta")


def test_a_forecast_without_the_word_pogoda():
    for q in ("jaka prognoza na jutro", "prognoza na pojutrze", "jaka jest prognoza"):
        assert _matches("weather_query", q), q
        assert not _matches("rain_forecast", q), q
    assert _named("weather_query", "prognoza na jutro w Gdańsku", "place") == "Gdańsku"
    assert _named("weather_query", "prognoza na jutro w Gdańsku", "when") == "jutro"
    assert _named("weather_query", "jaka prognoza na pojutrze", "when") == "pojutrze"
    assert _matches("rain_forecast", "prognoza opadów na jutro")  # rain stays rain
    assert not _matches("weather_query", "is it hot in the oven", "en")


def _first(text: str, lang: str) -> tuple[str, dict[str, str]]:
    """The intent and slots of the first match over the whole file, as the router does."""
    data = yaml.safe_load(INTENTS.read_text(encoding="utf-8"))
    for intent in data["intents"]:
        for p in (intent.get("triggers") or {}).get(lang) or []:
            if m := re.search(p, text, re.IGNORECASE):
                return intent["name"], {k: v for k, v in m.groupdict().items() if v}
    return "", {}


@pytest.mark.parametrize(("q", "intent", "slots"), [
    ("set the volume to 40", "volume_set", {"value": "40"}),
    ("set volume 25 percent", "volume_set", {"value": "25"}),
    ("volume up", "volume_up", {}), ("turn the volume up", "volume_up", {}),
    ("louder", "volume_up", {}), ("volume higher please", "volume_up", {}),
    ("volume down", "volume_down", {}), ("quieter", "volume_down", {}),
    ("volume lower", "volume_down", {}),
])
def test_english_volume_to_a_number_is_not_louder(
        q: str, intent: str, slots: dict[str, str]) -> None:
    assert _first(q, "en") == (intent, slots)


@pytest.mark.parametrize(("q", "lang", "slots"), [
    ("jaka będzie pogoda jutro", "pl", {"when": "jutro"}),
    ("Jaka jutro pogoda?", "pl", {"when": "jutro"}),
    ("czy będzie jutro mróz", "pl", {"when": "jutro"}),
    ("czy jutro będzie zimno", "pl", {"when": "jutro"}),
    ("czy będzie ciepło jutro", "pl", {"when": "jutro"}),
    ("ile stopni będzie jutro", "pl", {"when": "jutro"}),
    ("ile będzie jutro stopni", "pl", {"when": "jutro"}),
    ("ile jutro będzie stopni", "pl", {"when": "jutro"}),
    ("jak będzie jutro na dworze", "pl", {"when": "jutro"}),
    ("jak jest jutro na zewnątrz", "pl", {"when": "jutro"}),
    ("jaka będzie aura jutro", "pl", {"when": "jutro"}),
    ("jaka będzie pogoda pojutrze", "pl", {"when": "pojutrze"}),
    ("jaka pogoda jutro w Gdańsku", "pl", {"when": "jutro", "place": "Gdańsku"}),
    ("Jaka jutro pogoda w Gdańsku?", "pl", {"when": "jutro", "place": "Gdańsku"}),
    ("jaka pogoda w Gdańsku jutro", "pl", {"when": "jutro", "place": "Gdańsku"}),
    ("pogoda w Nowym Sączu na jutro", "pl", {"when": "jutro", "place": "Nowym Sączu"}),
    ("jaka będzie jutro w Gdańsku pogoda", "pl", {"when": "jutro", "place": "Gdańsku"}),
    ("ile stopni będzie jutro w Gdańsku", "pl", {"when": "jutro", "place": "Gdańsku"}),
    ("czy będzie jutro mróz w Gdańsku", "pl", {"when": "jutro", "place": "Gdańsku"}),
    ("pogoda w Gdańsku pojutrze", "pl", {"when": "pojutrze", "place": "Gdańsku"}),
    ("what's the weather tomorrow", "en", {"when": "tomorrow"}),
    ("what's tomorrow's weather", "en", {"when": "tomorrow"}),
    ("how cold will it be tomorrow", "en", {"when": "tomorrow"}),
    ("will it be cold tomorrow?", "en", {"when": "tomorrow"}),
    ("how many degrees tomorrow", "en", {"when": "tomorrow"}),
    ("will it snow tomorrow", "en", {"when": "tomorrow"}),
    ("what's the weather the day after tomorrow", "en", {"when": "the day after tomorrow"}),
    ("what's the weather tomorrow in London", "en", {"when": "tomorrow", "place": "London"}),
    ("what's the weather in London tomorrow?", "en", {"when": "tomorrow", "place": "London"}),
    ("tomorrow's weather in London", "en", {"when": "tomorrow", "place": "London"}),
    ("how cold will it be in London tomorrow", "en", {"when": "tomorrow", "place": "London"}),
    ("weather in London the day after tomorrow", "en",
     {"when": "the day after tomorrow", "place": "London"}),
    # today: no day, the place as before
    ("jaka pogoda w Gdańsku", "pl", {"place": "Gdańsku"}),
    ("ile jest stopni", "pl", {}),
    ("what's the weather in London", "en", {"place": "London"}),
    ("how cold is it", "en", {}),
])
def test_weather_carries_the_day_and_the_place(q, lang, slots):
    assert _first(q, lang) == ("weather_query", slots)


@pytest.mark.parametrize(("q", "lang"), [
    ("czy jutro będzie padać", "pl"), ("czy będzie jutro deszcz", "pl"),
    ("czy jutro będzie padać w Gdańsku", "pl"), ("jaka pogoda jutro, czy będzie padać", "pl"),
    ("will it rain tomorrow", "en"), ("do I need an umbrella tomorrow", "en"),
])
def test_rain_tomorrow_stays_rain(q, lang):
    assert _first(q, lang)[0] == "rain_forecast"


def test_talk_about_tomorrow_is_not_weather():
    for q in ("jutro idziemy na dworzec", "jutro będziemy na dworze", "co robimy jutro"):
        assert not _matches("weather_query", q), q
    for q in ("remind me tomorrow", "see you in London tomorrow"):
        assert not _matches("weather_query", q, "en"), q


# -- news: "jakie wieści?" fell through to LLM chat (2026-07-13) --------------
@pytest.mark.parametrize("q", [
    "Jessica? Jakie wieści?",            # the exact live transcript that missed
    "jakie są wieści",
    "co w wiadomościach",
    "co słychać",
    "co na świecie",
    "aktualności",
])
def test_news_questions_fire_news_brief(q):
    assert _matches("news_brief", q)


@pytest.mark.parametrize("q", ["what's the news", "any headlines", "what's happening"])
def test_english_news_questions_fire_news_brief(q):
    assert _matches("news_brief", q, lang="en")


@pytest.mark.parametrize("q", [
    "jak sport",
    "Jak tam sport?",
    "wiadomości sportowe",
    "sportowe wieści",
    "co w sporcie",
])
def test_sport_questions_fire_sport_brief(q):
    assert _matches("sport_brief", q)


@pytest.mark.parametrize("q", ["sports news", "how's sport", "how is the sport"])
def test_english_sport_questions_fire_sport_brief(q):
    assert _matches("sport_brief", q, lang="en")


def test_sport_brief_is_ordered_before_news_brief():
    """First match wins in the router (intent.rs) — the generic news patterns
    ("wiadomości…") must not swallow "wiadomości sportowe"."""
    import yaml as _yaml
    names = [i["name"] for i in _yaml.safe_load(INTENTS.read_text(encoding="utf-8"))["intents"]]
    assert names.index("sport_brief") < names.index("news_brief")


def test_plain_news_does_not_fire_sport():
    assert not _matches("sport_brief", "jakie są wieści")
    assert not _matches("sport_brief", "co nowego w wiadomościach")
    assert not _matches("sport_brief", "jaki sport lubisz")  # question to the brain, not a brief


# -- radio stop: whisper drops the "s" of "stop" over a loud radio (2026-07-21)
@pytest.mark.parametrize("cmd", [
    "Jessica, stop.",       # clean hearing — worked all along
    "Jessica, top!",        # the live mis-hearings that fell through to chat
    "Jessica. Top.",
    "Wszystkie. Top.",
])
def test_stop_survives_s_drop(cmd):
    assert _matches("radio_stop", cmd)


@pytest.mark.parametrize("cmd", ["stop", "top", "stop the music"])
def test_english_stop_survives_s_drop(cmd):
    assert _matches("radio_stop", cmd, lang="en")


def test_laptop_does_not_stop_radio():
    # \b keeps the s?top stem from firing mid-word.
    assert not _matches("radio_stop", "podaj mi laptopa z biurka")
    assert not _matches("radio_stop", "hand me the laptop", lang="en")


# -- track nav: whisper's trailing punctuation broke the ^…$ anchors (2026-07-27)
@pytest.mark.parametrize("cmd", [
    "Jessica, następny.",   # the live transcript that fell through to LLM chat
    "Jessica? Następny.",   # "?" after the wake word broke the [\s,]+ prefix
    "Jessica, następny!",
    "następny.",
])
def test_next_survives_whisper_punctuation(cmd):
    assert _matches("music_next", cmd)


@pytest.mark.parametrize("cmd", ["Jessica, poprzedni.", "Jessica? Poprzedni.", "poprzedni."])
def test_prev_survives_whisper_punctuation(cmd):
    assert _matches("music_prev", cmd)


# -- shuffle + now-playing (2026-07-27) ----------------------------------------
@pytest.mark.parametrize("cmd", [
    "Jessica, tasuj.", "Jessica, przetasuj!", "przetasuj", "pomieszaj utwory",
    "Jessica? Tasuj.",
])
def test_shuffle_commands_match(cmd):
    assert _matches("music_shuffle", cmd)


def test_shuffle_stays_whole_utterance():
    # Anchored like track nav — a keyword buried in ambient prose must not fire.
    assert not _matches("music_shuffle", "musisz przetasować karty zanim zaczniemy grę")


@pytest.mark.parametrize("cmd", [
    "co teraz gra?", "Jessica, co gra?", "co to za piosenka", "jaki to utwór",
    "co leci teraz",
])
def test_now_playing_questions_match(cmd):
    assert _matches("music_now_playing", cmd)


@pytest.mark.parametrize("cmd", ["shuffle", "shuffle the queue"])
def test_english_shuffle_matches(cmd):
    assert _matches("music_shuffle", cmd, lang="en")


@pytest.mark.parametrize("cmd", ["what's playing", "what song is this"])
def test_english_now_playing_matches(cmd):
    assert _matches("music_now_playing", cmd, lang="en")


# -- voice memos (2026-07-29) --------------------------------------------------
@pytest.mark.parametrize("cmd", [
    "Jessica, nagraj notatkę.", "nagraj notatkę głosową", "zostaw wiadomość",
    "zapisz notatkę",
])
def test_voice_memo_record_matches(cmd):
    assert _matches("voice_memo_record", cmd)


def test_inline_note_content_still_goes_to_remember(cmd="zapisz notatkę o zakupach"):
    # Content given inline is a TEXT note, not a dictation session.
    assert not _matches("voice_memo_record", cmd)
    assert _matches("remember_note", cmd)


def test_zapamietaj_stays_remember():
    assert not _matches("voice_memo_record", "zapamiętaj, że kod do bramy to cztery")
    assert _matches("remember_note", "zapamiętaj, że kod do bramy to cztery")


@pytest.mark.parametrize("cmd", ["record a voice note", "leave a message"])
def test_english_voice_memo_record_matches(cmd):
    assert _matches("voice_memo_record", cmd, lang="en")


@pytest.mark.parametrize("cmd", [
    "odtwórz notatki", "Jessica, odtwórz moje nagrania.", "puść notatki głosowe",
    # whisper-small near-misses observed live 2026-08-10 (node-local ASR):
    "Jessica, otwórz notatki.", "Jessica, odtwórz nadatki.",
])
def test_voice_memo_play_matches(cmd):
    assert _matches("voice_memo_play", cmd)


def test_memo_play_does_not_hijack_music():
    # "puść muzykę / trójkę" must stay music/radio.
    assert not _matches("voice_memo_play", "puść muzykę")
    assert not _matches("voice_memo_play", "puść trójkę")
    # the fuzzy verb/noun must not turn bare "otwórz …" into memo playback
    assert not _matches("voice_memo_play", "otwórz okno")


def test_play_found_recording_matches():
    assert _matches("voice_memo_play_last", "odtwórz nagranie")
    assert _matches("voice_memo_play_last", "Jessica, odtwórz to nagranie.")


@pytest.mark.parametrize("cmd,query", [
    ("co zapisałem o filtrze do wody", "filtrze do wody"),
    ("co nagrałam o zakupach?", "zakupach?"),
    ("znajdź w notatkach kod do bramy", "kod do bramy"),
])
def test_memory_search_matches_and_captures(cmd, query):
    assert _matches("memory_search", cmd)
    got = _named("memory_search", cmd, "query")
    assert got is not None and got.rstrip(".?!") == query.rstrip(".?!")


def test_memory_search_does_not_steal_library_search():
    # bare "znajdź coś spokojnego" stays a library search
    assert not _matches("memory_search", "znajdź coś spokojnego")
    assert _matches("library_search", "znajdź coś spokojnego")


@pytest.mark.parametrize("cmd", ["play my voice notes", "what did i save about the gate code",
                                 "search my notes for wifi"])
def test_english_memory_ux_matches(cmd):
    assert (_matches("voice_memo_play", cmd, lang="en")
            or _matches("memory_search", cmd, lang="en"))


# -- memory management (2026-08-04) --------------------------------------------
@pytest.mark.parametrize("cmd", [
    "ile mam notatek", "Jessica, ile mam nagrań?", "ile mam wspomnień",
])
def test_memory_count_matches(cmd):
    assert _matches("memory_count", cmd)


@pytest.mark.parametrize("cmd", [
    "usuń ostatnią notatkę", "Jessica, usuń ostatnie nagranie.", "skasuj notatkę",
])
def test_memory_delete_last_matches(cmd):
    assert _matches("memory_delete_last", cmd)


def test_ambient_usunalem_does_not_delete():
    # Past-tense narration must not fire deletion; nor content after the noun.
    assert not _matches("memory_delete_last", "usunąłem notatkę z lodówki wczoraj")
    assert not _matches("memory_delete_last", "usuń notatkę o zakupach z listy")


@pytest.mark.parametrize("cmd", ["how many notes do i have", "delete the last recording"])
def test_english_memory_management_matches(cmd):
    assert (_matches("memory_count", cmd, lang="en")
            or _matches("memory_delete_last", cmd, lang="en"))


# -- bare "dżesika, nagraj" opens the memo dialog (2026-08-04) -----------------
@pytest.mark.parametrize("cmd", [
    "Jessica, nagraj.", "nagraj", "Jessica? Nagraj!", "dżesika nagraj",
])
def test_bare_nagraj_opens_memo_dialog(cmd):
    assert _matches("voice_memo_record", cmd)


def test_nagraj_with_content_words_does_not_collide():
    # "nagraj" followed by anything that isn't the memo noun is NOT the bare
    # command — it stays unmatched here (falls to the LLM, which can clarify).
    assert not _matches("voice_memo_record", "nagraj mi przypomnienie na jutro")


@pytest.mark.parametrize("q", [
    "jakie komendy",
    "Jakie są komendy?",
    "jakie znasz polecenia",
    "lista komend",
    "wymień komendy",
])
def test_command_list_questions_fire_list_commands(q):
    assert _matches("list_commands", q)


@pytest.mark.parametrize("q", ["what commands", "list commands", "what commands do you know"])
def test_english_command_list_fires_list_commands(q):
    assert _matches("list_commands", q, lang="en")


# -- alarms (user request 2026-08-21): set / wake-me / list / cancel ----------
@pytest.mark.parametrize("q", [
    "obudź mnie o 7:00",
    "Obudź mnie jutro o 6:30",
    "przypomnij mi o 15:00 o spotkaniu",
    "ustaw budzik na 8:00",
])
def test_alarm_set_fires_add_reminder(q):
    assert _matches("add_reminder", q)


@pytest.mark.parametrize("q", [
    "jakie alarmy",
    "jakie mam alarmy",
    "jakie budziki",
    "jakie mam przypomnienia",
])
def test_alarm_list_fires_list_reminders(q):
    assert _matches("list_reminders", q)


@pytest.mark.parametrize("q", [
    "skasuj alarm",
    "skasuj alarm o 7:00",
    "usuń budzik",
    "odwołaj przypomnienie o 15:00",
    "wyłącz alarm",
    "anuluj budzik",
    "usuń przypomnienie o herbacie",
    "usuń wszystkie przypomnienia",
    "skasuj wszystkie alarmy",
])
def test_alarm_cancel_fires_reminder_delete(q):
    assert _matches("reminder_delete", q)


def test_cancel_all_reminders_is_told_from_cancel_one():
    from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.command_index import IntentMatcher
    matcher = IntentMatcher(yaml.safe_load(INTENTS.read_text(encoding="utf-8"))["intents"])
    for q, lang in [("usuń wszystkie przypomnienia", "pl"), ("delete all reminders", "en"),
                    ("cancel all of the alarms", "en")]:
        name, params = matcher.match(q, lang)
        assert name == "reminder_delete" and params.get("all"), q
    for q, lang in [("usuń przypomnienie o herbacie", "pl"), ("delete the reminder about tea", "en")]:
        name, params = matcher.match(q, lang)
        assert name == "reminder_delete" and not params.get("all"), q
        assert params["text"].strip() in {"o herbacie", "about tea"}


def _routed(q: str, lang: str) -> tuple[str, dict[str, str]]:
    from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.command_index import IntentMatcher
    hit = IntentMatcher(yaml.safe_load(INTENTS.read_text(encoding="utf-8"))["intents"]).match(q, lang)
    assert hit is not None, q
    return hit


@pytest.mark.parametrize(("q", "lang", "every"), [
    ("usuń moje przypomnienia", "pl", False),
    ("skasuj moje alarmy", "pl", False),
    ("usuń wszystkie moje przypomnienia", "pl", True),
    ("skasuj wszystkie moje alarmy", "pl", True),
    ("delete my reminders", "en", False),
    ("cancel all my alarms", "en", True),
    ("delete all of my reminders", "en", True),
])
def test_cancelling_my_reminders_does_not_list_them(q, lang, every):
    name, params = _routed(q, lang)
    assert name == "reminder_delete" and bool(params.get("all")) is every


@pytest.mark.parametrize(("q", "lang"), [
    ("przypomnij mi za 10 minut odwołaj alarm", "pl"),
    ("przypomnij mi, odwołaj alarm o ósmej", "pl"),
    ("Przypomnij: odwołaj alarm o ósmej", "pl"),
    ("przypomnij mi jutro o 8 skasuj moje alarmy", "pl"),
    ("remind me at 8 to cancel the alarm", "en"),
    ("remind me, cancel my alarms at 8", "en"),
])
def test_a_reminder_to_cancel_something_cancels_nothing(q, lang):
    assert _routed(q, lang)[0] == "add_reminder"


@pytest.mark.parametrize(("q", "lang"), [
    ("moje przypomnienia", "pl"),
    ("Dżesika, moje alarmy", "pl"),
    ("jakie są moje przypomnienia", "pl"),
    ("pokaż mi wszystkie moje przypomnienia", "pl"),
    ("Przeczytaj moje przypomnienia.", "pl"),
    ("my reminders", "en"),
    ("what are my alarms", "en"),
    ("read me all of my reminders", "en"),
    # Of one day; blazend-nlu reads it from the whole sentence.
    ("jakie mam przypomnienia na jutro", "pl"),
    ("co mam zaplanowane na piątek", "pl"),
    ("what reminders do I have for tomorrow", "en"),
    ("jakie mam przypomnienia na jutro rano", "pl"),
    ("co mam na dziś wieczorem", "pl"),
    ("what reminders do I have tomorrow evening", "en"),
    ("what reminders do I have this afternoon", "en"),
    ("what alarms do I have tonight", "en"),
])
def test_asking_for_my_reminders_lists_them(q, lang):
    assert _routed(q, lang)[0] == "list_reminders"


@pytest.mark.parametrize("q", ["wake me up at 7am", "cancel the alarm", "delete reminder at 3pm"])
def test_english_alarm_commands(q):
    assert (_matches("add_reminder", q, "en") or _matches("reminder_delete", q, "en"))


def test_alarm_cancel_does_not_hijack_others():
    assert not _matches("reminder_delete", "obudź się")           # wake_up intent
    assert not _matches("reminder_delete", "wyłącz radio")        # radio_stop
    assert not _matches("reminder_delete", "usuń ostatnią notatkę")  # memory_delete_last
    assert not _matches("add_reminder", "obudź się")


# -- voice_learn: the wake-name prefix is OPTIONAL and matches the form ASR
# actually writes ("Dżesika"/"Jessica") — a mandatory "(jess|jessico)" prefix
# made "naucz się mojego głosu" dead in practice (2026-08-27).
@pytest.mark.parametrize("q", [
    "naucz się mojego głosu",
    "Dżesika, naucz się mojego głosu.",
    "dżesika naucz się mojego głosu",
    "Jessica, naucz się mojego głosu",
    "jessico, naucz sie mojego glosu",
])
def test_voice_learn_fires_with_and_without_wake_name(q):
    assert _matches("voice_learn", q)


@pytest.mark.parametrize("q", ["learn my voice", "Jessica, learn my voice"])
def test_voice_learn_english(q):
    assert _matches("voice_learn", q, "en")


def test_voice_learn_ignores_ambient_speech():
    assert not _matches("voice_learn", "nauczyłem się wczoraj nowego wiersza")
    assert not _matches("voice_learn", "ona uczy się głosek z dzieckiem")


@pytest.mark.parametrize("q", [
    "co o mnie wiesz",
    "Dżesika, co wiesz o mnie?",
])
def test_privacy_intent_fires_without_prefix_too(q):
    assert _matches("privacy_what_do_you_know", q)


@pytest.mark.parametrize(("q", "lang", "kind"), [
    ("ustaw alarm za dziesięć minut", "pl", "alarm"),
    ("nastaw budzik na siódmą", "pl", "budzik"),
    ("dodaj spotkanie jutro o 9", "pl", "spotkanie"),
    ("przypomnij mi za godzinę o praniu", "pl", None),
    ("set an alarm in ten minutes", "en", "alarm"),
    ("add a meeting tomorrow at 9", "en", "meeting"),
    ("remind me in an hour about the laundry", "en", None),
])
def test_add_reminder_names_what_is_added(q, lang, kind):
    name, params = _routed(q, lang)
    assert name == "add_reminder" and params.get("kind") == kind


def _first_groups(name: str, text: str, lang: str = "pl") -> dict[str, str | None]:
    """The groups of the first trigger that matches — what blazend-nlu sends."""
    for p in _triggers(name, lang):
        if m := p.search(text):
            return m.groupdict()
    raise AssertionError(f"no {name} trigger matches {text!r}")


def test_a_train_is_not_rain():
    for q in ("the train in London was late", "training in Berlin tomorrow"):
        assert not _matches("rain_forecast", q, "en"), q


def test_falling_down_at_home_is_not_rain():
    for q in ("w domu wczoraj padłem ze zmęczenia", "w pracy padam z nóg", "w Gdańsku padł rekord"):
        assert not _matches("rain_forecast", q), q


@pytest.mark.parametrize(("q", "lang", "place", "when"), [
    ("czy w Nowym Sączu będzie padać", "pl", "Nowym Sączu", None),
    ("czy w Gdańsku pada", "pl", "Gdańsku", None),
    ("czy w Gdańsku będzie dzisiaj padać", "pl", "Gdańsku", None),
    ("czy jutro w Gdańsku będzie padać", "pl", "Gdańsku", "jutro"),
    ("czy w Gdańsku będzie jutro padać", "pl", "Gdańsku", "jutro"),
    ("czy w Gdańsku będzie padać jutro", "pl", "Gdańsku", "jutro"),
    ("czy w Gdańsku będzie padało pojutrze", "pl", "Gdańsku", "pojutrze"),
    ("czy w Zielonej Górze pojutrze będzie padać", "pl", "Zielonej Górze", "pojutrze"),
    ("czy będzie padać w Gdańsku jutro", "pl", "Gdańsku", "jutro"),
    ("czy będzie padać jutro w Gdańsku", "pl", "Gdańsku", "jutro"),
    ("czy będzie padać w Gdańsku", "pl", "Gdańsku", None),
    ("will it rain in Gdansk tomorrow", "en", "Gdansk", "tomorrow"),
    ("will it rain the day after tomorrow in New York", "en", "New York", "the day after tomorrow"),
    ("will it rain in Gdansk", "en", "Gdansk", None),
])
def test_rain_place_wherever_it_stands(q, lang, place, when):
    got = _first_groups("rain_forecast", q, lang)
    assert got.get("place") == place and got.get("when") == when, (q, got)


_WEEKDAY_QUESTIONS = [
    # rain, the day alone
    ("czy w sobotę będzie padać", "pl", "rain_forecast", None, "sobotę"),
    ("Czy będzie padać w piątek?", "pl", "rain_forecast", None, "piątek"),
    ("czy będzie w sobotę padało", "pl", "rain_forecast", None, "sobotę"),
    ("czy we wtorek pada", "pl", "rain_forecast", None, "wtorek"),
    ("czy bedzie padac w srode", "pl", "rain_forecast", None, "srode"),
    ("czy będzie padać w tę sobotę", "pl", "rain_forecast", None, "sobotę"),
    ("czy będzie padać sobota", "pl", "rain_forecast", None, "sobota"),
    ("prognoza opadów na niedzielę", "pl", "rain_forecast", None, "niedzielę"),
    ("czy w poniedziałek wziąć parasol", "pl", "rain_forecast", None, "poniedziałek"),
    ("czy będzie deszcz w czwartek", "pl", "rain_forecast", None, "czwartek"),
    # rain, the day and the city in every order
    ("czy w sobotę w Gdańsku będzie padać", "pl", "rain_forecast", "Gdańsku", "sobotę"),
    ("czy w Gdańsku w sobotę będzie padać", "pl", "rain_forecast", "Gdańsku", "sobotę"),
    ("czy w Gdańsku będzie w sobotę padać", "pl", "rain_forecast", "Gdańsku", "sobotę"),
    ("czy w sobotę będzie w Nowym Sączu padać", "pl", "rain_forecast", "Nowym Sączu", "sobotę"),
    ("czy w sobotę będzie padać w Gdańsku", "pl", "rain_forecast", "Gdańsku", "sobotę"),
    ("czy w Gdańsku będzie padać w sobotę", "pl", "rain_forecast", "Gdańsku", "sobotę"),
    ("czy będzie padać w Gdańsku w niedzielę", "pl", "rain_forecast", "Gdańsku", "niedzielę"),
    ("czy będzie padać w niedzielę w Zielonej Górze?", "pl", "rain_forecast", "Zielonej Górze", "niedzielę"),
    ("czy będzie padać w Gdańsku w niedzielę rano", "pl", "rain_forecast", "Gdańsku", "niedzielę"),
    # weather
    ("jaka pogoda w piątek", "pl", "weather_query", None, "piątek"),
    ("jaka w piątek będzie pogoda", "pl", "weather_query", None, "piątek"),
    ("ile stopni będzie w niedzielę", "pl", "weather_query", None, "niedzielę"),
    ("ile będzie w niedzielę stopni", "pl", "weather_query", None, "niedzielę"),
    ("czy w środę będzie zimno", "pl", "weather_query", None, "środę"),
    ("jak będzie w sobotę na dworze", "pl", "weather_query", None, "sobotę"),
    ("prognoza na sobotę", "pl", "weather_query", None, "sobotę"),
    ("jaka będzie pogoda w sobotę w Gdańsku", "pl", "weather_query", "Gdańsku", "sobotę"),
    ("jaka pogoda w Gdańsku w sobotę?", "pl", "weather_query", "Gdańsku", "sobotę"),
    ("pogoda w Nowym Sączu na wtorek", "pl", "weather_query", "Nowym Sączu", "wtorek"),
    ("prognoza na sobotę w Gdańsku", "pl", "weather_query", "Gdańsku", "sobotę"),
    ("jaka w sobotę w Gdańsku będzie pogoda", "pl", "weather_query", "Gdańsku", "sobotę"),
    ("jaka w Gdańsku w sobotę będzie pogoda", "pl", "weather_query", "Gdańsku", "sobotę"),
    ("jaka w Gdańsku będzie pogoda w sobotę", "pl", "weather_query", "Gdańsku", "sobotę"),
    ("w sobotę jaka będzie pogoda w Gdańsku", "pl", "weather_query", "Gdańsku", "sobotę"),
    ("ile w sobotę będzie stopni w Gdańsku", "pl", "weather_query", "Gdańsku", "sobotę"),
    ("ile w sobotę w Gdańsku będzie stopni", "pl", "weather_query", "Gdańsku", "sobotę"),
    ("ile w Gdańsku w sobotę będzie stopni", "pl", "weather_query", "Gdańsku", "sobotę"),
    ("czy w Gdańsku będzie zimno w sobotę", "pl", "weather_query", "Gdańsku", "sobotę"),
    # English
    ("will it rain on Saturday", "en", "rain_forecast", None, "Saturday"),
    ("on Saturday will it rain", "en", "rain_forecast", None, "Saturday"),
    ("do I need an umbrella on Monday", "en", "rain_forecast", None, "Monday"),
    ("will it rain in Gdansk on Friday", "en", "rain_forecast", "Gdansk", "Friday"),
    ("will it rain in New York this Friday?", "en", "rain_forecast", "New York", "Friday"),
    ("will it rain on Friday in Gdansk", "en", "rain_forecast", "Gdansk", "Friday"),
    ("on Friday in Gdansk will it rain", "en", "rain_forecast", "Gdansk", "Friday"),
    ("in Gdansk on Friday will it rain", "en", "rain_forecast", "Gdansk", "Friday"),
    ("in Gdansk will it rain on Friday", "en", "rain_forecast", "Gdansk", "Friday"),
    ("on Friday will it rain in Gdansk", "en", "rain_forecast", "Gdansk", "Friday"),
    ("what's the weather on Friday", "en", "weather_query", None, "Friday"),
    ("what's Friday's weather", "en", "weather_query", None, "Friday"),
    ("how cold will it be on Wednesday", "en", "weather_query", None, "Wednesday"),
    ("weather in London on Sunday", "en", "weather_query", "London", "Sunday"),
    ("how cold will it be in London on Tuesday", "en", "weather_query", "London", "Tuesday"),
    ("what's the weather on Sunday in London?", "en", "weather_query", "London", "Sunday"),
    ("on Sunday in London what's the weather", "en", "weather_query", "London", "Sunday"),
    ("in London on Sunday what's the weather", "en", "weather_query", "London", "Sunday"),
    ("in London what's the weather on Sunday", "en", "weather_query", "London", "Sunday"),
    ("Thursday's weather in London", "en", "weather_query", "London", "Thursday"),
    # "jutro" is the asked day, whatever else is planned for the weekday
    ("czy jutro będzie padać bo w sobotę jadę", "pl", "rain_forecast", None, "jutro"),
    ("czy będzie padać jutro bo w sobotę jadę", "pl", "rain_forecast", None, "jutro"),
    ("will it rain tomorrow because on Friday I drive", "en", "rain_forecast", None, "tomorrow"),
    ("tomorrow will it rain or on Friday", "en", "rain_forecast", None, "tomorrow"),
    ("what's the weather tomorrow because on Friday I drive", "en", "weather_query", None, "tomorrow"),
]


@pytest.mark.parametrize(("q", "lang", "intent", "place", "when"), _WEEKDAY_QUESTIONS)
def test_a_weekday_is_carried_with_and_without_a_place(q, lang, intent, place, when):
    name, slots = _first(q, lang)
    assert (name, slots.get("place"), slots.get("when")) == (intent, place, when)


def test_a_time_next_to_the_weekday_is_no_city():
    from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.weather import names_a_place
    for q in ("czy w sobotę w nocy będzie padać", "czy będzie padać w sobotę w nocy",
              "czy będzie padać w nocy w sobotę", "czy będzie padać w sobotę i w niedzielę",
              "jaka pogoda w sobotę i w niedzielę"):
        slots = _first(q, "pl")[1]
        assert slots["when"] in ("sobotę", "niedzielę") and not names_a_place(slots.get("place")), (q, slots)
    slots = _first("jaka pogoda jutro bo w sobotę jadę", "pl")[1]
    assert slots["when"] == "jutro" and not names_a_place(slots.get("place")), slots


@pytest.mark.parametrize(("q", "lang"), [
    ("w sobotę jedziemy do babci", "pl"), ("w piątek w pracy był wypadek", "pl"),
    ("w sobotę w Gdańsku jest koncert", "pl"), ("co robimy w sobotę", "pl"), ("czy w sobotę jest mecz", "pl"),
    ("ile w sobotę będzie osób", "pl"), ("w niedzielę będziemy na dworze", "pl"),
    ("co w sobotę robimy na dworze", "pl"), ("jak w sobotę będzie ciepło to pojedziemy", "pl"),
    ("w listopadzie w sobotę byliśmy w Warszawie", "pl"), ("sobota", "pl"), ("w środę na zewnątrz stał rower", "pl"),
    ("on Friday we met", "en"), ("see you in London on Friday", "en"), ("what are we doing on Saturday", "en"),
    ("on Friday we take the train", "en"), ("is it Friday", "en"), ("Sunday", "en"),
])
def test_a_weekday_alone_is_no_weather_question(q, lang):
    assert not _matches("weather_query", q, lang), q
    assert not _matches("rain_forecast", q, lang), q


# The words after the command reach the time parser whole (blazend-nlu, 2026-12-25).
@pytest.mark.parametrize(("q", "lang", "intent", "text"), [
    ("przypomnij mi 31 grudnia o dziewiątej o lekach", "pl", "add_reminder", "31 grudnia o dziewiątej o lekach"),
    ("ustaw budzik na pierwszego stycznia na ósmą", "pl", "add_reminder", "na pierwszego stycznia na ósmą"),
    ("przypomnij mi 3.02 o 8 o lekach", "pl", "add_reminder", "3.02 o 8 o lekach"),
    ("przypomnij mi za tydzień w piątek o 9 o lekach", "pl", "add_reminder", "za tydzień w piątek o 9 o lekach"),
    ("obudź mnie 5 stycznia o 6", "pl", "add_reminder", "obudź mnie 5 stycznia o 6"),
    ("skasuj przypomnienie na 31 grudnia", "pl", "reminder_delete", "na 31 grudnia"),
    ("usuń budzik pierwszego stycznia o ósmej", "pl", "reminder_delete", "pierwszego stycznia o ósmej"),
    ("remind me on December 31st at nine about the pills", "en", "add_reminder",
     "on December 31st at nine about the pills"),
    ("set an alarm for January first at eight", "en", "add_reminder", "for January first at eight"),
    ("remind me on 3 February at 8 about the pills", "en", "add_reminder", "on 3 February at 8 about the pills"),
    ("remind me in a week on Friday at 9 about the pills", "en", "add_reminder",
     "in a week on Friday at 9 about the pills"),
    ("wake me up on January 5th at 6", "en", "add_reminder", "wake me up on January 5th at 6"),
    ("cancel the reminder for December 31st", "en", "reminder_delete", "for December 31st"),
    ("delete the alarm on January first at eight", "en", "reminder_delete", "on January first at eight"),
    ("usuń przypomnienia na jutro", "pl", "reminder_delete", "na jutro"),
    ("skasuj budzik na piątek", "pl", "reminder_delete", "na piątek"),
    ("usuń wszystkie przypomnienia na jutro", "pl", "reminder_delete", "na jutro"),
    ("skasuj przypomnienie na jutro o lekach", "pl", "reminder_delete", "na jutro o lekach"),
    ("skasuj budzik na jutro rano", "pl", "reminder_delete", "na jutro rano"),
    ("usuń przypomnienie na jutro wieczorem", "pl", "reminder_delete", "na jutro wieczorem"),
    ("skasuj przypomnienie na dziś po południu", "pl", "reminder_delete", "na dziś po południu"),
    ("skasuj przypomnienie w piątek rano", "pl", "reminder_delete", "w piątek rano"),
    ("skasuj przypomnienie w nocy", "pl", "reminder_delete", "w nocy"),
    ("cancel the alarm for tomorrow morning", "en", "reminder_delete", "for tomorrow morning"),
    ("cancel the reminder this afternoon", "en", "reminder_delete", "this afternoon"),
    ("cancel all reminders for tonight", "en", "reminder_delete", "for tonight"),
    ("delete the reminders for tomorrow", "en", "reminder_delete", "for tomorrow"),
    ("cancel the alarm on Friday", "en", "reminder_delete", "on Friday"),
    ("delete all reminders for tomorrow", "en", "reminder_delete", "for tomorrow"),
    ("przypomnij mi w przyszłym tygodniu w piątek o 9 o lekach", "pl", "add_reminder",
     "w przyszłym tygodniu w piątek o 9 o lekach"),
    ("ustaw budzik w następnym tygodniu we wtorek na 9", "pl", "add_reminder", "w następnym tygodniu we wtorek na 9"),
    ("przypomnij mi 31 grudzień o 9 o lekach", "pl", "add_reminder", "31 grudzień o 9 o lekach"),
    ("przypomnij mi pierwszego o 9 zapłacić czynsz", "pl", "add_reminder", "pierwszego o 9 zapłacić czynsz"),
    ("remind me next week on Friday at 9 about the pills", "en", "add_reminder",
     "next week on Friday at 9 about the pills"),
    ("remind me on the 1st at 9 to pay the rent", "en", "add_reminder", "on the 1st at 9 to pay the rent"),
])
def test_calendar_dates_reach_the_reminder_commands(q, lang, intent, text):
    name, params = _routed(q, lang)
    assert (name, params["text"].strip()) == (intent, text)
