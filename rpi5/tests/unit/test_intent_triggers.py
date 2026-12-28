"""Regression guard for the intent triggers of ``configs/intents/system.yaml``.

2026-07-10: a false wake let ambient room speech reach the NLU, and bare-keyword
track-nav triggers (`\\b(poprzedni\\w*|…)\\b.*`) matched a keyword buried in an
unrelated sentence — so "…z poprzedniej rodziny…" fired `music_prev` and started
music. Every sentence below is its own case: real commands must reach their
intent, ambient speech must not match.
"""
from __future__ import annotations

from functools import cache
from pathlib import Path

import pytest
import yaml

from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.command_index import IntentMatcher

REPO = Path(__file__).resolve().parents[3]
INTENTS = REPO / "configs" / "intents" / "system.yaml"


@cache
def _matcher(lang: str) -> IntentMatcher:
    """The router over the triggers of ONE language: a sentence the other
    language's patterns would catch does not count."""
    intents = yaml.safe_load(INTENTS.read_text(encoding="utf-8"))["intents"]
    return IntentMatcher([{"name": i["name"], "triggers": {lang: i["triggers"][lang]}}
                          for i in intents])


def _route(text: str, lang: str, only: str | None = None) -> tuple[str, dict[str, str]]:
    """The intent and the non-empty slots of the first match in file order
    (first match wins, like the Rust router); ``only`` asks a single intent."""
    if only is not None:
        assert any(name == only for name, _ in _matcher(lang)._intents), only
    hit = _matcher(lang).match(text, lang, only={only} if only else None)
    return (hit[0], {k: v for k, v in hit[1].items() if v}) if hit else ("", {})


def _cases(table: dict[tuple[str, str], list[str]]) -> list[tuple[str, str, str]]:
    return [(intent, lang, q) for (intent, lang), qs in table.items() for q in qs]


