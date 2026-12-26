package os.blazen.jessica.brain

import java.time.DayOfWeek
import java.time.Instant
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter
import java.time.temporal.ChronoUnit
import java.util.Locale
import os.blazen.jessica.R
import os.blazen.jessica.core.IntentMatch
import os.blazen.jessica.core.JessicaCore
import os.blazen.jessica.core.ReminderDay
import os.blazen.jessica.data.Reminder

/** Where an intent of the shared catalogue is handled on the tablet. */
enum class Route { LOCAL, PAUL, NOT_YET }

/** What the orchestrator should do with an utterance. */
sealed interface Outcome {
    data class Say(val text: String, val endsConversation: Boolean = false) : Outcome
    data class SwitchLanguage(val language: String?) : Outcome
    data object Stop : Outcome
    data object RepeatLast : Outcome
    data object AskPaul : Outcome
}

/** Media volume in percent. */
interface Volume {
    var percent: Int
}

/** The owner's name and notes, kept across restarts. */
interface Memory {
    var ownerName: String
    fun addNote(text: String)
    fun notes(query: String = ""): List<String>
}

/** Reminders with an alarm on the device. */
interface Reminders {
    /** Returns false when Android cannot promise the exact minute. */
    fun add(text: String, due: ZonedDateTime, language: String): Boolean
    fun pending(): List<Reminder>
    /** Drop a reminder and its alarm; false when it is already gone. */
    fun cancel(id: Int): Boolean
}

