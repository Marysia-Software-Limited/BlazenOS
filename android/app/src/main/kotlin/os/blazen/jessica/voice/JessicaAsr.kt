package os.blazen.jessica.voice

import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.Bundle
import android.speech.RecognitionListener
import android.speech.RecognitionSupport
import android.speech.RecognitionSupportCallback
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.util.Log
import androidx.annotation.RequiresApi
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

/** Which recogniser handles speech. */
enum class RecogniserKind { UNKNOWN, ON_DEVICE, DEFAULT, UNAVAILABLE }

/**
 * Speech recognition through Android's [SpeechRecognizer].
 *
 * The on-device recogniser is preferred when it has a model for the
 * language; otherwise the system's default service is used, which may send
 * audio to Google (owner decision, docs/product/08-PRIVACY-AND-CLOUD.md).
 */
class JessicaAsr(context: Context) : Asr {

    private val app = context.applicationContext

    private val _kind = MutableStateFlow(RecogniserKind.UNKNOWN)
    /** The recogniser used last. */
    val kind: StateFlow<RecogniserKind> = _kind.asStateFlow()

    /** Decision per language, made on first use. */
    private val kinds = mutableMapOf<String, RecogniserKind>()
    private val downloadRequested = mutableSetOf<String>()

    override suspend fun listen(
        language: String,
        startWithinMs: Long,
        onPartial: (String) -> Unit,
    ): AsrResult = withContext(Dispatchers.Main) {
        val locale = if (language == "en") "en-US" else "pl-PL"
        val kind = kinds.getOrPut(locale) { choose(locale) }
        report(kind, locale)
        if (kind == RecogniserKind.UNAVAILABLE) return@withContext AsrResult.Failed("asr.unavailable")

        var first = once(kind, locale, startWithinMs, onPartial)
        val transient = first.error?.takeIf { it in TRANSIENT_ERRORS }
        if (transient != null) {
            var retries = 0
            while (first.error in TRANSIENT_ERRORS && retries < TRANSIENT_RETRIES) {
                retries++
                delay(RETRY_MS)
                first = once(kind, locale, startWithinMs, onPartial)
            }
            val rescued = first.error !in TRANSIENT_ERRORS
            Log.i(TAG, "retry after error $transient: rescued=$rescued retries=$retries")
        }
        when {
            kind == RecogniserKind.ON_DEVICE && first.error in LANGUAGE_ERRORS -> {
                Log.w(TAG, "on-device recogniser has no $locale model (error ${first.error})")
                requestModel(locale)
                val fallback = defaultKind()
                kinds[locale] = fallback
                report(fallback, locale)
                if (fallback == RecogniserKind.UNAVAILABLE) first.result
                else once(fallback, locale, startWithinMs, onPartial).result
            }
            else -> first.result
        }
    }

    private fun report(kind: RecogniserKind, locale: String) {
        if (_kind.value == kind) return
        _kind.value = kind
        Log.i(TAG, "recogniser for $locale: $kind")
    }

    // -- Choosing the recogniser --------------------------------------------

    private suspend fun choose(locale: String): RecogniserKind {
        val onDevice = Build.VERSION.SDK_INT >= Build.VERSION_CODES.S &&
            SpeechRecognizer.isOnDeviceRecognitionAvailable(app)
        if (!onDevice) return defaultKind()
        // Before API 33 there is no way to ask; the first error 12/13 decides.
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return RecogniserKind.ON_DEVICE

        val support = onDeviceSupport(locale) ?: return RecogniserKind.ON_DEVICE
        Log.i(
            TAG,
            "on-device languages: installed=${support.installedOnDeviceLanguages} " +
                "pending=${support.pendingOnDeviceLanguages} supported=${support.supportedOnDeviceLanguages}",
        )
        if (support.installedOnDeviceLanguages.any { it.matches(locale) }) return RecogniserKind.ON_DEVICE
        if (support.supportedOnDeviceLanguages.any { it.matches(locale) }) requestModel(locale)
        return defaultKind()
    }

    private fun defaultKind() =
        if (SpeechRecognizer.isRecognitionAvailable(app)) RecogniserKind.DEFAULT else RecogniserKind.UNAVAILABLE

    /** Recognisers report either "pl-PL" or just "pl". */
    private fun String.matches(locale: String) =
        equals(locale, ignoreCase = true) || equals(locale.substringBefore('-'), ignoreCase = true)

    @RequiresApi(Build.VERSION_CODES.TIRAMISU)
    private suspend fun onDeviceSupport(locale: String): RecognitionSupport? {
        val recogniser = create(RecogniserKind.ON_DEVICE) ?: return null
        val answer = CompletableDeferred<RecognitionSupport?>()
        try {
            recogniser.checkRecognitionSupport(
                intent(locale, onDevice = true),
                app.mainExecutor,
                object : RecognitionSupportCallback {
                    override fun onSupportResult(support: RecognitionSupport) {
                        answer.complete(support)
                    }

                    override fun onError(error: Int) {
                        Log.w(TAG, "on-device support check failed: error $error")
                        answer.complete(null)
                    }
                },
            )
            return withTimeoutOrNull(SUPPORT_CHECK_MS) { answer.await() }
        } finally {
            recogniser.destroy()
        }
    }

