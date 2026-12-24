package os.blazen.jessica.voice

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import android.speech.tts.Voice
import android.util.Log
import java.util.Locale
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withTimeoutOrNull
import os.blazen.jessica.data.Settings

/** The voice properties [pickVoice] decides on. */
data class VoiceOption(
    val name: String,
    val language: String,
    val quality: Int,
    val needsNetwork: Boolean,
    val installed: Boolean,
)

/** The [preferred] voice when usable, else the best offline one, else the best networked one. */
fun pickVoice(options: List<VoiceOption>, language: String, preferred: String = ""): VoiceOption? {
    val usable = options.filter { it.language == language && it.installed }
    return usable.firstOrNull { it.name == preferred }
        ?: usable.sortedWith(
            compareBy<VoiceOption> { it.needsNetwork }.thenByDescending { it.quality }.thenBy { it.name },
        ).firstOrNull()
}

/** Speech output through Android's [TextToSpeech], preferring Google's engine. */
class JessicaTts(context: Context, private val settings: () -> Settings) : Speaker {

    private val app = context.applicationContext
    private val audio = app.getSystemService(AudioManager::class.java)
    private val attributes = AudioAttributes.Builder()
        .setUsage(AudioAttributes.USAGE_MEDIA) // follows the volume the voice commands change
        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
        .build()
    private val alarmAttributes = AudioAttributes.Builder()
        .setUsage(AudioAttributes.USAGE_ALARM) // reminders: heard with the media volume down
        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
        .build()

    private val _voice = MutableStateFlow<String?>(null)
    /** Name of the voice used last. */
    val voice: StateFlow<String?> = _voice.asStateFlow()

    private val engineLock = Mutex()
    private var engine: TextToSpeech? = null

    private val sequence = AtomicInteger()
    /** Finished utterances of the current [speak] call: id to success. */
    @Volatile private var finished = Channel<Pair<String, Boolean>>(Channel.UNLIMITED)

    /** Voices for [language] that can be offered in the settings. */
    suspend fun voices(language: String): List<VoiceOption> =
        engine()?.options().orEmpty().filter { it.language == language && it.installed }.sortedBy { it.name }

    override suspend fun speak(sentences: Flow<String>, language: String, alarm: Boolean): Boolean {
        val tts = engine() ?: return false
        configure(tts, language)
        val attributes = if (alarm) alarmAttributes else attributes
        tts.setAudioAttributes(attributes)

        val results = Channel<Pair<String, Boolean>>(Channel.UNLIMITED).also { finished = it }
        val pending = mutableSetOf<String>()
        var ok = true
        val focus = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
            .setAudioAttributes(attributes)
            .build()
        audio.requestAudioFocus(focus)
        try {
            sentences.collect { sentence ->
                val id = "jessica-${sequence.incrementAndGet()}"
                if (tts.speak(sentence, TextToSpeech.QUEUE_ADD, null, id) == TextToSpeech.SUCCESS) {
                    pending += id
                } else {
                    // The engine process died; the next call binds a new one.
                    ok = false
                    discardEngine()
                }
            }
            while (pending.isNotEmpty()) {
                val (id, success) = withTimeoutOrNull(UTTERANCE_TIMEOUT_MS) { results.receive() } ?: run {
                    Log.e(TAG, "no completion for ${pending.size} utterances")
                    return false
                }
                if (pending.remove(id)) ok = ok && success
            }
            Log.i(TAG, "speech finished, ok=$ok")
            return ok
        } finally {
            if (pending.isNotEmpty()) tts.stop()
            audio.abandonAudioFocusRequest(focus)
        }
    }

    private fun configure(tts: TextToSpeech, language: String) {
        val wanted = settings()
        val choice = pickVoice(tts.options(), language, wanted.voiceFor(language))
        val voice: Voice? = tts.voices?.firstOrNull { it.name == choice?.name }
        if (voice != null) {
            tts.setVoice(voice)
        } else {
            tts.setLanguage(if (language == "en") Locale.US else Locale("pl", "PL"))
        }
        tts.setSpeechRate(wanted.speechRate)
        tts.setPitch(wanted.pitch)
        val name = tts.voice?.name
        if (_voice.value != name) {
            _voice.value = name
            Log.i(TAG, "voice for $language: $choice")
        }
    }

    private fun TextToSpeech.options(): List<VoiceOption> =
        runCatching { voices }.getOrNull().orEmpty().map {
            VoiceOption(
                name = it.name,
                language = it.locale.language,
                quality = it.quality,
                needsNetwork = it.isNetworkConnectionRequired,
                installed = TextToSpeech.Engine.KEY_FEATURE_NOT_INSTALLED !in it.features.orEmpty(),
            )
        }

    private suspend fun engine(): TextToSpeech? = engineLock.withLock {
        engine ?: (bind(GOOGLE_ENGINE) ?: bind(null))?.also { engine = it }
    }

    private suspend fun discardEngine() = engineLock.withLock {
        engine?.shutdown()
        engine = null
    }

    private suspend fun bind(packageName: String?): TextToSpeech? {
        val status = CompletableDeferred<Int>()
        val tts = TextToSpeech(app, { status.complete(it) }, packageName)
        if (withTimeoutOrNull(BIND_TIMEOUT_MS) { status.await() } != TextToSpeech.SUCCESS) {
            Log.w(TAG, "speech engine ${packageName ?: "default"} is not available")
            tts.shutdown()
            return null
        }
        Log.i(TAG, "speech engine: ${packageName ?: tts.defaultEngine}")
        tts.setAudioAttributes(attributes)
        tts.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
            override fun onStart(utteranceId: String) = Unit
            override fun onDone(utteranceId: String) {
                finished.trySend(utteranceId to true)
            }

            @Deprecated("Deprecated in Java")
            override fun onError(utteranceId: String) {
                finished.trySend(utteranceId to false)
            }

            override fun onError(utteranceId: String, errorCode: Int) {
                Log.w(TAG, "utterance failed: error $errorCode")
                finished.trySend(utteranceId to false)
            }
        })
        return tts
    }

    private companion object {
        const val TAG = "JessicaTts"
        const val GOOGLE_ENGINE = "com.google.android.tts"
        const val BIND_TIMEOUT_MS = 10_000L
        const val UTTERANCE_TIMEOUT_MS = 90_000L
    }
}