/** Matches an utterance against the intent catalogue and runs the commands that work on the tablet. */
class Commands(
    private val core: JessicaCore,
    private val phrases: Phrases,
    private val volume: Volume,
    private val memory: Memory,
    private val reminders: Reminders,
    private val now: () -> ZonedDateTime = ZonedDateTime::now,
    /** The day named without an hour, or a part of it; from Rust only, so tests bring their own. */
    private val dayIn: (String, ZonedDateTime) -> ReminderDay? = core::parseReminderDay,
    /** The due time and the subject; from Rust, or from Kotlin (digits only) where the library is missing. */
    private val timeIn: (String, ZonedDateTime) -> ReminderRequest? = { request, at ->
        if (core.isNative) core.parseReminder(request, at)?.let { ReminderRequest(it.dueFrom(at), it.text) }
        else ReminderPhrase.parse(request, at)
    },
) {

    /** The catalogue intent of [utterance], or null. Has no side effects. */
    fun match(utterance: String, language: String): IntentMatch? =
        core.matchIntent(utterance, language)
            // Some catalogue triggers require the name, which has been stripped by now.
            ?: core.matchIntent("jess, $utterance", language)

    fun run(match: IntentMatch?, utterance: String, language: String): Outcome =
        when (match?.let { routeOf(it.name) }) {
            null, Route.PAUL -> Outcome.AskPaul
            Route.NOT_YET -> Outcome.Say(phrases.text(R.string.reply_not_on_tablet, language))
            Route.LOCAL -> local(match, utterance, language)
        }

    private fun local(match: IntentMatch, utterance: String, language: String): Outcome {
        fun say(id: Int, vararg args: Any) = Outcome.Say(phrases.text(id, language, *args))
        val locale = Locale.forLanguageTag(if (language == "en") "en-US" else "pl-PL")
        return when (match.name) {
            "stop_talking", "radio_stop", "media_pause" -> Outcome.Stop
            "repeat_last" -> Outcome.RepeatLast
            "what_time" -> say(
                R.string.reply_time,
                now().format(DateTimeFormatter.ofPattern(if (language == "en") "h:mm a" else "H:mm", locale)),
            )
            "what_date" -> say(
                R.string.reply_date,
                now().format(
                    DateTimeFormatter.ofPattern(if (language == "en") "EEEE, MMMM d, yyyy" else "EEEE, d MMMM yyyy", locale),
                ),
            )
            "volume_up" -> setVolume(volume.percent + VOLUME_STEP, language)
            "volume_down" -> setVolume(volume.percent - VOLUME_STEP, language)
            "volume_set" -> setVolume(match.params["value"]?.toIntOrNull() ?: volume.percent, language)
            "switch_language" -> when (match.params["lang"]?.lowercase()) {
                "polsku", "polski", "polish" -> Outcome.SwitchLanguage("pl")
                "angielsku", "angielski", "english" -> Outcome.SwitchLanguage("en")
                else -> say(R.string.reply_languages)
            }
            "detect_language" -> Outcome.SwitchLanguage(null)
            "list_languages" -> say(R.string.reply_languages)
            "what_can_you_do", "list_commands" -> say(R.string.reply_help)
            "remember_note", "note_create" -> remember(match.params["text"] ?: match.params["body"], language)
            // No voice recordings on the tablet; tell how to leave a text note instead.
            "voice_memo_record" -> say(R.string.reply_note_empty)
            "list_notes", "note_recall" -> listNotes("", language)
            "memory_search" -> listNotes(match.params["query"].orEmpty(), language)
            "memory_count" -> say(R.string.reply_note_count, memory.notes().size)
            "set_name" -> {
                memory.ownerName = match.params["name"].orEmpty().replaceFirstChar { it.titlecase(locale) }
                say(R.string.reply_name_saved, memory.ownerName)
            }
            "privacy_what_do_you_know" -> {
                val count = memory.notes().size
                if (memory.ownerName.isBlank()) say(R.string.reply_know_nameless, count)
                else say(R.string.reply_know, memory.ownerName, count)
            }
            "add_reminder", "reminder_create" -> addReminder(match.params["text"] ?: utterance, language)
            "list_reminders" -> listReminders(utterance, language)
            "reminder_delete" ->
                // "przypomnij mi, żeby odwołać alarm" also contains a cancelling verb.
                if (REMIND.containsMatchIn(utterance)) addReminder(utterance, language)
                else cancelReminders(match, language)
            "listen_pause", "listen_resume", "listen_status" -> say(R.string.reply_recording)
            "wake_up" -> say(R.string.reply_awake)
            "go_to_sleep" -> Outcome.Say(phrases.text(R.string.reply_sleep, language), endsConversation = true)
            else -> Outcome.AskPaul
        }
    }

    private fun addReminder(request: String, language: String): Outcome {
        val parsed = timeIn(request, now())
            ?: return Outcome.Say(phrases.text(R.string.reply_reminder_when, language))
        val exact = reminders.add(parsed.text, parsed.due, language)
        val time = spokenTime(parsed.due, language)
        val reply = if (parsed.text.isEmpty()) {
            phrases.text(R.string.reply_alarm_set, language, time)
        } else {
            phrases.text(R.string.reply_reminder_set, language, time, parsed.text)
        }
        return Outcome.Say(if (exact) reply else reply + " " + phrases.text(R.string.reply_reminder_inexact, language))
    }

    /** All of them, or those of the day named in [utterance]. */
    private fun listReminders(utterance: String, language: String): Outcome {
        var pending = reminders.pending()
        if (pending.isEmpty()) return Outcome.Say(phrases.text(R.string.reply_no_reminders, language))
        dayIn(utterance, now())?.let { day ->
            pending = dueOn(day, pending)
            if (pending.isEmpty()) return nothingOn(day, language)
        }
        return Outcome.Say(phrases.text(R.string.reply_reminders, language, pending.size, spokenItems(pending, language)))
    }

    /**
     * Cancels what was named by time or day, by subject or as "all"; without a name, the only
     * reminder there is. When several fit she reads them and cancels none: a question
     * would send the answer to paul, a repeated command stays on the tablet.
     */
    private fun cancelReminders(match: IntentMatch, language: String): Outcome {
        val pending = reminders.pending()
        if (pending.isEmpty()) return Outcome.Say(phrases.text(R.string.reply_no_reminders, language))
        val request = match.params["text"].orEmpty().replaceFirst(MORE_KINDS, "")
        val day = dayIn(request, now())
        val time = if (day == null) timeIn(request, now()) else null
        val subject = day?.text ?: time?.text ?: request
        val words = core.reminderKeys(subject) ?: ReminderMatch.words(subject)
        val all = !match.params["all"].isNullOrEmpty()
        val alarmsMeant = match.params["kind"].orEmpty().lowercase().let { it == "alarm" || it == "budzik" } &&
            request == match.params["text"].orEmpty()

        // An hour alone is never more than a day away.
        val dayNamed = DAY.containsMatchIn(request) || time?.due?.isAfter(now().plusDays(1)) == true
        var found = when {
            day != null -> dueOn(day, pending)
            time != null -> dueAt(time.due, pending, dayNamed)
            else -> pending
        }
        if (day != null && found.isEmpty()) return nothingOn(day, language)
        if (words.isNotEmpty()) {
            found = ReminderMatch.best(words, found, core::reminderKeys)
        } else if (alarmsMeant) {
            val alarms = found.filter { it.text.isEmpty() }
            if (alarms.isNotEmpty() || all) found = alarms
        }
        if (found.isEmpty()) return Outcome.Say(phrases.text(R.string.reply_reminder_not_found, language))
        if (found.size > 1 && !all) {
            return Outcome.Say(
                phrases.text(R.string.reply_reminder_which, language, found.size, spokenItems(found, language)),
            )
        }
        found.forEach { reminders.cancel(it.id) }
        val spoken = spokenItems(found, language)
        return Outcome.Say(
            if (found.size == 1) phrases.text(R.string.reply_reminder_cancelled, language, spoken)
            else phrases.text(R.string.reply_reminders_cancelled, language, found.size, spoken),
        )
    }

    /** Due at that moment, else at that hour of any day, unless the day was named. */
    private fun dueAt(due: ZonedDateTime, pending: List<Reminder>, dayNamed: Boolean): List<Reminder> {
        val minute = due.truncatedTo(ChronoUnit.MINUTES)
        fun minuteOf(it: Reminder) = localTime(it).truncatedTo(ChronoUnit.MINUTES)
        val exact = pending.filter { minuteOf(it).isEqual(minute) }
        if (exact.isNotEmpty() || dayNamed) return exact
        return pending.filter { minuteOf(it).toLocalTime() == minute.toLocalTime() }
    }

    private fun dueOn(day: ReminderDay, pending: List<Reminder>): List<Reminder> =
        pending.filter { localTime(it).toLocalDateTime() in day }

    private fun nothingOn(day: ReminderDay, language: String): Outcome {
        val date = day.date.format(DateTimeFormatter.ofPattern("d MMMM", spokenLocale(language)))
        val part = PARTS_OF_DAY[day.part]
        val named = if (part == null) date else phrases.text(part, language, date)
        return Outcome.Say(phrases.text(R.string.reply_nothing_for_day, language, named))
    }

    private fun spokenLocale(language: String): Locale =
        if (language == "en") Locale.US else Locale.forLanguageTag("pl-PL")

    private fun localTime(reminder: Reminder): ZonedDateTime = Instant.ofEpochMilli(reminder.dueMs).atZone(now().zone)

    /** The first few, each with its time. */
    private fun spokenItems(items: List<Reminder>, language: String): String =
        items.take(ITEMS_READ).joinToString(". ") {
            val text = it.text.ifEmpty { phrases.text(R.string.reply_alarm_item, language) }
            "${spokenTime(localTime(it), language)}: $text"
        }

    /** "dziś o 17:30", "jutro o 8:00", "w piątek o 8:00", "31 grudnia o 8:00". */
    private fun spokenTime(time: ZonedDateTime, language: String): String {
        val en = language == "en"
        val locale = spokenLocale(language)
        val clock = time.format(DateTimeFormatter.ofPattern(if (en) "h:mm a" else "H:mm", locale))
        return when (ChronoUnit.DAYS.between(now().toLocalDate(), time.toLocalDate())) {
            0L -> phrases.text(R.string.time_today, language, clock)
            1L -> phrases.text(R.string.time_tomorrow, language, clock)
            2L -> phrases.text(R.string.time_day_after_tomorrow, language, clock)
            // Not the seventh day: it has today's name.
            in 3L..6L -> phrases.text(ON_WEEKDAY.getValue(time.dayOfWeek), language, clock)
            else -> phrases.text(
                R.string.time_other_day,
                language,
                time.format(DateTimeFormatter.ofPattern("d MMMM", locale)),
                clock,
            )
        }
    }

    /** Never below the floor: a user without a screen must still hear the way back. */
    private fun setVolume(percent: Int, language: String): Outcome {
        volume.percent = percent.coerceIn(VOLUME_FLOOR, 100)
        return Outcome.Say(phrases.text(R.string.reply_volume, language, volume.percent))
    }

    private fun remember(text: String?, language: String): Outcome {
        if (text.isNullOrBlank()) return Outcome.Say(phrases.text(R.string.reply_note_empty, language))
        memory.addNote(text.trim())
        return Outcome.Say(phrases.text(R.string.reply_note_saved, language, text.trim()))
    }

    private fun listNotes(query: String, language: String): Outcome {
        val notes = memory.notes(query)
        if (notes.isEmpty()) return Outcome.Say(phrases.text(R.string.reply_no_notes, language))
        val newest = notes.takeLast(ITEMS_READ).reversed().joinToString(". ") { it.trimEnd('.') }
        return Outcome.Say(phrases.text(R.string.reply_notes, language, notes.size, newest))
    }

    companion object {
        private const val VOLUME_STEP = 30
        private const val VOLUME_FLOOR = 10
        private const val ITEMS_READ = 5
        private val ON_WEEKDAY = mapOf(
            DayOfWeek.MONDAY to R.string.time_monday,
            DayOfWeek.TUESDAY to R.string.time_tuesday,
            DayOfWeek.WEDNESDAY to R.string.time_wednesday,
            DayOfWeek.THURSDAY to R.string.time_thursday,
            DayOfWeek.FRIDAY to R.string.time_friday,
            DayOfWeek.SATURDAY to R.string.time_saturday,
            DayOfWeek.SUNDAY to R.string.time_sunday,
        )

        /** The names of `jessica_core::DayPart`. */
        private val PARTS_OF_DAY = mapOf(
            "morning" to R.string.day_morning,
            "noon" to R.string.day_noon,
            "afternoon" to R.string.day_afternoon,
            "evening" to R.string.day_evening,
            "night" to R.string.day_night,
            "tonight" to R.string.day_tonight,
        )
        private val REMIND = Regex("^\\s*(?:przypomnij|remind\\s+me)(?!\\p{L})", RegexOption.IGNORE_CASE)

        /** "(wszystkie alarmy) i przypomnienia" */
        private val MORE_KINDS =
            Regex("^\\s*(?:i|oraz|and)\\s+(?:alarm|budzik|przypomnieni|reminder)\\p{L}*", RegexOption.IGNORE_CASE)
        private val DAY = Regex(
            "(?<!\\p{L})(?:jutro|pojutrze|dzi[sś]|dzisiaj|tomorrow|today|tonight|dni|days?|" +
                "tydzie[nń]|tygodnie?|weeks?|" +
                "poniedzia[lł]ek|wtorek|[sś]rod[eę]|czwartek|pi[aą]tek|sobot[eę]|niedziel[eę]|" +
                "(?:mon|tues|wednes|thurs|fri|satur|sun)day|" +
                "stycznia|lutego|marca|kwietnia|maja|czerwca|lipca|sierpnia|wrze[sś]nia|pa[zź]dziernika|" +
                "listopada|grudnia|stycze[nń]|luty|marzec|kwiecie[nń]|maj|czerwiec|lipiec|sierpie[nń]|" +
                "wrzesie[nń]|pa[zź]dziernik|listopad|grudzie[nń]|" +
                // "pierwszego", "15-go", "on the 1st"
                "\\p{L}+(?:sz|t|[sś]m|[oó]dm|ci|gi)ego|\\d{1,2}\\W?(?:go|st|nd|rd|th)|" +
                "the\\s+(?:\\p{L}+\\W)?(?:first|second|third|\\p{L}+th)|" +
                "january|february|march|april|may|june|july|august|september|october|november|december)(?!\\p{L})",
            RegexOption.IGNORE_CASE,
        )

        /** Every intent of `configs/intents/system.yaml`; a unit test keeps this complete. */
        internal val ROUTES: Map<String, Route> = buildMap {
            fun route(route: Route, vararg names: String) = names.forEach { put(it, route) }
            route(
                Route.LOCAL,
                "stop_talking", "radio_stop", "media_pause", "repeat_last", "what_time", "what_date",
                "volume_up", "volume_down", "volume_set", "switch_language", "detect_language", "list_languages",
                "what_can_you_do", "list_commands", "remember_note", "note_create", "voice_memo_record",
                "list_notes", "note_recall", "memory_search", "memory_count", "set_name",
                "privacy_what_do_you_know", "listen_pause", "listen_resume", "listen_status", "wake_up", "go_to_sleep",
                "add_reminder", "reminder_create", "list_reminders", "reminder_delete",
            )
            // Plain conversation, including the bare "tak" / "nie" / "kontynuuj" that answer paul.
            route(
                Route.PAUL,
                "wake_ack", "cancel_change", "apply_change", "proxy_answer", "call_accept", "call_reject",
                "media_resume", "gemini_ask", "gemini_deep_research", "library_search", "daily_briefing",
                "register_formal", "register_casual",
            )
            route(
                Route.NOT_YET,
                "call_peer", "learning_summary", "claude_budget", "reboot", "shutdown", "enable_ssh", "disable_ssh",
                "switch_voice", "web_read_page", "email_list_unread", "email_reply", "facebook_messenger",
                "facebook_feed", "facebook_add_friend", "media_play", "cloud_kill_switch", "cloud_re_enable",
                "voice_learn", "fabric_pair_new_device", "fabric_join_existing", "fabric_leave", "fabric_kick_peer",
                "fabric_share_internet", "fabric_stop_share_internet", "fabric_use_pi_brain", "fabric_use_local_brain",
                "fabric_route_speaker", "fabric_route_buds", "fabric_show_on_tablet", "rain_forecast", "weather_query",
                "sport_brief", "news_brief", "memory_delete_last", "list_audiobooks", "audiobook_play",
                "chapter_next", "chapter_prev", "voice_memo_play", "voice_memo_play_last", "music_prev", "music_next",
                "music_shuffle", "music_now_playing", "music_play", "radio_play",
            )
        }

        fun routeOf(intent: String): Route = ROUTES[intent] ?: Route.PAUL
    }
}
