package os.blazen.jessica.voice

import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.flow
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.UnconfinedTestDispatcher
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.advanceUntilIdle
import kotlinx.coroutines.test.runTest
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import os.blazen.jessica.FakeAsr
import os.blazen.jessica.FakeBrain
import os.blazen.jessica.FakeSpeaker
import os.blazen.jessica.FakeWake
import os.blazen.jessica.brain.BrainException
import os.blazen.jessica.fakePhrases
import os.blazen.jessica.testCommands
import os.blazen.jessica.voice.AsrResult.Failed
import os.blazen.jessica.voice.AsrResult.Heard
import os.blazen.jessica.voice.AsrResult.Silence

@OptIn(ExperimentalCoroutinesApi::class)
class JessicaOrchestratorTest {

    private class Rig(
        test: TestScope,
        val asr: FakeAsr,
        answer: Flow<String> = flowOf("Odpowiedź."),
        stopByVoice: Boolean = false,
        freeConversation: Boolean = false,
    ) {
        val speaker = FakeSpeaker()
        val brain = FakeBrain(answer)
        val wake = FakeWake(asr)
        var chimes = 0
        val turns = mutableListOf<TurnStats>()
        val jessica = JessicaOrchestrator(
            asr, speaker, brain, testCommands(), fakePhrases, wake, test.backgroundScope,
            chime = { chimes++ },
            stopByVoice = { stopByVoice },
            freeConversation = { freeConversation },
            onTurn = { turns += it },
            clockMs = { test.testScheduler.currentTime },
        )
        val states = mutableListOf<String>()

        init {
            test.backgroundScope.launch(UnconfinedTestDispatcher(test.testScheduler)) {
                jessica.state.collect {
                    val name = it::class.simpleName!!
                    if (states.lastOrNull() != name) states += name
                }
            }
        }
    }

    @Test
    fun `wake, local command, answer, follow-up silence, idle`() = runTest {
        val rig = Rig(this, FakeAsr(Heard("Dżesika, która godzina?")))
        rig.jessica.onWake()
        advanceTimeBy(100)
        assertFalse(rig.wake.listening, "the wake listener must release the microphone")
        advanceTimeBy(30_000)

        assertEquals(listOf("Idle", "Listening", "Thinking", "Speaking", "FollowUp", "Idle"), rig.states)
        assertEquals(listOf("pl:reply_time[14:05]"), rig.speaker.spoken)
        assertEquals(emptyList<String>(), rig.brain.questions)
        assertEquals(1, rig.chimes)
        assertTrue(rig.wake.listening)
        assertFalse(rig.wake.overlapped)
    }

    @Test
    fun `follow-up runs without the wake word`() = runTest {
        val rig = Rig(this, FakeAsr(Heard("która godzina"), Heard("jaka jest dzisiaj data")))
        rig.jessica.tap()
        advanceTimeBy(60_000)
        assertEquals(
            listOf("pl:reply_time[14:05]", "pl:reply_date[czwartek, 24 grudnia 2026]"),
            rig.speaker.spoken,
        )
        assertEquals(0, rig.chimes)
        assertEquals(JessicaState.Idle, rig.jessica.state.value)
    }

    @Test
    fun `follow-up lasts eight seconds even when the recogniser gives up early`() = runTest {
        val rig = Rig(this, FakeAsr(Heard("która godzina"), Silence, Silence, Heard("ciszej")))
        rig.jessica.tap()
        advanceTimeBy(60_000)
        assertEquals("pl:reply_volume[20]", rig.speaker.spoken.last())
    }

    @Test
    fun `unmatched speech goes to paul and is spoken sentence by sentence`() = runTest {
        val rig = Rig(this, FakeAsr(Heard("Jessica opowiedz o wielorybach")), flowOf("Są duże.", "I mądre."))
        rig.jessica.onWake()
        advanceTimeBy(60_000)
        assertEquals(listOf("opowiedz o wielorybach"), rig.brain.questions)
        assertEquals(listOf("Są duże.", "I mądre."), rig.speaker.spoken)
        assertEquals("Są duże. I mądre.", rig.jessica.lastTurn.value?.reply)
    }

    @Test
    fun `paul timeout becomes a spoken fallback phrase`() = runTest {
        val late = flow<String> {
            delay(12_000)
            throw BrainException(BrainException.Reason.TIMEOUT)
        }
        val rig = Rig(this, FakeAsr(Heard("opowiedz o wielorybach")), late)
        rig.jessica.onWake()
        advanceTimeBy(60_000)
        assertEquals(listOf("pl:reply_asking_paul", "pl:reply_paul_unreachable"), rig.speaker.spoken)
        assertEquals(JessicaState.Idle, rig.jessica.state.value)
    }

