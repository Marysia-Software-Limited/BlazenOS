package os.blazen.jessica.voice

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.util.Log
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

enum class WakeStatus { OFF, LISTENING, PAUSED, NO_ENGINE, NO_MICROPHONE }

/**
 * Feeds the microphone to the wake engine while enabled and not paused.
 *
 * [enable]/[disable] follow the foreground service; [pause]/[resume] follow
 * the conversation. All methods must be called on the main thread.
 */
class WakeListener(
    private val scope: CoroutineScope,
    private val openEngine: suspend () -> WakeEngine?,
    private val onWake: () -> Unit,
) : WakeGate {

    private val _status = MutableStateFlow(WakeStatus.OFF)
    val status: StateFlow<WakeStatus> = _status.asStateFlow()

    private var enabled = false
    private var paused = false
    private var capture: Job? = null

    fun enable() {
        enabled = true
        start()
    }

    fun disable() {
        enabled = false
        capture?.cancel()
        _status.value = WakeStatus.OFF
    }

    /** Apply changed settings by opening a new engine. */
    fun restart() {
        capture?.cancel()
        start()
    }

    override suspend fun pause() {
        paused = true
        capture?.cancelAndJoin()
        if (enabled && _status.value == WakeStatus.LISTENING) _status.value = WakeStatus.PAUSED
    }

    override fun resume() {
        paused = false
        start()
    }

    private fun start() {
        if (!enabled || paused || capture?.isActive == true) return
        val previous = capture
        capture = scope.launch {
            previous?.join()
            val engine = openEngine()
            if (engine == null) {
                _status.value = WakeStatus.NO_ENGINE
                return@launch
            }
            val detected = try {
                listen(engine)
            } finally {
                engine.close()
            }
            if (detected) onWake()
        }
    }

    /** Runs until a detection (true) or until the microphone stays unavailable (false). */
    private suspend fun listen(engine: WakeEngine): Boolean = withContext(Dispatchers.IO) {
        var failures = 0
        while (failures < MAX_FAILURES) {
            val record = openMicrophone()
            if (record != null) {
                try {
                    _status.value = WakeStatus.LISTENING
                    Log.i(TAG, "listening for the wake word")
                    val frame = ShortArray(FRAME)
                    var frames = 0
                    var peakScore = 0f
                    var peakLevel = 0
                    while (isActive) {
                        val n = record.read(frame, 0, FRAME)
                        if (n <= 0) {
                            Log.w(TAG, "microphone read failed: $n")
                            break
                        }
                        failures = 0
                        val score = engine.push(frame, n)
                        // Every ~5 s: the best score and the loudest sample, for tuning the threshold.
                        peakScore = maxOf(peakScore, engine.lastScore())
                        for (i in 0 until n) peakLevel = maxOf(peakLevel, kotlin.math.abs(frame[i].toInt()))
                        if (++frames % STATS_FRAMES == 0) {
                            Log.d(TAG, "peak score %.3f, peak level %d".format(peakScore, peakLevel))
                            peakScore = 0f
                            peakLevel = 0
                        }
                        if (score >= 0f) {
                            Log.i(TAG, "wake word detected, score $score")
                            return@withContext true
                        }
                    }
                } finally {
                    record.stop()
                    record.release()
                }
            }
            failures++
            delay(RETRY_MS)
        }
        Log.e(TAG, "microphone unavailable")
        _status.value = WakeStatus.NO_MICROPHONE
        false
    }

    @SuppressLint("MissingPermission") // the service starts only with RECORD_AUDIO granted
    private fun openMicrophone(): AudioRecord? {
        val channel = AudioFormat.CHANNEL_IN_MONO
        val encoding = AudioFormat.ENCODING_PCM_16BIT
        val buffer = maxOf(AudioRecord.getMinBufferSize(RATE, channel, encoding), FRAME * 2 * BUFFERED_FRAMES)
        val record = try {
            AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, RATE, channel, encoding, buffer)
        } catch (e: RuntimeException) {
            Log.w(TAG, "cannot open the microphone", e)
            return null
        }
        if (record.state == AudioRecord.STATE_INITIALIZED) {
            record.startRecording()
            if (record.recordingState == AudioRecord.RECORDSTATE_RECORDING) return record
        }
        record.release()
        return null
    }

    private companion object {
        const val TAG = "JessicaWake"
        const val RATE = 16_000
        const val FRAME = 1_280 // 80 ms
        private const val STATS_FRAMES = 62 // about 5 s of 80 ms frames
        const val BUFFERED_FRAMES = 10
        const val RETRY_MS = 1_000L
        const val MAX_FAILURES = 10
    }
}
