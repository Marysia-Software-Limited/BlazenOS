package os.blazen.jessica.data

import java.io.File
import java.io.IOException
import kotlinx.serialization.SerializationException
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json

/** A pending reminder; an empty [text] is a plain alarm. */
@Serializable
data class Reminder(val id: Int, val text: String, val dueMs: Long, val language: String)

/** Pending reminders in one JSON file, replaced as a whole on every change. */
class ReminderStore(private val file: File) {

    @Serializable
    private data class Content(val nextId: Int = 1, val reminders: List<Reminder> = emptyList())

    private var content = read()

    @Synchronized
    fun add(text: String, dueMs: Long, language: String): Reminder {
        val reminder = Reminder(content.nextId, text, dueMs, language)
        write(Content(content.nextId + 1, content.reminders + reminder))
        return reminder
    }

    /** Take a reminder out; null when it is already gone. */
    @Synchronized
    fun remove(id: Int): Reminder? {
        val reminder = content.reminders.firstOrNull { it.id == id } ?: return null
        write(content.copy(reminders = content.reminders - reminder))
        return reminder
    }

    /** Soonest first. */
    @Synchronized
    fun pending(): List<Reminder> = content.reminders.sortedBy { it.dueMs }

    private fun read(): Content {
        if (!file.exists()) return Content()
        return try {
            Json.decodeFromString(file.readText())
        } catch (e: SerializationException) {
            file.renameTo(File(file.path + ".damaged"))
            Content()
        }
    }

    private fun write(new: Content) {
        val temporary = File(file.path + ".new")
        temporary.writeText(Json.encodeToString(new))
        if (!temporary.renameTo(file)) throw IOException("cannot replace ${file.name}")
        content = new
    }
}
