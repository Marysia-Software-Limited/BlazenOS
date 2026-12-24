package os.blazen.jessica

import android.app.Application
import android.content.pm.ApplicationInfo
import android.media.AudioManager
import android.media.ToneGenerator
import android.util.Log
import java.io.File
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import os.blazen.jessica.brain.Commands
import os.blazen.jessica.brain.PaulClient
import os.blazen.jessica.brain.PaulEndpoint
import os.blazen.jessica.brain.ResourcePhrases
import os.blazen.jessica.core.JessicaCore
import os.blazen.jessica.data.DeviceMemory
import os.blazen.jessica.data.MediaVolume
import os.blazen.jessica.data.ReminderStore
import os.blazen.jessica.data.SettingsStore
import os.blazen.jessica.voice.DeviceReminders
import os.blazen.jessica.voice.JessicaAsr
import os.blazen.jessica.voice.JessicaOrchestrator
import os.blazen.jessica.voice.JessicaTts
import os.blazen.jessica.voice.NativeWakeEngine
import os.blazen.jessica.voice.TurnStats
import os.blazen.jessica.voice.WakeListener
import os.blazen.jessica.voice.WakeModels
import os.blazen.jessica.voice.WakeStatus

/** Owns the process-wide parts of the assistant and wires them together. */
class JessicaApp : Application() {

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

    val settings by lazy { SettingsStore(this) }
    val phrases by lazy { ResourcePhrases(this) }
    val asr by lazy { JessicaAsr(this) }
    val tts by lazy { JessicaTts(this) { settings.current } }
    val paul by lazy { PaulClient({ PaulEndpoint(settings.current.paulUrl, settings.token) }) }

    val core: JessicaCore by lazy {
        JessicaCore.create().also { core ->
            val yaml = assets.open("intents-system.yaml").bufferedReader().use { it.readText() }
            val loaded = core.loadIntents(yaml)
            Log.i(TAG, "core native=${core.isNative}, catalogue loaded=$loaded, intents=${core.intentCount()}")
        }
    }

    val reminderStore by lazy { ReminderStore(File(filesDir, "reminders.json")) }
    val reminders by lazy { DeviceReminders(this, reminderStore) }
    private val volume by lazy { MediaVolume(this) }

    val wakeListener: WakeListener by lazy {
        WakeListener(scope, ::openWakeEngine) { orchestrator.onWake() }
    }

    val orchestrator: JessicaOrchestrator by lazy {
        JessicaOrchestrator(
            asr = asr,
            speaker = tts,
            brain = paul,
            commands = Commands(core, phrases, volume, DeviceMemory(this, core, settings), reminders),
            phrases = phrases,
            wake = wakeListener,
            scope = scope,
            chime = ::chime,
            stopByVoice = { settings.current.stopByVoice },
            freeConversation = { settings.current.freeConversation },
            onTurn = ::logTurn,
        )
    }

    /** Speak a due reminder. False when the user cannot have heard it. */
    suspend fun speakReminder(text: String): Boolean {
        // Reminders play on the alarm stream, so the media volume does not silence them.
        val audible = getSystemService(AudioManager::class.java).getStreamVolume(AudioManager.STREAM_ALARM) > 0
        // Without the microphone service (after a reboot) the microphone must stay closed.
        val spoken = orchestrator.announceWhenFree(
            text,
            stoppable = wakeListener.status.value != WakeStatus.OFF,
            alarm = true,
        )
        return audible && spoken
    }

    /** Timing only; what was heard or said is never logged. Release builds omit the intent too. */
    private fun logTurn(turn: TurnStats) {
        val debug = applicationInfo.flags and ApplicationInfo.FLAG_DEBUGGABLE != 0
        val route = if (debug) turn.route else turn.route.substringBefore(':')
        Log.i(TAG, "turn route=$route asr=${turn.asrMs} think=${turn.thinkMs} speak=${turn.speakMs}")
    }

    private suspend fun openWakeEngine() = withContext(Dispatchers.IO) {
        WakeModels.install(this@JessicaApp)?.let { models ->
            NativeWakeEngine.open(
                modelDir = models.path,
                ortLibPath = "${applicationInfo.nativeLibraryDir}/libonnxruntime.so",
                threshold = settings.current.wakeThreshold,
            )
        }
    }

    private suspend fun chime() {
        val tone = runCatching { ToneGenerator(AudioManager.STREAM_MUSIC, CHIME_VOLUME) }.getOrNull() ?: return
        try {
            tone.startTone(ToneGenerator.TONE_PROP_ACK, CHIME_MS)
            delay(CHIME_MS + 50L)
        } finally {
            tone.release()
        }
    }

    private companion object {
        const val TAG = "Jessica"
        const val CHIME_MS = 200
        const val CHIME_VOLUME = 70
    }
}
