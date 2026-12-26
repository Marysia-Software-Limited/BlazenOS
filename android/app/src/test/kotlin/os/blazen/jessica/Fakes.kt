package os.blazen.jessica

import java.io.File
import java.time.ZonedDateTime
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow
import os.blazen.jessica.brain.Brain
import os.blazen.jessica.brain.Commands
import os.blazen.jessica.brain.Memory
import os.blazen.jessica.brain.Phrases
import os.blazen.jessica.brain.ReminderPhrase
import os.blazen.jessica.brain.ReminderRequest
import os.blazen.jessica.brain.Reminders
import os.blazen.jessica.brain.Volume
import os.blazen.jessica.core.JessicaCore
import os.blazen.jessica.core.ReminderDay
import os.blazen.jessica.data.Reminder
import os.blazen.jessica.voice.Asr
import os.blazen.jessica.voice.AsrResult
import os.blazen.jessica.voice.Speaker
import os.blazen.jessica.voice.WakeGate

/** Names a phrase in assertions, e.g. `pl:reply_time[14:05]`. */
val fakePhrases = Phrases { id, language, args ->
    val name = R.string::class.java.fields.first { it.getInt(null) == id }.name
    "$language:$name" + if (args.isEmpty()) "" else args.joinToString(",", "[", "]")
}

/** Answers `listen` from a script; an exhausted script is silence for the whole window. */
class FakeAsr(vararg script: AsrResult) : Asr {
    val script = ArrayDeque(script.toList())
    val languages = mutableListOf<String>()
    var active = 0

    override suspend fun listen(language: String, startWithinMs: Long, onPartial: (String) -> Unit): AsrResult {
        languages += language
        active++
        try {
            val next = script.removeFirstOrNull()
            delay(if (next == null) startWithinMs else 500)
            if (next is AsrResult.Heard) onPartial(next.transcript)
            return next ?: AsrResult.Silence
        } finally {
            active--
        }
    }
}

class FakeSpeaker(private val sentenceMs: Long = 1_000) : Speaker {
    val spoken = mutableListOf<String>()
    /** Per [speak] call: was the alarm volume asked for. */
    val alarms = mutableListOf<Boolean>()
    var cutOff = false

    override suspend fun speak(sentences: Flow<String>, language: String, alarm: Boolean): Boolean {
        alarms += alarm
        var done = false
        try {
            sentences.collect {
                spoken += it
                delay(sentenceMs)
            }
            done = true
        } finally {
            cutOff = !done
        }
        return true
    }
}

class FakeBrain(private val answer: Flow<String> = flow { awaitCancellation() }) : Brain {
    val questions = mutableListOf<String>()
    override fun ask(question: String, language: String): Flow<String> {
        questions += question
        return answer
    }
}

class FakeWake(private val asr: FakeAsr) : WakeGate {
    var listening = true
    var overlapped = false

    override suspend fun pause() {
        listening = false
    }

    override fun resume() {
        if (asr.active > 0) overlapped = true
        listening = true
    }
}

class FakeVolume(override var percent: Int = 50) : Volume

class FakeMemory : Memory {
    override var ownerName = ""
    private val notes = mutableListOf<String>()
    override fun addNote(text: String) {
        notes += text
    }
    override fun notes(query: String) = notes.filter { it.contains(query, ignoreCase = true) }
}

val catalogue: String = File("../../configs/intents/system.yaml").readText()

class FakeReminders(private val exact: Boolean = true) : Reminders {
    private val reminders = mutableListOf<Reminder>()
    private var lastId = 0
    override fun add(text: String, due: ZonedDateTime, language: String): Boolean {
        reminders += Reminder(++lastId, text, due.toInstant().toEpochMilli(), language)
        return exact
    }
    override fun pending() = reminders.sortedBy { it.dueMs }
    override fun cancel(id: Int) = reminders.removeAll { it.id == id }
}

fun testCommands(
    volume: Volume = FakeVolume(),
    memory: Memory = FakeMemory(),
    reminders: Reminders = FakeReminders(),
    dayIn: (String) -> ReminderDay? = { null },
    timeIn: (String, ZonedDateTime) -> ReminderRequest? = ReminderPhrase::parse,
) = Commands(
    core = JessicaCore.create().apply { loadIntents(catalogue) },
    phrases = fakePhrases,
    volume = volume,
    memory = memory,
    reminders = reminders,
    now = { ZonedDateTime.parse("2026-12-24T14:05:00+01:00") },
    dayIn = { utterance, _ -> dayIn(utterance) },
    timeIn = timeIn,
)