    @Test
    fun `a rejected token is named`() = runTest {
        val rig = Rig(
            this,
            FakeAsr(Heard("opowiedz o wielorybach")),
            flow { throw BrainException(BrainException.Reason.UNAUTHORIZED) },
        )
        rig.jessica.onWake()
        advanceTimeBy(60_000)
        assertEquals(listOf("pl:reply_paul_unauthorized"), rig.speaker.spoken)
    }

    @Test
    fun `stop heard during speech silences her and ends the conversation`() = runTest {
        val rig = Rig(
            this,
            FakeAsr(Heard("opowiedz bajkę"), Heard("dawno dawno temu stop")),
            flowOf("Dawno, dawno temu.", "Za górami.", "Za lasami."),
            stopByVoice = true,
        )
        rig.jessica.onWake()
        advanceTimeBy(60_000)
        assertEquals(listOf("Dawno, dawno temu."), rig.speaker.spoken)
        assertTrue(rig.speaker.cutOff)
        assertEquals("Idle", rig.states.last())
        assertFalse("FollowUp" in rig.states)
    }

    @Test
    fun `her own words do not stop her`() = runTest {
        val rig = Rig(
            this,
            FakeAsr(Heard("co znaczy znak"), Heard("ten znak znaczy stop")),
            flowOf("Ten znak znaczy stop.", "Trzeba się zatrzymać."),
            stopByVoice = true,
        )
        rig.jessica.onWake()
        advanceTimeBy(60_000)
        assertEquals(2, rig.speaker.spoken.size)
    }

    @Test
    fun `stop in the follow-up returns to idle silently`() = runTest {
        for (word in listOf("stop", "Dość.", "cicho", "przestań", "quiet")) {
            val rig = Rig(this, FakeAsr(Heard("która godzina"), Heard(word), Heard("która godzina")))
            rig.jessica.tap()
            advanceTimeBy(60_000)
            assertEquals(1, rig.speaker.spoken.size, word)
            assertEquals(JessicaState.Idle, rig.jessica.state.value)
        }
    }

    @Test
    fun `tap during speech interrupts`() = runTest {
        val rig = Rig(this, FakeAsr(Heard("która godzina")))
        rig.jessica.tap()
        advanceTimeBy(800)
        assertEquals("Speaking", rig.states.last())
        rig.jessica.tap()
        advanceTimeBy(100)
        assertTrue(rig.speaker.cutOff)
        assertEquals(JessicaState.Idle, rig.jessica.state.value)
        assertTrue(rig.wake.listening)
    }

    @Test
    fun `the wake word alone is answered and waits for the request`() = runTest {
        val rig = Rig(this, FakeAsr(Heard("Dżesika"), Heard("która godzina")))
        rig.jessica.onWake()
        advanceTimeBy(60_000)
        assertEquals(listOf("pl:reply_listening", "pl:reply_time[14:05]"), rig.speaker.spoken)
    }

    @Test
    fun `a repeated wake word is answered only once`() = runTest {
        val rig = Rig(this, FakeAsr(Heard("Dżesika"), Heard("Dżesika"), Heard("dżesika"), Heard("która godzina")))
        rig.jessica.onWake()
        advanceTimeBy(60_000)
        assertEquals(listOf("pl:reply_listening", "pl:reply_time[14:05]"), rig.speaker.spoken)
    }

    @Test
    fun `language switch changes what she speaks and hears`() = runTest {
        val rig = Rig(this, FakeAsr(Heard("mów po angielsku"), Heard("what time is it")))
        rig.jessica.tap()
        advanceTimeBy(60_000)
        assertEquals(listOf("en:reply_language_en", "en:reply_time[2:05 PM]"), rig.speaker.spoken)
        assertEquals(listOf("pl", "en"), rig.asr.languages.take(2))
        assertTrue(rig.jessica.isLanguagePinned.value)
    }

    @Test
    fun `a recogniser failure is spoken, not silent`() = runTest {
        val rig = Rig(this, FakeAsr(Failed("asr.error_2")))
        rig.jessica.onWake()
        advanceTimeBy(60_000)
        assertEquals(listOf("pl:reply_asr_failed"), rig.speaker.spoken)
        assertEquals(JessicaState.Idle, rig.jessica.state.value)
    }

    @Test
    fun `a second wake during a conversation is ignored`() = runTest {
        val rig = Rig(this, FakeAsr(Heard("która godzina")))
        rig.jessica.onWake()
        advanceTimeBy(700)
        rig.jessica.onWake()
        advanceTimeBy(60_000)
        advanceUntilIdle()
        assertEquals(1, rig.chimes)
    }

    // -- Follow-up speech that is not addressed to her ------------------------

