package os.blazen.jessica.core

import java.time.ZonedDateTime
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json

/**
 * Idiomatic Kotlin façade over [JessicaCoreNative]. App code talks to this
 * class; only the wake-word engine uses the JNI surface directly.
 *
 * When `libjessica_ffi.so` is not packaged, a pure-Kotlin fallback answers
 * the same calls so the app still works (and unit tests run on the JVM).
 *
 * The store is in memory on both paths; the app persists notes and replays
 * them through [addNote] at start.
 */
class JessicaCore private constructor(private val handle: Long) {

    /** True when the Rust core is in use, false on the Kotlin fallback. */
    val isNative: Boolean = handle != 0L

    private val fallbackIntents = PureKotlinIntents()
    private val fallbackNotes = mutableListOf<Note>()

    /** Load the YAML intent catalogue. Returns true on success. */
    fun loadIntents(yaml: String): Boolean =
        if (isNative) {
            JessicaCoreNative.nativeLoadIntents(handle, yaml.toByteArray(Charsets.UTF_8)) == JESSICA_OK
        } else {
            fallbackIntents.load(yaml)
        }

    /** Match a transcript against the loaded catalogue. Returns null when no intent fires. */
    fun matchIntent(transcript: String, language: String): IntentMatch? =
        if (isNative) {
            JessicaCoreNative.nativeMatchIntent(handle, transcript, language)?.let(::parseMatch)
        } else {
            fallbackIntents.match(transcript, language)
        }

    /** How many intents are currently loaded. */
    fun intentCount(): Long =
        if (isNative) JessicaCoreNative.nativeIntentCount(handle) else fallbackIntents.count().toLong()

    /** Store a note. [now] is an RFC 3339 timestamp. */
    fun addNote(text: String, now: String): Note? {
        if (isNative) {
            return JessicaCoreNative.nativeAddNote(handle, text, "", now)
                ?.let { json.decodeFromString<Note>(it) }
        }
        return synchronized(fallbackNotes) {
            Note(id = "note-${fallbackNotes.size + 1}", text = text, created = now).also { fallbackNotes += it }
        }
    }

    /** Notes containing [query] (case-insensitive), oldest first; an empty query returns all. */
    fun recallNotes(query: String = ""): List<Note> {
        if (isNative) {
            return JessicaCoreNative.nativeRecallNotes(handle, query)
                ?.let { json.decodeFromString<List<Note>>(it) }
                .orEmpty()
        }
        return synchronized(fallbackNotes) { fallbackNotes.filter { it.text.contains(query, ignoreCase = true) } }
    }

    /**
     * The due time and the remaining words of a spoken reminder; null when no time is
     * recognised. A part of the day without an hour is its usual one ("jutro rano" is 8:00), so for
     * cancelling and listing ask [parseReminderDay] first. Rust only: without the library ([isNative] is false) the app has its own
     * parser, which knows digits but no words.
     */
    fun parseReminder(utterance: String, now: ZonedDateTime): ReminderTime? =
        if (isNative) {
            JessicaCoreNative.nativeParseReminder(utterance, ReminderTime.wireNow(now))?.let(ReminderTime::parse)
        } else {
            null
        }

    /**
     * The day of a spoken reminder that names no hour ("na jutro", "na jutro rano"), for cancelling and
     * listing; null when no day or also an hour was named. Rust only, like [parseReminder].
     */
    fun parseReminderDay(utterance: String, now: ZonedDateTime): ReminderDay? =
        if (isNative) {
            JessicaCoreNative.nativeParseReminderDay(utterance, ReminderTime.wireNow(now))?.let(ReminderDay::parse)
        } else {
            null
        }

    /**
     * The word stems of a reminder's subject: "o herbacie" and "kupić herbatę" share one.
     * Null without the library, like [parseReminder].
     */
    fun reminderKeys(subject: String): List<String>? =
        if (isNative) JessicaCoreNative.nativeReminderKeys(subject)?.let(::parseKeys).orEmpty() else null

    /** Release the underlying handle. Do not use the instance afterwards. */
    fun close() {
        if (isNative) JessicaCoreNative.nativeFree(handle)
    }

    companion object {
        private val json = Json { ignoreUnknownKeys = true }

        fun create(): JessicaCore =
            JessicaCore(if (JessicaCoreNative.LIB_AVAILABLE) JessicaCoreNative.nativeNew() else 0L)

        internal fun parseKeys(raw: String): List<String> = json.decodeFromString(raw)

        /** Parse the serde JSON produced by `jessica_ffi_match_intent`. */
        internal fun parseMatch(raw: String): IntentMatch {
            val wire = json.decodeFromString<WireMatch>(raw)
            return IntentMatch(
                name = wire.name,
                language = wire.language,
                action = wire.action,
                tool = wire.tool,
                params = wire.params,
                confirm = when (wire.confirm) {
                    "never" -> IntentMatch.Confirm.NEVER
                    "single" -> IntentMatch.Confirm.SOFT
                    else -> IntentMatch.Confirm.HARD
                },
            )
        }
    }
}

@Serializable
private data class WireMatch(
    val name: String,
    val language: String,
    val action: String,
    val tool: String? = null,
    val params: Map<String, String> = emptyMap(),
    val confirm: String = "never",
)

internal const val JESSICA_OK = 0