    /** Ask the system, once per language, to download the on-device model. */
    private fun requestModel(locale: String) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU || !downloadRequested.add(locale)) return
        val recogniser = create(RecogniserKind.ON_DEVICE) ?: return
        runCatching { recogniser.triggerModelDownload(intent(locale, onDevice = true)) }
            .onSuccess { Log.i(TAG, "requested the on-device model for $locale") }
            .onFailure { Log.w(TAG, "model download request failed", it) }
        recogniser.destroy()
    }

    // -- One recognition session --------------------------------------------

    private class Attempt(val result: AsrResult, val error: Int? = null)

    private suspend fun once(
        kind: RecogniserKind,
        locale: String,
        startWithinMs: Long,
        onPartial: (String) -> Unit,
    ): Attempt = coroutineScope {
        // The previous recogniser, TTS or AudioRecord has just let go; an immediate start gets error 11.
        delay(SETTLE_MS)
        val recogniser = create(kind) ?: return@coroutineScope Attempt(AsrResult.Failed("asr.unavailable"))
        var speechStarted = false
        val outcome = CompletableDeferred<Attempt>()
        val limits = launch {
            delay(startWithinMs)
            if (!speechStarted) outcome.complete(Attempt(AsrResult.Silence))
            delay(MAX_UTTERANCE_MS)
            outcome.complete(Attempt(AsrResult.Silence))
        }
        try {
            recogniser.setRecognitionListener(object : RecognitionListener {
                override fun onBeginningOfSpeech() {
                    speechStarted = true
                }

                override fun onPartialResults(partialResults: Bundle?) {
                    partialResults.best()?.let {
                        speechStarted = true
                        onPartial(it)
                    }
                }

                override fun onResults(results: Bundle?) {
                    outcome.complete(
                        Attempt(results.best()?.let { AsrResult.Heard(it) } ?: AsrResult.Silence),
                    )
                }

                override fun onError(error: Int) {
                    val silent = error == SpeechRecognizer.ERROR_NO_MATCH ||
                        error == SpeechRecognizer.ERROR_SPEECH_TIMEOUT
                    outcome.complete(
                        Attempt(if (silent) AsrResult.Silence else AsrResult.Failed("asr.error_$error"), error),
                    )
                }

                override fun onReadyForSpeech(params: Bundle?) = Unit
                override fun onRmsChanged(rmsdB: Float) = Unit
                override fun onBufferReceived(buffer: ByteArray?) = Unit
                override fun onEndOfSpeech() = Unit
                override fun onEvent(eventType: Int, params: Bundle?) = Unit
            })
            recogniser.startListening(intent(locale, kind == RecogniserKind.ON_DEVICE))
            outcome.await().also { Log.i(TAG, "listened with $kind: ${it.result::class.simpleName} (error ${it.error})") }
        } finally {
            limits.cancel()
            recogniser.destroy()
        }
    }

    private fun Bundle?.best(): String? =
        this?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)?.firstOrNull()?.takeIf { it.isNotBlank() }

    private fun create(kind: RecogniserKind): SpeechRecognizer? = runCatching {
        if (kind == RecogniserKind.ON_DEVICE && Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            SpeechRecognizer.createOnDeviceSpeechRecognizer(app)
        } else {
            SpeechRecognizer.createSpeechRecognizer(app)
        }
    }.onFailure { Log.w(TAG, "cannot create the $kind recogniser", it) }.getOrNull()

    private fun intent(locale: String, onDevice: Boolean) =
        Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
            putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            putExtra(RecognizerIntent.EXTRA_LANGUAGE, locale)
            putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1)
            putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true)
            putExtra(RecognizerIntent.EXTRA_PREFER_OFFLINE, onDevice)
        }

    private companion object {
        const val TAG = "JessicaAsr"
        const val SETTLE_MS = 200L
        const val RETRY_MS = 400L
        const val TRANSIENT_RETRIES = 2
        const val SUPPORT_CHECK_MS = 3_000L
        const val MAX_UTTERANCE_MS = 30_000L

        /** ERROR_RECOGNIZER_BUSY and ERROR_SERVER_DISCONNECTED: seen when sessions follow each other closely. */
        val TRANSIENT_ERRORS = setOf(8, 11)

        /** ERROR_LANGUAGE_NOT_SUPPORTED and ERROR_LANGUAGE_UNAVAILABLE (constants of API 31). */
        val LANGUAGE_ERRORS = setOf(12, 13)
    }
}