# -- sentences that must reach their intent ------------------------------------
_COMMANDS = {
    # track nav: whisper's trailing punctuation broke the ^…$ anchors, "?" after the
    # wake word broke the [\s,]+ prefix (2026-07-27)
    ("music_prev", "pl"): [
        "poprzedni", "poprzedni utwór", "cofnij", "wstecz", "Jessica, poprzedni",
        "dżesiko poprzedni utwór", "Jessica, poprzedni.", "Jessica? Poprzedni.", "poprzedni."],
    ("music_next", "pl"): [
        "następny", "następny utwór", "dalej", "pomiń", "coś innego", "zagraj coś innego",
        "kolejny kawałek", "Jessica, następny", "dżesika następny utwór",
        "Jessica, następny.",   # the live transcript that fell through to LLM chat
        "Jessica? Następny.", "Jessica, następny!", "następny."],
    ("music_prev", "en"): ["previous", "go back"],
    ("music_next", "en"): ["next", "skip"],
    ("music_shuffle", "pl"): ["Jessica, tasuj.", "Jessica, przetasuj!", "przetasuj",
                              "pomieszaj utwory", "Jessica? Tasuj."],
    ("music_shuffle", "en"): ["shuffle", "shuffle the queue"],
    ("music_now_playing", "pl"): ["co teraz gra?", "Jessica, co gra?", "co to za piosenka",
                                  "jaki to utwór", "co leci teraz"],
    ("music_now_playing", "en"): ["what's playing", "what song is this"],
    # radio stop: whisper drops the "s" of "stop" over a loud radio (2026-07-21)
    ("radio_stop", "pl"): [
        "Jessica, stop.",       # clean hearing — worked all along
        "Jessica, top!",        # the live mis-hearings that fell through to chat
        "Jessica. Top.",
        "Wszystkie. Top."],
    ("radio_stop", "en"): ["top", "stop the music"],
    # rain_forecast owns rain questions; weather_query keeps general weather
    ("rain_forecast", "pl"): [
        "czy będzie padać", "czy będzie padać?", "kiedy będzie padać", "będzie deszcz",
        "opady dzisiaj", "czy wziąć parasol", "czy potrzebuję parasola",
        "czy będzie dzisiaj padać", "czy dzisiaj będzie padać", "czy będzie dziś padało",
        "czy teraz pada", "prognoza opadów na jutro",
        "czy będzie jutro deszcz", "czy jutro będzie padać w Gdańsku",
        "jaka pogoda jutro, czy będzie padać"],
    ("rain_forecast", "en"): ["will it rain", "is it going to rain", "when will it rain",
                              "do I need an umbrella", "is it raining",
                              "do I need an umbrella tomorrow"],
    ("weather_query", "pl"): [
        "jaka jest pogoda", "jaka pogoda w Krakowie", "jaka temperatura",
        # without the word and without a place these went unanswered (night review
        # 2026-12-26); the default location answers them
        "jaka dziś aura", "ile stopni", "jak jest na dworze", "co tam na zewnątrz",
        "czy jest zimno",
        # a forecast without the word "pogoda"
        "jaka prognoza na jutro", "prognoza na pojutrze", "jaka jest prognoza"],
    ("weather_query", "en"): ["how many degrees", "what's it like outside", "is it cold outside"],
    # "jakie wieści?" fell through to LLM chat (2026-07-13)
    ("news_brief", "pl"): [
        "Jessica? Jakie wieści?",            # the exact live transcript that missed
        "jakie są wieści", "co w wiadomościach", "co słychać", "co na świecie", "aktualności",
        "jakie są wiadomości", "podaj wiadomości", "wiadomości ze świata",
        "przeczytaj wiadomości", "przeczytaj wiadomości ze świata"],
    ("news_brief", "en"): ["what's the news", "any headlines", "what's happening"],
    # stands before news_brief: the generic "wiadomości…" must not swallow these
    ("sport_brief", "pl"): ["jak sport", "Jak tam sport?", "wiadomości sportowe",
                            "sportowe wieści", "co w sporcie"],
    ("sport_brief", "en"): ["sports news", "how's sport", "how is the sport"],
    # voice memos (2026-07-29); bare "nagraj" opens the memo dialog (2026-08-04)
    ("voice_memo_record", "pl"): [
        "Jessica, nagraj notatkę.", "nagraj notatkę głosową", "zapisz notatkę",
        "Jessica, nagraj.", "nagraj", "Jessica? Nagraj!", "dżesika nagraj",
        "zostaw wiadomość", "nagraj wiadomość", "zostaw wiadomość dla Ani"],
    ("voice_memo_record", "en"): ["record a voice note", "leave a message",
                                  "leave a message for Anna", "record a memo to Anna"],
    # content given inline is a TEXT note, not a dictation session
    ("remember_note", "pl"): ["zapisz notatkę o zakupach",
                              "zapamiętaj, że kod do bramy to cztery"],
    ("voice_memo_play", "pl"): [
        "odtwórz notatki", "Jessica, odtwórz moje nagrania.", "puść notatki głosowe",
        # whisper-small near-misses observed live 2026-08-10 (node-local ASR):
        "Jessica, otwórz notatki.", "Jessica, odtwórz nadatki."],
    ("voice_memo_play", "en"): ["play my voice notes"],
    ("voice_memo_play_last", "pl"): ["odtwórz nagranie", "Jessica, odtwórz to nagranie."],
    ("memory_search", "en"): ["what did i save about the gate code",
                              "search my notes for wifi", "find wifi in my notes",
                              "look in my notes for wifi", "find wifi in my memos",
                              "look in memos for wifi"],
    ("list_notes", "en"): ["list my notes", "read my notes", "what are my notes",
                           "show my notes", "my notes"],
    ("list_notes", "pl"): ["przeczytaj notatki", "pokaż notatki", "pokaz notatki",
                           "moje notatki"],
    ("memory_search", "pl"): ["poszukaj w notatkach wifi", "poszukaj w moich notatkach wifi",
                              "poszukaj w nagraniach wifi", "poszukaj w pamięci wifi"],
    ("library_search", "pl"): ["znajdź coś spokojnego"],   # bare: not a memory search
    # memory management (2026-08-04)
    ("memory_count", "pl"): ["ile mam notatek", "Jessica, ile mam nagrań?", "ile mam wspomnień"],
    ("memory_count", "en"): ["how many notes do i have"],
    ("memory_delete_last", "pl"): ["usuń ostatnią notatkę", "Jessica, usuń ostatnie nagranie.",
                                   "skasuj notatkę"],
    ("memory_delete_last", "en"): ["delete the last recording"],
    ("list_commands", "pl"): ["jakie komendy", "Jakie są komendy?", "jakie znasz polecenia",
                              "lista komend", "wymień komendy"],
    ("list_commands", "en"): ["what commands", "list commands", "what commands do you know"],
    # alarms (user request 2026-08-21): set / wake-me / list / cancel
    ("add_reminder", "pl"): ["obudź mnie o 7:00", "Obudź mnie jutro o 6:30",
                             "przypomnij mi o 15:00 o spotkaniu", "ustaw budzik na 8:00"],
    ("add_reminder", "en"): ["wake me up at 7am"],
    ("list_reminders", "pl"): ["jakie alarmy", "jakie mam alarmy", "jakie budziki",
                               "jakie mam przypomnienia"],
    ("reminder_delete", "pl"): [
        "skasuj alarm", "skasuj alarm o 7:00", "usuń budzik", "odwołaj przypomnienie o 15:00",
        "wyłącz alarm", "anuluj budzik"],
    ("reminder_delete", "en"): ["cancel the alarm", "delete reminder at 3pm"],
    # the wake-name prefix is OPTIONAL and matches the form ASR actually writes
    # ("Dżesika"/"Jessica") — a mandatory "(jess|jessico)" prefix made "naucz się
    # mojego głosu" dead in practice (2026-08-27)
    ("voice_learn", "pl"): [
        "naucz się mojego głosu", "Dżesika, naucz się mojego głosu.",
        "dżesika naucz się mojego głosu", "Jessica, naucz się mojego głosu",
        "jessico, naucz sie mojego glosu"],
    ("voice_learn", "en"): ["learn my voice", "Jessica, learn my voice"],
    ("privacy_what_do_you_know", "pl"): ["co o mnie wiesz", "Dżesika, co wiesz o mnie?"],
    # Telegram reply; email_reply stands earlier in the file, so the sentences
    # holding its own "odpowiedz"/"reply" keep going to it
    ("telegram_reply", "pl"): ["odpowiedz na telegramie: będę za godzinę",
                               "odpisz: będę za godzinę",
                               "odpisz na telegramie: będę za godzinę",
                               "odpisz jej, że będę za godzinę",
                               "odpowiedz mu że nie mogę",
                               "odpisz im: będę za godzinę"],
    ("telegram_reply", "en"): ["reply on telegram: I will be there in an hour",
                               "text back: I will be there in an hour",
                               "text him back: I will be there in an hour",
                               "text her back: I will be there in an hour",
                               "text them back: I will be there in an hour",
                               "reply to him: I will be there in an hour",
                               "reply to her: I will be there in an hour",
                               "reply to them: I will be there in an hour"],
    ("telegram_send", "pl"): ["napisz do Ani na telegramie: kup mleko",
                              "wyślij do Ani na telegramie, że będę później",
                              "napisz na telegramie do Ani: kup mleko",
                              "napisz do Jana Kowalskiego na telegramie kup mleko"],
    ("telegram_send", "en"): ["message Anna on telegram: buy milk",
                              "text Anna on telegram that I will be late",
                              "message John Smith on telegram buy milk"],
    ("telegram_read_last", "pl"): ["przeczytaj ostatnią wiadomość",
                                   "przeczytaj ostatnia wiadomosc z telegrama",
                                   "co napisała", "co napisał?",
                                   "dżesika, co napisała"],
    ("telegram_read_last", "en"): ["read the last message",
                                   "read me the last telegram message"],
    ("telegram_read", "pl"): ["przeczytaj wiadomości z telegrama",
                              "przeczytaj wszystkie wiadomości z telegrama"],
    ("telegram_read", "en"): ["read my telegram messages",
                              "read me the telegram messages"],
    ("email_reply", "pl"): ["jess, odpowiedz"],
    ("email_reply", "en"): ["Jessica, reply"],
}


