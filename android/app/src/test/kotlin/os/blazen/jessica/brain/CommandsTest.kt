package os.blazen.jessica.brain

import java.time.ZonedDateTime
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import os.blazen.jessica.FakeMemory
import os.blazen.jessica.FakeReminders
import os.blazen.jessica.FakeVolume
import os.blazen.jessica.catalogue
import os.blazen.jessica.core.ReminderDay
import os.blazen.jessica.core.ReminderTime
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
            "pl:reply_reminder_set[pl:time_sunday[14:05],o urodzinach]",
            say("przypomnij mi za 3 dni o urodzinach"),
        )
        assertTrue(
            say("jakie mam przypomnienia").startsWith(
                "pl:reply_reminders[5,pl:time_today[14:15]: o herbacie. pl:time_tomorrow[6:30]: pl:reply_alarm_item.",
            ),
        )
    }

    /** The 24th is a Thursday. */
    @Test
    fun `the day of a reminder is said`() {
        val days = mapOf(
            2 to "time_day_after_tomorrow[8:00]",
            3 to "time_sunday[8:00]",
            5 to "time_tuesday[8:00]",
            6 to "time_wednesday[8:00]",
            7 to "time_other_day[31 grudnia,8:00]", // a Thursday too
            8 to "time_other_day[1 stycznia,8:00]",
        )
        for ((ahead, spoken) in days) {
            val reminders = FakeReminders()
            reminders.add("o lekach", ZonedDateTime.parse("2026-12-24T08:00:00+01:00").plusDays(ahead.toLong()), "pl")
            val commands = testCommands(reminders = reminders)
            fun reply(text: String) = (commands.run(commands.match(text, "pl"), text, "pl") as Outcome.Say).text
            assertEquals("pl:reply_reminders[1,pl:$spoken: o lekach]", reply("jakie mam przypomnienia"))
            assertEquals("pl:reply_reminder_cancelled[pl:$spoken: o lekach]", reply("usuń przypomnienie o lekach"))
        }
        assertEquals(
            "en:reply_reminder_set[en:time_other_day[3 January,2:05 PM],about the pills]",
            say("remind me in 10 days about the pills", "en"),
        )
    }

    private val tea = "pl:time_today[14:15]: o herbacie"
    private val pills = "pl:time_tomorrow[8:00]: o lekach"
    private val alarm = "pl:time_tomorrow[7:00]: pl:reply_alarm_item"

    private fun setThree() {
        say("przypomnij mi za 10 minut o herbacie")
        say("przypomnij mi jutro o 8 o lekach")
        say("ustaw budzik na 7")
    }

    @Test
    fun `the only reminder is cancelled without naming it`() {
        assertEquals("pl:reply_no_reminders", say("odwołaj przypomnienie"))
        say("przypomnij mi za 10 minut o herbacie")
        assertEquals("pl:reply_reminder_cancelled[$tea]", say("odwołaj przypomnienie"))
        assertEquals("pl:reply_no_reminders", say("jakie mam przypomnienia"))
    }

    @Test
    fun `a reminder is cancelled by its subject`() {
        setThree()
        assertEquals("pl:reply_reminder_cancelled[$tea]", say("usuń przypomnienie o herbacie"))
        assertEquals("pl:reply_reminder_not_found", say("usuń przypomnienie o herbacie"))
        assertEquals("pl:reply_reminder_cancelled[$pills]", say("skasuj przypomnienie o leki"))
        assertEquals("pl:reply_reminders[1,$alarm]", say("jakie mam przypomnienia"))
        say("remind me in 10 minutes about the tea", "en")
        assertEquals(
            "en:reply_reminder_cancelled[en:time_today[2:15 PM]: about the tea]",
            say("delete the reminder about tea", "en"),
        )
    }

    @Test
    fun `an alarm is cancelled by its kind or time`() {
        setThree()
        assertEquals("pl:reply_reminder_cancelled[$alarm]", say("anuluj budzik"))
        assertEquals("pl:reply_reminder_cancelled[$pills]", say("usuń przypomnienie o 8"))
        say("przypomnij mi pojutrze o 9 o lekarzu")
        assertEquals("pl:reply_reminder_not_found", say("usuń przypomnienie jutro o 9"))
        assertEquals(
            "pl:reply_reminder_cancelled[pl:time_day_after_tomorrow[9:00]: o lekarzu]",
            say("usuń przypomnienie o 9"),
        )
        // A named day is not any day.
        say("przypomnij mi pojutrze o 9 o lekarzu")
        assertEquals("pl:reply_reminder_not_found", say("usuń przypomnienie w piątek o 9"))
        say("przypomnij mi pojutrze o 9 o prezencie na 31 grudnia")
        assertEquals("pl:reply_reminder_not_found", say("usuń przypomnienie 31 grudnia o 9"))
        assertEquals("pl:reply_reminder_not_found", say("usuń przypomnienie 31 grudzień o 9"))
        assertEquals("pl:reply_reminder_not_found", say("usuń przypomnienie pierwszego o 9"))
    }

    /** The day comes from Rust, which is missing here: these are its answers. */
    @Test
    fun `reminders are cancelled and listed by day`() {
        val days = mapOf(
            "na jutro" to ReminderDay("2026-12-25", ""),
            "jakie mam przypomnienia na jutro" to ReminderDay("2026-12-25", ""),
            "na jutro o lekach" to ReminderDay("2026-12-25", "o lekach"),
            "na jutro o herbacie" to ReminderDay("2026-12-25", "o herbacie"),
            "na 31 grudnia" to ReminderDay("2026-12-31", ""),
            "on December 31st" to ReminderDay("2026-12-31", ""),
        )
        val commands = testCommands(dayIn = { days[it.trim()] })
        fun say(text: String, language: String = "pl") =
            (commands.run(commands.match(text, language), text, language) as Outcome.Say).text
        fun setThree() {
            say("przypomnij mi za 10 minut o herbacie")
            say("przypomnij mi jutro o 8 o lekach")
            say("ustaw budzik na 7")
        }

        setThree()
        assertEquals("pl:reply_reminders[2,$alarm. $pills]", say("jakie mam przypomnienia na jutro"))
        assertEquals("pl:reply_reminder_which[2,$alarm. $pills]", say("usuń przypomnienia na jutro"))
        assertEquals("pl:reply_nothing_for_day[31 grudnia]", say("skasuj przypomnienie na 31 grudnia"))
        assertEquals("en:reply_nothing_for_day[31 December]", say("cancel all alarms on December 31st", "en"))
        // The tea is today.
        assertEquals("pl:reply_reminder_not_found", say("usuń przypomnienie na jutro o herbacie"))
        assertEquals("pl:reply_reminder_cancelled[$alarm]", say("skasuj budzik na jutro"))
        assertEquals("pl:reply_reminder_cancelled[$pills]", say("usuń przypomnienie na jutro o lekach"))
        assertEquals("pl:reply_nothing_for_day[25 grudnia]", say("jakie mam przypomnienia na jutro"))
        assertEquals("pl:reply_reminder_cancelled[$tea]", say("usuń przypomnienie"))

        setThree()
        assertEquals("pl:reply_reminders_cancelled[2,$alarm. $pills]", say("usuń wszystkie przypomnienia na jutro"))
        assertEquals("pl:reply_reminders[1,$tea]", say("jakie mam przypomnienia"))
    }

    /** As above, with the bounds Rust gives to the parts of a day. */
    @Test
    fun `reminders are cancelled and listed by a part of the day`() {
        fun part(name: String, from: String, to: String, text: String = "") =
            ReminderDay(from.substringBefore('T'), text, name, "$from:00", "$to:00")
        val morning = part("morning", "2026-12-25T05:00", "2026-12-25T12:00")
        val night = part("night", "2026-12-24T22:00", "2026-12-25T05:00")
        val days = mapOf(
            "na jutro rano" to morning,
            "jakie mam przypomnienia na jutro rano" to morning,
            "na jutro rano o lekach" to morning.copy(text = "o lekach"),
            "for tomorrow morning" to morning,
            "na jutro wieczorem" to part("evening", "2026-12-25T18:00", "2026-12-25T23:00"),
            "na dziś w nocy" to night,
            "what reminders do I have tonight" to part("tonight", "2026-12-24T18:00", "2026-12-25T05:00"),
        )
        val commands = testCommands(dayIn = { days[it.trim()] })
        fun say(text: String, language: String = "pl") =
            (commands.run(commands.match(text, language), text, language) as Outcome.Say).text

        say("przypomnij mi za 10 minut o herbacie")
        say("przypomnij mi jutro o 8 o lekach")
        say("ustaw budzik na 7")
        assertEquals("pl:reply_reminders[2,$alarm. $pills]", say("jakie mam przypomnienia na jutro rano"))
        assertEquals("pl:reply_reminder_which[2,$alarm. $pills]", say("usuń przypomnienia na jutro rano"))
        assertEquals(
            "pl:reply_nothing_for_day[pl:day_evening[25 grudnia]]",
            say("usuń wszystkie przypomnienia na jutro wieczorem"),
        )
        assertEquals("pl:reply_nothing_for_day[pl:day_night[24 grudnia]]", say("skasuj budzik na dziś w nocy"))
        assertEquals(
            "en:reply_nothing_for_day[en:day_tonight[24 December]]",
            say("what reminders do I have tonight", "en"),
        )
        assertEquals("pl:reply_reminder_cancelled[$pills]", say("usuń przypomnienie na jutro rano o lekach"))
        // Past midnight it is still tonight.
        say("ustaw budzik na 2")
        assertTrue(say("skasuj budzik na dziś w nocy").startsWith("pl:reply_reminder_cancelled["))
        assertTrue(say("cancel the alarm for tomorrow morning", "en").startsWith("en:reply_reminder_cancelled["))
        assertEquals("pl:reply_reminders[1,$tea]", say("jakie mam przypomnienia"))
    }

    /** Rust gives the usual hour; the same words cancel by the bounds of the part. */
    @Test
    fun `a reminder is set for a part of the day`() {
        val morning = ReminderDay("2026-12-25", "", "morning", "2026-12-25T05:00:00", "2026-12-25T12:00:00")
        val times = mapOf(
            "jutro rano o lekach" to ReminderTime("2026-12-25T08:00:00", text = "o lekach"),
            "tonight about the tea" to ReminderTime("2026-12-24T20:00:00", text = "about the tea"),
        )
        val commands = testCommands(
            dayIn = { if (it.trim() == "na jutro rano") morning else null },
            timeIn = { request, now -> times[request.trim()]?.let { ReminderRequest(it.dueFrom(now), it.text) } },
        )
        fun say(text: String, language: String = "pl") =
            (commands.run(commands.match(text, language), text, language) as Outcome.Say).text

        assertEquals("pl:reply_reminder_set[pl:time_tomorrow[8:00],o lekach]", say("przypomnij mi jutro rano o lekach"))
        assertEquals(
            "en:reply_reminder_set[en:time_today[8:00 PM],about the tea]",
            say("remind me tonight about the tea", "en"),
        )
        // "Today", and its hour has passed: Rust gives none.
        assertEquals("pl:reply_reminder_when", say("przypomnij mi dziś rano o lekach"))
        assertEquals("pl:reply_reminder_cancelled[$pills]", say("usuń przypomnienie na jutro rano"))
    }

    @Test
    fun `nothing is cancelled while several fit`() {
        setThree()
        assertEquals("pl:reply_reminder_which[3,$tea. $alarm. $pills]", say("usuń przypomnienie"))
        say("przypomnij mi pojutrze o 8 o lekach")
        assertTrue(say("usuń przypomnienie o lekach").startsWith("pl:reply_reminder_which[2,$pills."))
        assertTrue(say("jakie mam przypomnienia").startsWith("pl:reply_reminders[4,"))
    }

    @Test
    fun `all are cancelled at once`() {
        setThree()
        say("ustaw budzik na 6")
        assertTrue(say("usuń wszystkie budziki").startsWith("pl:reply_reminders_cancelled[2,"))
        assertEquals("pl:reply_reminder_not_found", say("usuń wszystkie budziki"))
        assertEquals("pl:reply_reminders_cancelled[2,$tea. $pills]", say("usuń wszystkie przypomnienia"))
        setThree()
        assertTrue(say("usuń wszystkie alarmy i przypomnienia").startsWith("pl:reply_reminders_cancelled[3,"))
        setThree()
        assertTrue(say("delete all reminders", "en").startsWith("en:reply_reminders_cancelled[3,"))
        setThree()
        assertTrue(say("usuń wszystkie moje przypomnienia").startsWith("pl:reply_reminders_cancelled[3,"))
        setThree()
        assertTrue(say("delete all my reminders", "en").startsWith("en:reply_reminders_cancelled[3,"))
    }

    @Test
    fun `a reminder to cancel something is a reminder`() {
        assertEquals(
            "pl:reply_reminder_set[pl:time_today[14:15],odwołaj alarm]",
            say("przypomnij mi za 10 minut odwołaj alarm"),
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
