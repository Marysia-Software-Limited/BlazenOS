package os.blazen.jessica.voice

import android.util.Log
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.cancelChildren
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.catch
import kotlinx.coroutines.flow.channelFlow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.flow.onEach
import kotlinx.coroutines.launch
import kotlinx.coroutines.selects.select
import os.blazen.jessica.R
import os.blazen.jessica.brain.Brain
import os.blazen.jessica.brain.BrainException
import os.blazen.jessica.brain.Commands
import os.blazen.jessica.brain.Outcome
import os.blazen.jessica.brain.Phrases

/**
 * Drives the conversation:
 *
 *     Idle ─(wake word | tap)→ Listening → Thinking → Speaking → FollowUp ─┐
 *       ↑                          ↑                                 │     │
 *       └── silence / "stop" ──────┴───────── more speech ───────────┴─────┘
 *
 * One conversation runs at a time. It takes the microphone from the wake
 * listener for its whole length, so Jessica never wakes on her own voice.
 *
 * Polish is the default; the language can be pinned from the UI or by voice
 * (docs/13-LANGUAGES.md).
 */
class JessicaOrchestrator(
    private val asr: Asr,
    private val speaker: Speaker,
    private val brain: Brain,
    private val commands: Commands,
    private val phrases: Phrases,
    private val wake: WakeGate,
    private val scope: CoroutineScope,
    private val chime: suspend () -> Unit = {},
    private val stopByVoice: () -> Boolean = { true },
    private val clockMs: () -> Long = { System.nanoTime() / 1_000_000 },
) {

    private val _state = MutableStateFlow<JessicaState>(JessicaState.Idle)
    val state: StateFlow<JessicaState> = _state.asStateFlow()

    private val _language = MutableStateFlow("pl")
    /** Current language tag ("pl" or "en"). */
    val language: StateFlow<String> = _language.asStateFlow()

    private val _isLanguagePinned = MutableStateFlow(false)
    val isLanguagePinned: StateFlow<Boolean> = _isLanguagePinned.asStateFlow()

    private val _lastTurn = MutableStateFlow<Turn?>(null)
    /** The most recent (transcript, reply) pair the user can re-read. */
    val lastTurn: StateFlow<Turn?> = _lastTurn.asStateFlow()

    private var conversation: Job? = null

    /** Mic button: starts a conversation when idle, ends the current one otherwise. */
    fun tap() {
        if (state.value == JessicaState.Idle) converse() else interrupt()
    }

    /** The wake word was heard. */
    fun onWake() = converse(playChime = true)

    /** Run a conversation as if [transcript] had been heard first. */
    fun inject(transcript: String) = converse(first = AsrResult.Heard(transcript))

    /** Speak [text] outside a conversation (voice test). */
    fun announce(text: String) = exclusively { say(text, transcript = "") }

    /** Silence speech, release the microphone and return to idle. */
    fun interrupt() {
        conversation?.cancel()
    }

    fun pinLanguage(lang: String) {
        _language.value = lang
        _isLanguagePinned.value = true
    }

    fun unpinLanguage() {
        _isLanguagePinned.value = false
        _language.value = "pl"
    }

    private fun converse(first: AsrResult? = null, playChime: Boolean = false) = exclusively {
        if (playChime) chime()
        var heard = first ?: listen { JessicaState.Listening(language.value, it) }
        while (true) {
            val continues = when (heard) {
                is AsrResult.Heard -> answer(SpokenWords.stripWakeWord(heard.transcript))
                AsrResult.Silence -> false
                is AsrResult.Failed -> {
                    Log.w(TAG, "speech recognition failed: ${heard.reason}")
                    _state.value = JessicaState.Error(heard.reason)
                    say(phrases.text(R.string.reply_asr_failed, language.value), transcript = "")
                    false
                }
            }
            if (!continues) return@exclusively
            heard = listen { JessicaState.FollowUp(language.value, it) }
        }
    }

    private fun exclusively(block: suspend () -> Unit) {
        if (conversation?.isCompleted == false) return
        conversation = scope.launch {
            try {
                wake.pause()
                block()
            } finally {
                _state.value = JessicaState.Idle
                wake.resume()
            }
        }
    }

    /** Listen for up to [LISTEN_MS]; recognisers that give up on silence earlier are restarted. */
    private suspend fun listen(shown: (partial: String) -> JessicaState): AsrResult {
        _state.value = shown("")
        val deadline = clockMs() + LISTEN_MS
        while (true) {
            val left = deadline - clockMs()
            if (left < MIN_LISTEN_MS) return AsrResult.Silence
            val result = asr.listen(language.value, left) { _state.value = shown(it) }
            if (result != AsrResult.Silence) return result
            delay(RELISTEN_PAUSE_MS)
        }
    }

    /** Handle one utterance. Returns whether to keep listening without the wake word. */
    private suspend fun answer(utterance: String): Boolean {
        if (utterance.isEmpty()) return true // only the wake word: wait for the request
        if (SpokenWords.isStop(utterance)) return false
        val lang = language.value
        _state.value = JessicaState.Thinking(utterance, lang)
        return when (val outcome = commands.handle(utterance, lang)) {
            is Outcome.Say -> say(outcome.text, utterance) && !outcome.endsConversation
            is Outcome.SwitchLanguage -> {
                outcome.language?.let(::pinLanguage) ?: unpinLanguage()
                val id = if (language.value == "en") R.string.reply_language_en else R.string.reply_language_pl
                say(phrases.text(id, language.value), utterance)
            }
            Outcome.Stop -> false
            Outcome.RepeatLast ->
                say(lastTurn.value?.reply ?: phrases.text(R.string.reply_nothing_to_repeat, lang), utterance)
            Outcome.AskPaul -> {
                Log.i(TAG, "no local command, asking paul")
                speak(askPaul(utterance, lang), utterance)
            }
        }
    }

    /** Paul's answer; every failure becomes a spoken phrase, a slow start a spoken "one moment". */
    private fun askPaul(question: String, language: String): Flow<String> = channelFlow {
        val filler = launch {
            delay(FILLER_MS)
            send(phrases.text(R.string.reply_asking_paul, language))
        }
        brain.ask(question, language).collect {
            filler.cancel()
            send(it)
        }
    }.catch { e ->
        if (e !is BrainException) throw e
        Log.w(TAG, "paul failed: ${e.reason}")
        val id = when (e.reason) {
            BrainException.Reason.UNREACHABLE, BrainException.Reason.TIMEOUT -> R.string.reply_paul_unreachable
            BrainException.Reason.UNAUTHORIZED -> R.string.reply_paul_unauthorized
            BrainException.Reason.SERVER -> R.string.reply_paul_error
        }
        emit(phrases.text(id, language))
    }

    private suspend fun say(text: String, transcript: String): Boolean = speak(flowOf(text), transcript)

    /** Speak [sentences]. Returns false when the user stopped her or speech failed. */
    private suspend fun speak(sentences: Flow<String>, transcript: String): Boolean = coroutineScope {
        val lang = language.value
        val said = StringBuilder()
        val started = CompletableDeferred<Unit>()
        val speaking = async {
            speaker.speak(
                sentences.onEach { sentence ->
                    if (said.isNotEmpty()) said.append(' ')
                    said.append(sentence)
                    _state.value = JessicaState.Speaking(said.toString(), lang)
                    _lastTurn.value = Turn(transcript, said.toString(), lang)
                    started.complete(Unit)
                },
                lang,
            )
        }
        val stopped = async {
            started.await()
            if (stopByVoice()) hearStop(lang) { said.toString() } else awaitCancellation()
        }
        val finished = select {
            speaking.onAwait { ok ->
                if (!ok) Log.e(TAG, "speech output failed")
                ok
            }
            stopped.onAwait {
                Log.i(TAG, "stopped by voice")
                false
            }
        }
        coroutineContext.cancelChildren()
        finished
    }

    /** Returns once a stop word is heard over Jessica's own [spoken] words. */
    private suspend fun hearStop(language: String, spoken: () -> String): Unit = coroutineScope {
        val heard = CompletableDeferred<Unit>()
        val ear = launch {
            var failures = 0
            while (failures < MAX_EAR_FAILURES) {
                val result = asr.listen(language, EAR_WINDOW_MS) {
                    if (SpokenWords.isStopDuring(it, spoken())) heard.complete(Unit)
                }
                if (result is AsrResult.Heard && SpokenWords.isStopDuring(result.transcript, spoken())) {
                    heard.complete(Unit)
                }
                if (result is AsrResult.Failed) failures++
                delay(RELISTEN_PAUSE_MS)
            }
            Log.w(TAG, "voice stop is off for this answer")
        }
        heard.await()
        ear.cancel()
    }

    companion object {
        private const val TAG = "Jessica"
        const val LISTEN_MS = 8_000L
        private const val MIN_LISTEN_MS = 1_000L
        private const val RELISTEN_PAUSE_MS = 150L
        private const val FILLER_MS = 4_000L
        private const val EAR_WINDOW_MS = 30_000L
        private const val MAX_EAR_FAILURES = 2
    }
}

/** Coarse-grained UI state. */
sealed interface JessicaState {
    data object Idle : JessicaState
    data class Listening(val language: String, val partial: String) : JessicaState
    data class Thinking(val transcript: String, val language: String) : JessicaState
    data class Speaking(val text: String, val language: String) : JessicaState
    /** Listening again after an answer, without the wake word. */
    data class FollowUp(val language: String, val partial: String) : JessicaState
    data class Error(val reason: String) : JessicaState
}

/** A completed turn: what the user said, what Jessica replied, in which language. */
data class Turn(val transcript: String, val reply: String, val language: String)