@pytest.mark.parametrize(("intent", "lang", "q"), _cases(_COMMANDS))
def test_a_command_reaches_its_intent(intent, lang, q):
    assert _route(q, lang)[0] == intent


@pytest.mark.parametrize(("intent", "lang", "q"), [
    ("radio_stop", "en", "stop"),                              # stop_talking comes first
    ("voice_memo_record", "pl", "zostaw wiadomość"),           # news_brief comes first
    ("memory_search", "en", "search my notes for wifi"),       # list_notes comes first
])
def test_a_command_an_earlier_intent_also_takes(intent, lang, q):
    assert _route(q, lang, only=intent)[0] == intent


# -- sentences an intent must leave alone --------------------------------------
_NOT_COMMANDS = {
    # the singular is a message (to leave, or one from Telegram), not the news
    ("news_brief", "pl"): ["przeczytaj wiadomość", "jaka wiadomość"],
    # the actual false positive that started music from room chatter
    ("music_prev", "pl"): ["A wtedy z poprzedniej rodziny też są zaproszeni?"],
    ("music_next", "pl"): ["Następnym razem zrobię to inaczej, obiecuję.",
                           "No i tak dalej, dalej nie wiem co powiedzieć.",
                           "To był kolejny nudny dzień w pracy."],
    ("music_prev", "en"): ["the previous owner sold it"],
    ("music_next", "en"): ["the previous owner sold it"],
    ("music_shuffle", "pl"): ["musisz przetasować karty zanim zaczniemy grę"],
    # \b keeps the s?top stem from firing mid-word
    ("radio_stop", "pl"): ["podaj mi laptopa z biurka"],
    ("radio_stop", "en"): ["hand me the laptop"],
    ("rain_forecast", "pl"): [
        "mam padaczkę", "padam z nóg",
        # live 2026-07-13: a false wake transcribed TV speech and "pad\w*" matched
        # inside "listoPADzie" → an unprompted rain forecast
        "czy przeciwnika. Zasadę tę zastosowano w listopadzie 1918 roku",
        "spotkamy się w listopadzie w Warszawie", "wypadek na autostradzie w Gdańsku",
        # falling down somewhere is not rain
        "w domu wczoraj padłem ze zmęczenia", "w pracy padam z nóg", "w Gdańsku padł rekord",
        # general weather goes to weather_query
        "jaka jest pogoda", "jaka pogoda w Krakowie", "jaka temperatura", "jaka dziś aura",
        "jaka będzie aura jutro", "ile jest stopni", "ile stopni", "jak jest na dworze",
        "co tam na zewnątrz", "czy jest zimno", "czy będzie jutro mróz",
        "jaka prognoza na jutro", "prognoza na pojutrze", "jaka jest prognoza"],
    ("rain_forecast", "en"): ["the train in London was late", "training in Berlin tomorrow"],
    ("weather_query", "pl"): [
        "restauracja jest otwarta",   # only contains "aur"
        "jutro idziemy na dworzec", "jutro będziemy na dworze", "co robimy jutro"],
    ("weather_query", "en"): ["is it hot in the oven",   # heat, but not outside
                              "remind me tomorrow", "see you in London tomorrow"],
    ("sport_brief", "pl"): ["jakie są wieści", "co nowego w wiadomościach",
                            "jaki sport lubisz"],   # a question to the brain, not a brief
    ("voice_memo_record", "pl"): [
        "zapisz notatkę o zakupach", "zapamiętaj, że kod do bramy to cztery",
        # not the memo noun after "nagraj": not the bare command
        "nagraj mi przypomnienie na jutro",
        # a recipient ("dla …") is the memo's addressee; content is not
        "zapisz wiadomość o zakupach"],
    ("voice_memo_record", "en"): [
        "leave a note about the shopping list"],
    ("voice_memo_play", "pl"): ["puść muzykę", "puść trójkę", "otwórz okno"],
    ("memory_search", "pl"): ["znajdź coś spokojnego"],
    # the bare "my notes" no longer takes any sentence: a note held elsewhere
    # is not an ask to list
    ("list_notes", "en"): ["write it down in my notes"],
    # past-tense narration must not delete; nor content after the noun
    ("memory_delete_last", "pl"): ["usunąłem notatkę z lodówki wczoraj",
                                   "usuń notatkę o zakupach z listy"],
    ("reminder_delete", "pl"): ["obudź się",                # wake_up
                                "wyłącz radio",             # radio_stop
                                "usuń ostatnią notatkę"],   # memory_delete_last
    ("add_reminder", "pl"): ["obudź się"],
    ("voice_learn", "pl"): ["nauczyłem się wczoraj nowego wiersza",
                            "ona uczy się głosek z dzieckiem"],
    # the noun forms of the reply words are not the command, and neither is
    # the bare verb: "odpowiedz"/"reply" also open a question or a request
    ("telegram_reply", "pl"): ["jej odpowiedź była długa",
                               "odpowiedz: będę za godzinę",
                               "odpowiedz będę za godzinę",
                               "odpowiedz, będę za godzinę",
                               "odpowiedz: może tak",
                               "odpowiedz mi na pytanie, ile to dwa plus dwa",
                               "odpowiedz mu", "odpowiedz jej", "odpowiedz im",
                               "odpowiedz na to", "odpowiedz po angielsku",
                               "odpowiedz proszę", "odpowiedz czy pada"],
    ("telegram_reply", "en"): ["there was no reply",
                               "reply: I will be there in an hour",
                               "reply I will be there in an hour",
                               "reply, I will be there in an hour",
                               "reply tonight",
                               "reply to my question", "reply in English",
                               "reply please", "reply me"],
    ("telegram_send", "pl"): ["napisz do Ani list", "napisz notatkę",
                              "napisz do Ani na telegramie"],
    ("telegram_send", "en"): ["message me later", "text Anna on telegram"],
    ("telegram_read_last", "pl"): ["co napisał Sienkiewicz",
                                   "przeczytaj ostatnią wiadomość od szefa na głos i odpisz"],
    ("telegram_read_last", "en"): ["read the last message board post"],
    ("telegram_read", "pl"): ["przeczytaj wiadomości"],
    ("telegram_read", "en"): ["read my messages later today"],
}


