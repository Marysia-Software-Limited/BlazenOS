package os.blazen.jessica.data

import android.content.Context
import android.media.AudioManager
import android.util.AtomicFile
import java.io.File
import java.time.OffsetDateTime
import kotlin.math.roundToInt
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import os.blazen.jessica.brain.Memory
import os.blazen.jessica.brain.Volume
import os.blazen.jessica.core.JessicaCore
import os.blazen.jessica.core.Note

/** The tablet's media volume. */
class MediaVolume(context: Context) : Volume {

    private val audio = context.getSystemService(AudioManager::class.java)
    private val max = audio.getStreamMaxVolume(AudioManager.STREAM_MUSIC)

    override var percent: Int
        get() = (audio.getStreamVolume(AudioManager.STREAM_MUSIC) * 100f / max).roundToInt()
        set(value) = audio.setStreamVolume(
            AudioManager.STREAM_MUSIC,
            (value * max / 100f).roundToInt().coerceAtLeast(1),
            0,
        )
}

/** Notes live in the shared core; this keeps them in a file and replays them at start. */
class DeviceMemory(
    context: Context,
    private val core: JessicaCore,
    private val settings: SettingsStore,
) : Memory {

    private val file = AtomicFile(File(context.filesDir, "notes.json"))

    init {
        if (file.baseFile.exists()) {
            Json.decodeFromString<List<Note>>(file.readFully().decodeToString()).forEach { core.addNote(it.text, it.created) }
        }
    }

    override var ownerName: String
        get() = settings.current.ownerName
        set(value) = settings.update { it.copy(ownerName = value) }

    override fun addNote(text: String) {
        core.addNote(text, OffsetDateTime.now().toString())
        val out = file.startWrite()
        try {
            out.write(Json.encodeToString(core.recallNotes()).toByteArray())
            file.finishWrite(out)
        } catch (e: java.io.IOException) {
            file.failWrite(out)
            throw e
        }
    }

    override fun notes(query: String): List<String> = core.recallNotes(query).map { it.text }
}
