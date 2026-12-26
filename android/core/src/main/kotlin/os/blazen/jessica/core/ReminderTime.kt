package os.blazen.jessica.core

import java.time.LocalDate
import java.time.LocalDateTime
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json

/**
 * Mirror of `jessica_core::ReminderRequest`: [due] is wall-clock time without a zone,
 * [delaySeconds] is set when elapsed time was asked for, [text] is what is left of the
 * utterance (empty for a plain alarm).
 */
@Serializable
data class ReminderTime(
    val due: String,
    @SerialName("delay_s") val delaySeconds: Long? = null,
    val text: String,
) {

    /** The moment meant, for the same [now] that was given to the parser. */
    fun dueFrom(now: ZonedDateTime): ZonedDateTime =
        delaySeconds?.let(now::plusSeconds) ?: LocalDateTime.parse(due).atZone(now.zone)

    companion object {
        internal fun parse(json: String): ReminderTime = Json.decodeFromString(json)

        internal fun wireNow(now: ZonedDateTime): String = now.format(DateTimeFormatter.ISO_LOCAL_DATE_TIME)
    }
}

/**
 * Mirror of `jessica_core::ReminderDay`: [day] is `YYYY-MM-DD`, [text] the words that do not name it.
 * For "jutro rano" [part] is the name of the part of the day, and [from] and [to] (not included)
 * are its bounds as `YYYY-MM-DDTHH:MM:SS`; else all three are null.
 */
@Serializable
data class ReminderDay(
    val day: String,
    val text: String,
    val part: String? = null,
    val from: String? = null,
    val to: String? = null,
) {

    val date: LocalDate get() = LocalDate.parse(day)

    /** Whether [time] is on this day, and in the named part of it. */
    operator fun contains(time: LocalDateTime): Boolean =
        if (from != null && to != null) {
            time >= LocalDateTime.parse(from) && time < LocalDateTime.parse(to)
        } else {
            time.toLocalDate() == date
        }

    companion object {
        internal fun parse(json: String): ReminderDay = Json.decodeFromString(json)
    }
}
