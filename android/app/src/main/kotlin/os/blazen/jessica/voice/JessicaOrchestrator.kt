package os.blazen.jessica.voice

import android.util.Log
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.cancelChildren
import kotlinx.coroutines.channels.Channel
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
import os.blazen.jessica.brain.Route
import os.blazen.jessica.core.IntentMatch

/**
 * Drives the conversation:
 *
 *     Idle ─(wake word | tap)→ Listening → Thinking → Speaking → FollowUp ─┐
 *       ↑                          ↑                                 │     │
 *       └── silence / "stop" ──────┴───────── more speech ───────────┴─────┘
 *
 * In the follow-up she acts only on speech meant for her: a command of the
 * tablet, an answer to her own question, or a sentence with the wake word.
 * Anything else is dropped without a sound or a request to paul, unless
 * [freeConversation] is on.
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
    private val freeConversation: () -> Boolean = { false },
    private val onTurn: (TurnStats) -> Unit = {},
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

    private val injected = Channel<String>(Channel.CONFLATED)

    /** When the first sentence of the current turn went to the speaker. */
    private var speechStartMs: Long? = null
    private var speechFailed = false

    /** Mic button: starts a conversation when idle, ends the current one otherwise. */
    fun tap() {
        if (state.value == JessicaState.Idle) converse() else interrupt()
    }

    /** The wake word was heard. */
    fun onWake() = converse(playChime = true)

    /** Test hook: act as if [transcript] had been heard, now or at the next listening. */
    fun inject(transcript: String) {
        if (conversation?.isCompleted == false) injected.trySend(transcript)
        else converse(first = AsrResult.Heard(transcript))
    }

    /** Speak [text] outside a conversation (voice test). */
    fun announce(text: String) {
        exclusively { say(text, transcript = "") }
    }

    /**
     * Speak [text] as soon as no conversation is running. Returns false when speech
     * failed. With [stoppable] false the microphone stays closed; with [alarm] it
     * plays at the alarm volume.
     */
    suspend fun announceWhenFree(text: String, stoppable: Boolean, alarm: Boolean = false): Boolean {
        var spoken = false
        while (true) {
            conversation?.join()
            val job = exclusively {
                spoken = true // a user who interrupts has heard it
                speechFailed = false
                speak(flowOf(text), transcript = "", stoppable, alarm)
                spoken = !speechFailed
            } ?: continue
            job.join()
            return spoken
        }
    }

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
        // False only in the follow-up, where the room may be talking to somebody else.
        var addressed = true
        // "Słucham?" is said once per wait, however often the wake word is repeated.
        var prompted = false
        var asrStart = clockMs()
        var heard = first ?: listen(addressed)
        while (true) {
            when (heard) {
                AsrResult.Silence -> return@exclusively
                is AsrResult.Failed -> {
                    Log.w(TAG, "speech recognition failed: ${heard.reason}")
                    _state.value = JessicaState.Error(heard.reason)
                    say(phrases.text(R.string.reply_asr_failed, language.value), transcript = "")
                    return@exclusively
                }
                is AsrResult.Heard -> {
                    val utterance = SpokenWords.stripWakeWord(heard.transcript)
                    if (utterance.isEmpty()) {
                        addressed = true // only the wake word: wait for the request
                        if (!prompted) {
                            prompted = true
                            say(phrases.text(R.string.reply_listening, language.value), transcript = "")
                        }
                    } else {
                        val named = addressed || SpokenWords.startsWithWakeWord(heard.transcript)
                        if (!turn(utterance, named, asrMs = clockMs() - asrStart)) return@exclusively
                        addressed = false
                        prompted = false
                    }
                }
            }
            asrStart = clockMs()
            heard = listen(addressed)
        }
    }

    /** One utterance, timed. Returns whether to keep listening without the wake word. */
    private suspend fun turn(utterance: String, addressed: Boolean, asrMs: Long): Boolean {
        val start = clockMs()
        val match = commands.match(utterance, language.value)
        val route = match?.let { Commands.routeOf(it.name) } ?: Route.PAUL
        val label = when {
            SpokenWords.isStop(utterance) -> "stop"
            !addressed && !acceptsUnaddressed(route) -> "dropped"
            route == Route.LOCAL -> "local:${match?.name}"
            route == Route.NOT_YET -> "notyet:${match?.name}"
            else -> "paul"
        }
        speechStartMs = null
        try {
            return label != "stop" && label != "dropped" && answer(match, utterance)
        } finally {
            val end = clockMs()
            val speech = speechStartMs ?: end
            onTurn(TurnStats(label, asrMs, thinkMs = speech - start, speakMs = end - speech))
        }
    }

    /** Whether to act on follow-up speech that does not start with the wake word. */
    private fun acceptsUnaddressed(route: Route): Boolean =
        freeConversation() || route == Route.LOCAL ||
            lastTurn.value?.reply?.trimEnd(' ', '"', '”', ')')?.endsWith('?') == true

    /** Runs [block] with the microphone and speaker to itself; null when a conversation is already on. */
    private fun exclusively(block: suspend () -> Unit): Job? {
        if (conversation?.isCompleted == false) return null
        return scope.launch {
            injected.tryReceive() // left over from an interrupted conversation
            try {
                wake.pause()
                block()
            } finally {
                _state.value = JessicaState.Idle
                wake.resume()
            }
        }.also { conversation = it }
    }

    /** Listen for up to [LISTEN_MS]; recognisers that give up on silence earlier are restarted. */
    private suspend fun listen(addressed: Boolean): AsrResult {
        fun show(partial: String) {
            _state.value =
                if (addressed) JessicaState.Listening(language.value, partial)
                else JessicaState.FollowUp(language.value, partial)
        }
        show("")
        val deadline = clockMs() + LISTEN_MS
        while (true) {
            val left = deadline - clockMs()
            if (left < MIN_LISTEN_MS) return AsrResult.Silence
            val result = hear(left, ::show)
            if (result != AsrResult.Silence) return result
        }
    }

    private suspend fun hear(withinMs: Long, onPartial: (String) -> Unit): AsrResult = coroutineScope {
        val ear = async { asr.listen(language.value, withinMs, onPartial) }
        select {
            ear.onAwait { it }
            injected.onReceive { AsrResult.Heard(it) }
        }.also { ear.cancel() }
    }

    private suspend fun answer(match: IntentMatch?, utterance: String): Boolean {
        val lang = language.value
        _state.value = JessicaState.Thinking(utterance, lang)
        return when (val outcome = commands.run(match, utterance, lang)) {
            is Outcome.Say -> say(outcome.text, utterance) && !outcome.endsConversation
            is Outcome.SwitchLanguage -> {
                outcome.language?.let(::pinLanguage) ?: unpinLanguage()
                val id = if (language.value == "en") R.string.reply_language_en else R.string.reply_language_pl
                say(phrases.text(id, language.value), utterance)
            }
            Outcome.Stop -> false
            Outcome.RepeatLast ->
                say(lastTurn.value?.reply ?: phrases.text(R.string.reply_nothing_to_repeat, lang), utterance)
            Outcome.AskPaul -> speak(askPaul(utterance, lang), utterance)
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
    private suspend fun speak(
        sentences: Flow<String>,
        transcript: String,
        stoppable: Boolean = true,
        alarm: Boolean = false,
    ): Boolean = coroutineScope {
        val lang = language.value
        val said = StringBuilder()
        val started = CompletableDeferred<Unit>()
        val speaking = async {
            speaker.speak(
                sentences.onEach { sentence ->
                    if (said.isEmpty()) speechStartMs = clockMs() else said.append(' ')
                    said.append(sentence)
                    _state.value = JessicaState.Speaking(said.toString(), lang)
                    _lastTurn.value = Turn(transcript, said.toString(), lang)
                    started.complete(Unit)
                },
                lang,
                alarm,
            )
        }
        val stopped = async {
            started.await()
            if (stoppable && stopByVoice()) hearStop(lang) { said.toString() } else awaitCancellation()
        }
        val finished = select {
            speaking.onAwait { ok ->
                if (!ok) {
                    speechFailed = true
                    Log.e(TAG, "speech output failed")
                }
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
        private const val FILLER_MS = 4_000L
        private const val EAR_WINDOW_MS = 30_000L
        private const val MAX_EAR_FAILURES = 2
    }
}

/**
 * Timing of one turn, free of anything that was said.
 *
 * [route] is `local:<intent>`, `notyet:<intent>`, `paul`, `stop` or `dropped`.
 * [asrMs] runs from opening the recogniser to its result, so it includes the
 * user's own speech; [thinkMs] from there to the first sentence.
 */
data class TurnStats(val route: String, val asrMs: Long, val thinkMs: Long, val speakMs: Long)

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
