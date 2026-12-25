package os.blazen.jessica.brain

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test
import os.blazen.jessica.data.Reminder

class ReminderMatchTest {

    private fun best(subject: String, vararg texts: String): List<String> =
        ReminderMatch.best(
            ReminderMatch.words(subject),
            texts.mapIndexed { id, text -> Reminder(id, text, 0, "pl") },
        ).map { it.text }

    @Test
    fun `Polish endings do not matter`() {
        for ((subject, text) in listOf(
            "o herbacie" to "mam kupić herbatę",
            "o lekach" to "wziąć leki",
            "o praniu" to "wyjąć pranie",
            "o książce" to "oddać książkę",
            "o urodzinach" to "urodziny mamy",
            "about the pill" to "take my pills",
        )) assertEquals(listOf(text), best(subject, "o obiedzie", text), subject)
    }

    @Test
    fun `stems of the core are used when it is there`() {
        val stems = mapOf("kupić herbatę" to listOf("kup", "herbac"), "o lekach" to listOf("lek"))
        val reminders = stems.keys.mapIndexed { id, text -> Reminder(id, text, 0, "pl") }
        fun best(vararg keys: String) = ReminderMatch.best(keys.toList(), reminders, stems::get).map { it.text }
        assertEquals(listOf("kupić herbatę"), best("herbac"))
        // Equal keys only: the endings were the core's job.
        assertEquals(emptyList<String>(), best("herbat"))
    }

    @Test
    fun `similar words are not confused`() {
        assertEquals(emptyList<String>(), best("o lekach", "o lekarzu"))
        assertEquals(emptyList<String>(), best("o tym", "o herbacie"))
    }

    @Test
    fun `the reminder sharing most words wins, equals are all returned`() {
        assertEquals(listOf("o zielonej herbacie"), best("o zielonej herbacie", "o herbacie", "o zielonej herbacie"))
        assertEquals(listOf("o herbacie", "kupić herbatę"), best("o herbacie", "o herbacie", "kupić herbatę"))
    }
}