    @Test
    fun `room speech in the follow-up is dropped without sound or network`() = runTest {
        val rig = Rig(this, FakeAsr(Heard("która godzina"), Heard("a teraz przechodzimy do gości"), Heard("która godzina")))
        rig.jessica.onWake()
        advanceTimeBy(60_000)
        assertEquals(1, rig.speaker.spoken.size)
        assertEquals(emptyList<String>(), rig.brain.questions)
        assertEquals(listOf("local:what_time", "dropped"), rig.turns.map { it.route })
        assertEquals(JessicaState.Idle, rig.jessica.state.value)
        assertEquals("która godzina", rig.jessica.lastTurn.value?.transcript)
    }

    @Test
    fun `a household command from the room is dropped too`() = runTest {
        val rig = Rig(this, FakeAsr(Heard("która godzina"), Heard("a teraz prognoza pogody")))
        rig.jessica.onWake()
        advanceTimeBy(60_000)
        assertEquals("dropped", rig.turns.last().route)
        assertEquals(1, rig.speaker.spoken.size)
    }

    @Test
    fun `the wake word in the follow-up reaches paul`() = runTest {
        val rig = Rig(this, FakeAsr(Heard("która godzina"), Heard("Dżesika opowiedz o wielorybach")))
        rig.jessica.onWake()
        advanceTimeBy(60_000)
        assertEquals(listOf("opowiedz o wielorybach"), rig.brain.questions)
    }

    @Test
    fun `the wake word alone in the follow-up opens a full turn`() = runTest {
        val rig = Rig(this, FakeAsr(Heard("która godzina"), Heard("Dżesika"), Heard("opowiedz o wielorybach")))
        rig.jessica.onWake()
        advanceTimeBy(60_000)
        assertEquals(listOf("opowiedz o wielorybach"), rig.brain.questions)
    }

    @Test
    fun `an answer to her question reaches paul`() = runTest {
        val rig = Rig(
            this,
            FakeAsr(Heard("polecisz mi film"), Heard("raczej komedię")),
            flowOf("Chętnie.", "Wolisz komedię czy dramat?"),
        )
        rig.jessica.onWake()
        advanceTimeBy(60_000)
        assertEquals(listOf("polecisz mi film", "raczej komedię"), rig.brain.questions)
    }

    @Test
    fun `free conversation accepts everything`() = runTest {
        val rig = Rig(
            this,
            FakeAsr(Heard("która godzina"), Heard("a co było wczoraj")),
            freeConversation = true,
        )
        rig.jessica.onWake()
        advanceTimeBy(60_000)
        assertEquals(listOf("a co było wczoraj"), rig.brain.questions)
    }

    @Test
    fun `a turn is timed`() = runTest {
        val slow = flow {
            delay(2_000)
            emit("Są duże.")
        }
        val rig = Rig(this, FakeAsr(Heard("opowiedz o wielorybach")), slow)
        rig.jessica.onWake()
        advanceTimeBy(60_000)
        assertEquals(listOf(TurnStats("paul", asrMs = 500, thinkMs = 2_000, speakMs = 1_000)), rig.turns)
    }

    // -- Reminders ------------------------------------------------------------

    @Test
    fun `a reminder waits for the conversation to end`() = runTest {
        val rig = Rig(this, FakeAsr(Heard("która godzina")))
        rig.jessica.onWake()
        advanceTimeBy(700)
        var spoken: Boolean? = null
        backgroundScope.launch { spoken = rig.jessica.announceWhenFree("Przypomnienie.", stoppable = false) }
        advanceTimeBy(5_000)
        assertEquals(listOf("pl:reply_time[14:05]"), rig.speaker.spoken)
        advanceTimeBy(60_000)
        assertEquals("Przypomnienie.", rig.speaker.spoken.last())
        assertEquals(true, spoken)
        assertTrue(rig.wake.listening)
    }

    @Test
    fun `a reminder that must not listen keeps the microphone closed`() = runTest {
        val rig = Rig(this, FakeAsr(), stopByVoice = true)
        backgroundScope.launch { rig.jessica.announceWhenFree("Przypomnienie.", stoppable = false) }
        advanceTimeBy(10_000)
        assertEquals(listOf("Przypomnienie."), rig.speaker.spoken)
        assertEquals(emptyList<String>(), rig.asr.languages)
    }

    @Test
    fun `only a reminder asks for the alarm volume`() = runTest {
        val rig = Rig(this, FakeAsr(Heard("która godzina")))
        rig.jessica.onWake()
        advanceTimeBy(700)
        backgroundScope.launch { rig.jessica.announceWhenFree("Przypomnienie.", stoppable = false, alarm = true) }
        advanceTimeBy(65_000)
        assertEquals("Przypomnienie.", rig.speaker.spoken.last())
        assertEquals(listOf(false, true), rig.speaker.alarms)
    }
}
