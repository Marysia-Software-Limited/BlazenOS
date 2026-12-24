package os.blazen.jessica.voice

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Test

class PickVoiceTest {

    private val voices = listOf(
        VoiceOption("pl-network", "pl", 500, needsNetwork = true, installed = true),
        VoiceOption("pl-low", "pl", 300, needsNetwork = false, installed = true),
        VoiceOption("pl-high", "pl", 400, needsNetwork = false, installed = true),
        VoiceOption("pl-missing", "pl", 500, needsNetwork = false, installed = false),
        VoiceOption("en", "en", 500, needsNetwork = false, installed = true),
    )

    @Test
    fun `prefers the best installed offline voice`() {
        assertEquals("pl-high", pickVoice(voices, "pl")?.name)
        assertEquals("pl-network", pickVoice(voices.take(1), "pl")?.name)
        assertNull(pickVoice(voices, "de"))
    }

    @Test
    fun `a chosen voice wins while it is usable`() {
        assertEquals("pl-low", pickVoice(voices, "pl", "pl-low")?.name)
        assertEquals("pl-high", pickVoice(voices, "pl", "pl-missing")?.name)
    }
}
