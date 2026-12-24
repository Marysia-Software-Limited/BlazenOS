package os.blazen.jessica.voice

import kotlinx.coroutines.flow.Flow

/** Result of listening for one utterance. */
sealed interface AsrResult {
    data class Heard(val transcript: String) : AsrResult
    data object Silence : AsrResult
    data class Failed(val reason: String) : AsrResult
}

/** One-utterance speech recognition. Cancelling the coroutine releases the microphone. */
interface Asr {
    /** Listen until the utterance ends, or until [startWithinMs] passes without speech. */
    suspend fun listen(language: String, startWithinMs: Long, onPartial: (String) -> Unit = {}): AsrResult
}

/** Speech output. Cancelling the coroutine silences it at once. */
interface Speaker {
    /**
     * Speak [sentences] as they arrive; returns when the last one was heard. False when speech failed.
     * With [alarm] the speech plays at the device's alarm volume (reminders), not the media volume.
     */
    suspend fun speak(sentences: Flow<String>, language: String, alarm: Boolean = false): Boolean
}

/** Access to the microphone held by the wake-word listener. */
interface WakeGate {
    /** Returns once the microphone is free. */
    suspend fun pause()
    fun resume()
}

/** Wake-word detector fed with 16 kHz mono PCM16. */
interface WakeEngine {
    /** Returns the detection score (≥ 0), or a negative value when nothing was detected. */
    fun push(pcm: ShortArray, n: Int): Float

    /** Score of the last scored window (0–1), negative when unknown. */
    fun lastScore(): Float = -1f
    fun close()
}
