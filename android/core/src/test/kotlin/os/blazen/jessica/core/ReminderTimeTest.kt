package os.blazen.jessica.core

import java.time.LocalDate
import java.time.LocalDateTime
import java.time.ZonedDateTime
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue

/**
 * The JSON literals are those of the Rust tests `parse_reminder_returns_json_or_null`,
 * `parse_reminder_day_returns_json_or_null` and `reminder_keys_returns_a_json_array_or_null`.
 */
class ReminderTimeTest {

    private val now = ZonedDateTime.parse("2026-12-24T14:05:20+01:00[Europe/Warsaw]")

    @Test
    fun `elapsed time and wall-clock time`() {
        val tea = ReminderTime.parse("""{"due":"2026-12-24T14:15:20","delay_s":600,"text":"o herbacie"}""")
        assertEquals("o herbacie", tea.text)
        assertEquals(now.plusMinutes(10), tea.dueFrom(now))

        val alarm = ReminderTime.parse("""{"due":"2026-12-25T07:00:00","delay_s":null,"text":""}""")
        assertEquals("2026-12-25T07:00+01:00[Europe/Warsaw]", alarm.dueFrom(now).toString())

        val morning = ReminderTime.parse("""{"due":"2026-12-25T08:00:00","delay_s":null,"text":"o lekach"}""")
        assertEquals("o lekach", morning.text)
        assertEquals("2026-12-25T08:00+01:00[Europe/Warsaw]", morning.dueFrom(now).toString())
    }

    @Test
    fun `a day without an hour`() {
        val day = ReminderDay.parse("""{"day":"2026-12-31","text":"o herbacie"}""")
        assertEquals(LocalDate.of(2026, 12, 31), day.date)
        assertEquals("o herbacie", day.text)
        assertEquals(null, day.part)
        assertTrue(LocalDateTime.parse("2026-12-31T00:00:00") in day)
        assertFalse(LocalDateTime.parse("2027-01-01T00:00:00") in day)
    }

    @Test
    fun `a part of a day`() {
        val night = ReminderDay.parse(
            """{"day":"2026-12-31","part":"night","from":"2026-12-31T22:00:00",""" +
                """"to":"2027-01-01T05:00:00","text":"o herbacie"}""",
        )
        assertEquals("night", night.part)
        assertEquals("o herbacie", night.text)
        assertFalse(LocalDateTime.parse("2026-12-31T21:59:00") in night)
        assertTrue(LocalDateTime.parse("2026-12-31T22:00:00") in night)
        assertTrue(LocalDateTime.parse("2027-01-01T04:59:00") in night)
        assertFalse(LocalDateTime.parse("2027-01-01T05:00:00") in night)
    }

    @Test
    fun `subject keys`() {
        assertEquals(listOf("zielon", "herbac"), JessicaCore.parseKeys("""["zielon","herbac"]"""))
        assertEquals(emptyList(), JessicaCore.parseKeys("[]"))
    }

    @Test
    fun `clocks change overnight`() {
        val before = ZonedDateTime.parse("2027-03-27T20:00:00+01:00[Europe/Warsaw]")
        val alarm = ReminderTime(due = "2027-03-28T08:00:00", text = "")
        assertEquals("2027-03-28T08:00+02:00[Europe/Warsaw]", alarm.dueFrom(before).toString())
        val delayed = ReminderTime(due = "2027-03-28T04:00:00", delaySeconds = 8 * 3600, text = "")
        assertEquals("2027-03-28T05:00+02:00[Europe/Warsaw]", delayed.dueFrom(before).toString())
    }

    @Test
    fun `now is sent with seconds and without an offset`() {
        assertEquals("2026-12-24T14:05:20", ReminderTime.wireNow(now))
        assertEquals("2026-12-24T14:05:00", ReminderTime.wireNow(now.withSecond(0)))
    }
}