@pytest.mark.parametrize(("intent", "lang", "q"), _cases(_NOT_COMMANDS))
def test_an_intent_leaves_other_speech_alone(intent, lang, q):
    assert _route(q, lang, only=intent) == ("", {})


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
    assert _route(q, lang, only="weather_query") == ("", {})
    assert _route(q, lang, only="rain_forecast") == ("", {})


# -- slots ---------------------------------------------------------------------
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
    assert _route(q, "en") == (intent, slots)


@pytest.mark.parametrize(("cmd", "query"), [
    ("co zapisałem o filtrze do wody", "filtrze do wody"),
    ("co nagrałam o zakupach?", "zakupach"),
    ("znajdź w notatkach kod do bramy", "kod do bramy"),
    ("poszukaj w notatkach wifi", "wifi"),
    ("poszukaj w moich notatkach wifi", "wifi"),
])
def test_memory_search_captures_the_query(cmd, query):
    intent, slots = _route(cmd, "pl")
    assert intent == "memory_search" and slots["query"].rstrip(".?!") == query


@pytest.mark.parametrize(("cmd", "query"), [
    ("search my notes for wifi", "wifi"),
    ("find wifi in my notes", "wifi"),
    ("look in my notes for wifi", "wifi"),
])
def test_english_memory_search_captures_the_query(cmd, query):
    intent, slots = _route(cmd, "en")
    assert intent == "memory_search" and slots["query"].rstrip(".?!") == query


