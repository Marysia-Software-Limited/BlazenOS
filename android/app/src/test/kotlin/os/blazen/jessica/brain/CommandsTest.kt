package os.blazen.jessica.brain

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import os.blazen.jessica.FakeMemory
import os.blazen.jessica.FakeReminders
import os.blazen.jessica.FakeVolume
import os.blazen.jessica.catalogue
import os.blazen.jessica.testCommands

class CommandsTest {

    private val volume = FakeVolume(50)
    private val memory = FakeMemory()
    private val commands = testCommands(volume, memory)

    private fun handle(utterance: String, language: String): Outcome =
        commands.run(commands.match(utterance, language), utterance, language)

    private fun say(utterance: String, language: String = "pl"): String =
        (handle(utterance, language) as Outcome.Say).text

    @Test
    fun `every intent of the catalogue has a route`() {
        val names = Regex("""(?m)^  - name: (\S+)""").findAll(catalogue).map { it.groupValues[1] }.toSet()
        assertEquals(names, Commands.ROUTES.keys)
    }

    @Test
    fun `time and date in both languages`() {
        assertEquals("pl:reply_time[14:05]", say("która jest godzina"))
        assertEquals("en:reply_time[2:05 PM]", say("what time is it", "en"))
        assertEquals("pl:reply_date[czwartek, 24 grudnia 2026]", say("jaka jest data"))
    }

    @Test
    fun `volume moves in steps and never goes silent`() {
        assertEquals("pl:reply_volume[80]", say("głośniej"))
        assertEquals("pl:reply_volume[100]", say("głośniej"))
        assertEquals("pl:reply_volume[40]", say("ustaw głośność na 40 procent"))
        assertEquals("pl:reply_volume[10]", say("ustaw głośność na 0"))
        assertEquals(10, volume.percent)
    }

    @Test
    fun `notes are saved, listed and searched`() {
        assertEquals("pl:reply_no_notes", say("jakie mam notatki"))
        assertEquals("pl:reply_note_saved[mam kupić mleko]", say("zapamiętaj, że mam kupić mleko"))
        assertEquals("pl:reply_note_saved[klucze są w szufladzie]", say("zapisz że klucze są w szufladzie"))
        assertEquals("pl:reply_notes[2,klucze są w szufladzie. mam kupić mleko]", say("jakie mam notatki"))
        assertEquals("pl:reply_notes[1,mam kupić mleko]", say("co zapisałem o mleko"))
    }

    @Test
    fun `the owner's name is remembered`() {
        assertEquals("pl:reply_name_saved[Łukasz]", say("nazywam się łukasz"))
        assertEquals("pl:reply_know[Łukasz,0]", say("co o mnie wiesz"))
    }

    @Test
    fun `household functions are refused honestly`() {
        assertEquals("pl:reply_not_on_tablet", say("włącz radio"))
        assertEquals("pl:reply_not_on_tablet", say("jaka będzie pogoda"))
        assertEquals("pl:reply_not_on_tablet", say("nie dzwoń do chmury"))
        assertEquals("pl:reply_no_reminder_delete", say("skasuj przypomnienie"))
    }

    @Test
    fun `conversation goes to paul`() {
        for (text in listOf("opowiedz o wielorybach", "tak", "nie", "kontynuuj", "kto napisał Lalkę", "dzień dobry")) {
            assertEquals(Outcome.AskPaul, handle(text, "pl"), text)
        }
    }

    @Test
    fun `sleep ends the conversation`() {
        assertTrue((handle("idź spać", "pl") as Outcome.Say).endsConversation)
    }

    @Test
    fun `reminders are set and listed`() {
        assertEquals("pl:reply_no_reminders", say("jakie mam przypomnienia"))
        assertEquals(
            "pl:reply_reminder_set[pl:time_today[14:15],o herbacie]",
            say("przypomnij mi za 10 minut o herbacie"),
        )
        assertEquals("pl:reply_alarm_set[pl:time_tomorrow[7:00]]", say("ustaw budzik na 7"))
        assertEquals("pl:reply_alarm_set[pl:time_tomorrow[6:30]]", say("obudź mnie o 6:30"))
        assertEquals(
            "en:reply_reminder_set[en:time_tomorrow[8:00 AM],about the pills]",
            say("remind me tomorrow at 8 about the pills", "en"),
        )
        assertEquals(
            "pl:reply_reminder_set[pl:time_other_day[27 grudnia,14:05],o urodzinach]",
            say("przypomnij mi za 3 dni o urodzinach"),
        )
        assertTrue(
            say("jakie mam przypomnienia").startsWith(
                "pl:reply_reminders[5,pl:time_today[14:15]: o herbacie. pl:time_tomorrow[6:30]: pl:reply_alarm_item.",
            ),
        )
    }

    @Test
    fun `an unclear time is asked for, an inexact alarm admitted`() {
        assertEquals("pl:reply_reminder_when", say("przypomnij mi o herbacie"))
        val inexact = testCommands(reminders = FakeReminders(exact = false))
        val text = "ustaw budzik na 7"
        assertTrue((inexact.run(inexact.match(text, "pl"), text, "pl") as Outcome.Say).text.endsWith("pl:reply_reminder_inexact"))
    }
}
