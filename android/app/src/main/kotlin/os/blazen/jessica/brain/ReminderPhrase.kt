package os.blazen.jessica.brain

import java.time.ZonedDateTime

/** What a spoken reminder asks for: when, and about what (empty for a plain alarm). */
data class ReminderRequest(val due: ZonedDateTime, val text: String)

/**
 * Parser for spoken reminder times, in digits and a few fixed forms.
 *
 * Follows the Pi's `timeparse.py` and adds the common Polish variants
 * ("na 7", "o godzinie 17", "pojutrze", "wieczorem", "za kwadrans").
 * Belongs in `domains/jessica-core` once the core gets a time parser.
 */
object ReminderPhrase {

    private const val MINUTES = """(?:minut\p{L}*|minute\p{L}*|min(?!\p{L}))"""
    private val RELATIVE = Regex(
        """(?<!\p{L})(?:za|in)\s+(?:""" +
            """(?<fixed>p[oó][lł]\s+godziny|p[oó][lł]torej\s+godziny|kwadrans|half\s+an\s+hour)|""" +
            """(?:(?<n>\d{1,4})\s+|an?\s+)?(?<unit>sekund\p{L}*|second\p{L}*|$MINUTES|godzin\p{L}*|hour\p{L}*|dni(?!\p{L})|dzie[nń](?!\p{L})|day\p{L}*)""" +
            """(?:\s+(?:i|and)\s+(?<extra>\d{1,2})\s+$MINUTES)?)""",
        RegexOption.IGNORE_CASE,
    )
    private val CLOCK = Regex(
        """(?<!\p{L})(?:o|na|at|for)\s+(?:godzin[ęe]\s+|godzinie\s+)?(?<h>\d{1,2})(?:[:.](?<m>\d{2}))?(?![\d:.]?\d)""" +
            """(?:\s*(?<half>am|pm|a\.m\.|p\.m\.|rano|wieczorem|po\s+po[lł]udniu|in\s+the\s+(?:morning|evening|afternoon))(?!\p{L}))?""",
        RegexOption.IGNORE_CASE,
    )
    private val DAY = Regex(
        """(?<!\p{L})(?:(?<after>pojutrze|the\s+day\s+after\s+tomorrow)|(?<tomorrow>jutro|tomorrow)|(?<today>dzisiaj|dzi[sś]|today))(?!\p{L})""",
        RegexOption.IGNORE_CASE,
    )
    private val LEAD = Regex(
        """^\s*(?:(?:przypomnij(?:\s+mi)?|obud[zź]\s+mnie|remind\s+me|wake\s+me(?:\s+up)?)(?!\p{L})\s*)?""",
        RegexOption.IGNORE_CASE,
    )
    private val CONNECTIVE = Regex("""^(?:[żz]eby|[żz]e|[żz]ebym|abym|to|that)\s+""", RegexOption.IGNORE_CASE)

    /** Null when no time is recognised, or when it has already passed today. */
    fun parse(utterance: String, now: ZonedDateTime): ReminderRequest? {
        val body = utterance.replaceFirst(LEAD, "")
        RELATIVE.find(body)?.let { m ->
            val due = relative(m, now) ?: return null
            return ReminderRequest(due, subject(body.removeRange(m.range)))
        }
        val clock = CLOCK.find(body) ?: return null
        val day = DAY.find(body)
        val due = absolute(clock, day, now) ?: return null
        val rest = body.replaceRange(clock.range, " ").let { DAY.replaceFirst(it, " ") }
        return ReminderRequest(due, subject(rest))
    }

    private fun relative(m: MatchResult, now: ZonedDateTime): ZonedDateTime? {
        val fixed = m.groups["fixed"]?.value?.lowercase()
        if (fixed != null) {
            return now.plusMinutes(
                when {
                    fixed == "kwadrans" -> 15
                    "torej" in fixed -> 90
                    else -> 30
                },
            )
        }
        val n = m.groups["n"]?.value?.toLong() ?: 1
        val unit = m.groups["unit"]!!.value.lowercase()
        val base = when {
            unit.startsWith("se") -> now.plusSeconds(n)
            unit.startsWith("min") -> now.plusMinutes(n)
            unit.startsWith("godzin") || unit.startsWith("hour") -> now.plusHours(n)
            else -> now.plusDays(n)
        }
        return base.plusMinutes(m.groups["extra"]?.value?.toLong() ?: 0)
    }

    private fun absolute(clock: MatchResult, day: MatchResult?, now: ZonedDateTime): ZonedDateTime? {
        var hour = clock.groups["h"]!!.value.toInt()
        val minute = clock.groups["m"]?.value?.toInt() ?: 0
        val half = clock.groups["half"]?.value?.lowercase().orEmpty()
        val afternoon = half.startsWith("p") || half.startsWith("wiecz") || "evening" in half || "afternoon" in half
        val morning = half.startsWith("a") || "morning" in half
        if (afternoon && hour < 12) hour += 12
        if (morning && hour == 12) hour = 0
        if (hour > 23 || minute > 59) return null

        val time = now.withHour(hour).withMinute(minute).withSecond(0).withNano(0)
        return when {
            day?.groups?.get("after") != null -> time.plusDays(2)
            day?.groups?.get("tomorrow") != null -> time.plusDays(1)
            time.isAfter(now) -> time
            day != null -> null // "today at 8", said at noon
            else -> time.plusDays(1)
        }
    }

    private fun subject(rest: String): String =
        rest.replace(Regex("""\s+"""), " ").trim(' ', ',', '.', ':', '!', '?').replaceFirst(CONNECTIVE, "")
}