# The separator between the command and the reply text: a colon, a bare space
# (speech has none), or the comma whisper writes — and the whole rest of the
# sentence is the text, a leading "że"/"that" staying out of the capture.
@pytest.mark.parametrize(("q", "lang", "text"), [
    ("odpowiedz na telegramie: będę za godzinę", "pl", "będę za godzinę"),
    ("odpisz: będę za godzinę", "pl", "będę za godzinę"),
    ("odpisz na telegramie: będę za godzinę", "pl", "będę za godzinę"),
    ("odpisz jej, że będę za godzinę", "pl", "będę za godzinę"),
    ("odpowiedz mu że nie mogę", "pl", "nie mogę"),
    ("reply on telegram: I will be there in an hour", "en",
     "I will be there in an hour"),
    ("text back: I will be there in an hour", "en",
     "I will be there in an hour"),
    ("text him back that I will be there in an hour", "en",
     "I will be there in an hour"),
    ("reply to her that I will be there in an hour", "en",
     "I will be there in an hour"),
])
def test_telegram_reply_captures_the_rest_of_the_sentence(q, lang, text):
    name, params = _route(q, lang)
    assert (name, params.get("text")) == ("telegram_reply", text)


@pytest.mark.parametrize(("q", "lang", "who", "text"), [
    ("napisz do Ani na telegramie: kup mleko", "pl", "Ani", "kup mleko"),
    ("wyślij do Ani na telegramie, że będę później", "pl", "Ani",
     "będę później"),
    ("napisz na telegramie do Ani: kup mleko", "pl", "Ani", "kup mleko"),
    ("napisz do Jana Kowalskiego na telegramie kup mleko", "pl",
     "Jana Kowalskiego", "kup mleko"),
    ("message Anna on telegram: buy milk", "en", "Anna", "buy milk"),
    ("text Anna on telegram that I will be late", "en", "Anna",
     "I will be late"),
])
def test_telegram_send_captures_who_and_text(q, lang, who, text):
    name, params = _route(q, lang)
    assert (name, params.get("who"), params.get("text")) == (
        "telegram_send", who, text)


