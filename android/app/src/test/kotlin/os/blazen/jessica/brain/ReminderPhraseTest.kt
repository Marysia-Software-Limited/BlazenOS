package os.blazen.jessica.brain

import java.time.ZonedDateTime
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Test

class ReminderPhraseTest {

    private val now = ZonedDateTime.parse("2026-12-24T14:05:20+01:00[Europe/Warsaw]")

    private fun check(utterance: String, due: String, text: String) {
        val request = ReminderPhrase.parse(utterance, now)
        assertEquals(due to text, request?.let { it.due.toLocalDateTime().toString() to it.text }, utterance)
    }

    @Test
    fun `relative times`() {
        check("za 10 minut o herbacie", "2026-12-24T14:15:20", "o herbacie")
        check("za minutę o herbacie", "2026-12-24T14:06:20", "o herbacie")
        check("za 30 sekund", "2026-12-24T14:05:50", "")
        check("za godzinę żeby wyłączyć piekarnik", "2026-12-24T15:05:20", "wyłączyć piekarnik")
        check("za 2 godziny i 15 minut o praniu", "2026-12-24T16:20:20", "o praniu")
        check("za pół godziny o obiedzie", "2026-12-24T14:35:20", "o obiedzie")
        check("za półtorej godziny o obiedzie", "2026-12-24T15:35:20", "o obiedzie")
        check("za kwadrans o obiedzie", "2026-12-24T14:20:20", "o obiedzie")
        check("za 3 dni o urodzinach", "2026-12-27T14:05:20", "o urodzinach")
        check("in 10 minutes about the tea", "2026-12-24T14:15:20", "about the tea")
        check("in an hour to call mom", "2026-12-24T15:05:20", "call mom")
    }

    @Test
    fun `clock times`() {
        check("o 17:30 o spotkaniu", "2026-12-24T17:30", "o spotkaniu")
        check("o spotkaniu o 17:30", "2026-12-24T17:30", "o spotkaniu")
        check("o godzinie 17 że mam zadzwonić", "2026-12-24T17:00", "mam zadzwonić")
        check("jutro o 8 o lekach", "2026-12-25T08:00", "o lekach")
        check("o lekach jutro o 8 rano", "2026-12-25T08:00", "o lekach")
        check("pojutrze o 8:15 o lekarzu", "2026-12-26T08:15", "o lekarzu")
        check("dziś o 8 wieczorem o lekach", "2026-12-24T20:00", "o lekach")
        check("at 5 pm to call mom", "2026-12-24T17:00", "call mom")
        check("tomorrow at 8 about the pills", "2026-12-25T08:00", "about the pills")
    }

    @Test
    fun `a passed hour means tomorrow unless today was said`() {
        check("o 8 o lekach", "2026-12-25T08:00", "o lekach")
        assertNull(ReminderPhrase.parse("dziś o 8 o lekach", now))
    }

    @Test
    fun `alarms have no text`() {
        check("na 7", "2026-12-25T07:00", "")
        check("obudź mnie o 6:45", "2026-12-25T06:45", "")
        check("wake me up at 7", "2026-12-25T07:00", "")
    }

    @Test
    fun `no recognisable time`() {
        for (text in listOf("o herbacie", "jutro o lekach", "o 25", "o 12:75", "o 2026 roku", "o siódmej o lekach")) {
            assertNull(ReminderPhrase.parse(text, now), text)
        }
    }

    @Test
    fun `clocks change overnight`() {
        val before = ZonedDateTime.parse("2027-03-27T20:00:00+01:00[Europe/Warsaw]")
        assertEquals("2027-03-28T08:00+02:00[Europe/Warsaw]", ReminderPhrase.parse("jutro o 8", before)?.due.toString())
    }
}
