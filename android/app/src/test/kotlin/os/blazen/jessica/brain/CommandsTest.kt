package os.blazen.jessica.brain

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import os.blazen.jessica.FakeMemory
import os.blazen.jessica.FakeVolume
import os.blazen.jessica.catalogue
import os.blazen.jessica.testCommands

class CommandsTest {

    private val volume = FakeVolume(50)
    private val memory = FakeMemory()
    private val commands = testCommands(volume, memory)

    private fun say(utterance: String, language: String = "pl"): String =
        (commands.handle(utterance, language) as Outcome.Say).text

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
    fun `household functions are refused honestly, reminders by name`() {
        assertEquals("pl:reply_not_on_tablet", say("włącz radio"))
        assertEquals("pl:reply_not_on_tablet", say("jaka będzie pogoda"))
        assertEquals("pl:reply_not_on_tablet", say("nie dzwoń do chmury"))
        assertEquals("pl:reply_no_reminders", say("przypomnij mi o spotkaniu o piątej"))
        assertEquals("pl:reply_no_reminders", say("ustaw budzik na siódmą"))
    }

    @Test
    fun `conversation goes to paul`() {
        for (text in listOf("opowiedz o wielorybach", "tak", "nie", "kontynuuj", "kto napisał Lalkę", "dzień dobry")) {
            assertEquals(Outcome.AskPaul, commands.handle(text, "pl"), text)
        }
    }

    @Test
    fun `sleep ends the conversation`() {
        assertTrue((commands.handle("idź spać", "pl") as Outcome.Say).endsConversation)
    }
}