_DAY_AND_PLACE = [
    # rain: the day alone, "tomorrow" before and after the verb
    ("czy jutro będzie padać", "pl", "rain_forecast", None, "jutro"),
    ("czy będzie padać jutro", "pl", "rain_forecast", None, "jutro"),
    ("jutro deszcz", "pl", "rain_forecast", None, "jutro"),
    ("czy pojutrze będzie padać", "pl", "rain_forecast", None, "pojutrze"),
    ("czy będzie padać pojutrze", "pl", "rain_forecast", None, "pojutrze"),
    ("pojutrze deszcz", "pl", "rain_forecast", None, "pojutrze"),
    ("prognoza opadów na pojutrze", "pl", "rain_forecast", None, "pojutrze"),
    ("will it rain the day after tomorrow", "en", "rain_forecast", None, "the day after tomorrow"),
    ("will it rain tomorrow", "en", "rain_forecast", None, "tomorrow"),
    # rain: the place wherever it stands
    ("czy w Nowym Sączu będzie padać", "pl", "rain_forecast", "Nowym Sączu", None),
    ("czy w Gdańsku pada", "pl", "rain_forecast", "Gdańsku", None),
    ("czy w Gdańsku będzie dzisiaj padać", "pl", "rain_forecast", "Gdańsku", None),
    ("czy jutro w Gdańsku będzie padać", "pl", "rain_forecast", "Gdańsku", "jutro"),
    ("czy w Gdańsku będzie jutro padać", "pl", "rain_forecast", "Gdańsku", "jutro"),
    ("czy w Gdańsku będzie padać jutro", "pl", "rain_forecast", "Gdańsku", "jutro"),
    ("czy w Gdańsku będzie padało pojutrze", "pl", "rain_forecast", "Gdańsku", "pojutrze"),
    ("czy w Zielonej Górze pojutrze będzie padać", "pl", "rain_forecast", "Zielonej Górze", "pojutrze"),
    ("czy będzie padać w Gdańsku jutro", "pl", "rain_forecast", "Gdańsku", "jutro"),
    ("czy będzie padać jutro w Gdańsku", "pl", "rain_forecast", "Gdańsku", "jutro"),
    ("czy będzie padać w Gdańsku", "pl", "rain_forecast", "Gdańsku", None),
    ("will it rain in Gdansk tomorrow", "en", "rain_forecast", "Gdansk", "tomorrow"),
    ("will it rain the day after tomorrow in New York", "en", "rain_forecast", "New York", "the day after tomorrow"),
    ("will it rain in Gdansk", "en", "rain_forecast", "Gdansk", None),
    ("czy będzie padać pojutrze w Gdańsku", "pl", "rain_forecast", "Gdańsku", "pojutrze"),
    ("czy pojutrze będzie padać w Gdańsku", "pl", "rain_forecast", "Gdańsku", "pojutrze"),
    ("will it rain in London", "en", "rain_forecast", "London", None),
    # weather: the day and the place; today has no day
    ("jaka będzie pogoda jutro", "pl", "weather_query", None, "jutro"),
    ("Jaka jutro pogoda?", "pl", "weather_query", None, "jutro"),
    ("czy będzie jutro mróz", "pl", "weather_query", None, "jutro"),
    ("czy jutro będzie zimno", "pl", "weather_query", None, "jutro"),
    ("czy będzie ciepło jutro", "pl", "weather_query", None, "jutro"),
    ("ile stopni będzie jutro", "pl", "weather_query", None, "jutro"),
    ("ile będzie jutro stopni", "pl", "weather_query", None, "jutro"),
    ("ile jutro będzie stopni", "pl", "weather_query", None, "jutro"),
    ("jak będzie jutro na dworze", "pl", "weather_query", None, "jutro"),
    ("jak jest jutro na zewnątrz", "pl", "weather_query", None, "jutro"),
    ("jaka będzie aura jutro", "pl", "weather_query", None, "jutro"),
    ("jaka będzie pogoda pojutrze", "pl", "weather_query", None, "pojutrze"),
    ("jaka pogoda jutro w Gdańsku", "pl", "weather_query", "Gdańsku", "jutro"),
    ("Jaka jutro pogoda w Gdańsku?", "pl", "weather_query", "Gdańsku", "jutro"),
    ("jaka pogoda w Gdańsku jutro", "pl", "weather_query", "Gdańsku", "jutro"),
    ("pogoda w Nowym Sączu na jutro", "pl", "weather_query", "Nowym Sączu", "jutro"),
    ("jaka będzie jutro w Gdańsku pogoda", "pl", "weather_query", "Gdańsku", "jutro"),
    ("ile stopni będzie jutro w Gdańsku", "pl", "weather_query", "Gdańsku", "jutro"),
    ("czy będzie jutro mróz w Gdańsku", "pl", "weather_query", "Gdańsku", "jutro"),
    ("pogoda w Gdańsku pojutrze", "pl", "weather_query", "Gdańsku", "pojutrze"),
    ("what's the weather tomorrow", "en", "weather_query", None, "tomorrow"),
    ("what's tomorrow's weather", "en", "weather_query", None, "tomorrow"),
    ("how cold will it be tomorrow", "en", "weather_query", None, "tomorrow"),
    ("will it be cold tomorrow?", "en", "weather_query", None, "tomorrow"),
    ("how many degrees tomorrow", "en", "weather_query", None, "tomorrow"),
    ("will it snow tomorrow", "en", "weather_query", None, "tomorrow"),
    ("what's the weather the day after tomorrow", "en", "weather_query", None, "the day after tomorrow"),
    ("what's the weather tomorrow in London", "en", "weather_query", "London", "tomorrow"),
    ("what's the weather in London tomorrow?", "en", "weather_query", "London", "tomorrow"),
    ("tomorrow's weather in London", "en", "weather_query", "London", "tomorrow"),
    ("how cold will it be in London tomorrow", "en", "weather_query", "London", "tomorrow"),
    ("weather in London the day after tomorrow", "en", "weather_query", "London", "the day after tomorrow"),
    ("jaka pogoda w Gdańsku", "pl", "weather_query", "Gdańsku", None),
    ("ile jest stopni", "pl", "weather_query", None, None),
    ("what's the weather in London", "en", "weather_query", "London", None),
    ("how cold is it", "en", "weather_query", None, None),
    ("prognoza na jutro w Gdańsku", "pl", "weather_query", "Gdańsku", "jutro"),
    ("jaka prognoza na pojutrze", "pl", "weather_query", None, "pojutrze"),
    # a weekday — rain, the day alone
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


@pytest.mark.parametrize(("q", "lang", "intent", "place", "when"), _DAY_AND_PLACE)
def test_weather_and_rain_carry_the_day_and_the_place(q, lang, intent, place, when):
    slots = {k: v for k, v in (("place", place), ("when", when)) if v}
    assert _route(q, lang) == (intent, slots)


def test_a_time_next_to_the_weekday_is_no_city():
    from blazend.domains.ai_orchestrator.adapters.rpi5.assistant.weather import names_a_place
    for q in ("czy w sobotę w nocy będzie padać", "czy będzie padać w sobotę w nocy",
              "czy będzie padać w nocy w sobotę", "czy będzie padać w sobotę i w niedzielę",
              "jaka pogoda w sobotę i w niedzielę"):
        slots = _route(q, "pl")[1]
        assert slots["when"] in ("sobotę", "niedzielę") and not names_a_place(slots.get("place")), (q, slots)
    slots = _route("jaka pogoda jutro bo w sobotę jadę", "pl")[1]
    assert slots["when"] == "jutro" and not names_a_place(slots.get("place")), slots


# -- reminders -----------------------------------------------------------------
@pytest.mark.parametrize(("q", "lang", "every"), [
    ("usuń wszystkie przypomnienia", "pl", True),
    ("skasuj wszystkie alarmy", "pl", True),
    ("delete all reminders", "en", True),
    ("cancel all of the alarms", "en", True),
    ("usuń przypomnienie o herbacie", "pl", False),
    ("delete the reminder about tea", "en", False),
    # "my" reminders are cancelled, not listed
    ("usuń moje przypomnienia", "pl", False),
    ("skasuj moje alarmy", "pl", False),
    ("usuń wszystkie moje przypomnienia", "pl", True),
    ("skasuj wszystkie moje alarmy", "pl", True),
    ("delete my reminders", "en", False),
    ("cancel all my alarms", "en", True),
    ("delete all of my reminders", "en", True),
])
def test_cancel_all_reminders_is_told_from_cancel_one(q, lang, every):
    name, params = _route(q, lang)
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
    assert _route(q, lang)[0] == "add_reminder"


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
    assert _route(q, lang)[0] == "list_reminders"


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
    name, params = _route(q, lang)
    assert name == "add_reminder" and params.get("kind") == kind


# The words after the command reach the time parser whole (blazend-nlu, 2026-12-25).
@pytest.mark.parametrize(("q", "lang", "intent", "text"), [
    ("usuń przypomnienie o herbacie", "pl", "reminder_delete", "o herbacie"),
    ("delete the reminder about tea", "en", "reminder_delete", "about tea"),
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
def test_the_words_after_the_command_reach_the_reminder_commands(q, lang, intent, text):
    name, params = _route(q, lang)
    assert (name, params["text"].strip()) == (intent, text)
