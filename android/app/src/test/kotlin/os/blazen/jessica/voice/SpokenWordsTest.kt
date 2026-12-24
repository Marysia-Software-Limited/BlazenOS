package os.blazen.jessica.voice

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test

class SpokenWordsTest {

    @Test
    fun `strips the usual spellings of the wake word`() {
        for (name in listOf(
            "Dżesika", "dżesiko,", "Jessica", "Jessico", "Jesika", "Dżessika", "Dżesica", "Hej Dżesika", "ok jessica",
            "DŻESIKO!", "Dzesika",
        )) {
            assertEquals("która godzina", SpokenWords.stripWakeWord("$name która godzina?"), name)
        }
    }

    @Test
    fun `leaves other words alone`() {
        assertEquals("jesień jest piękna", SpokenWords.stripWakeWord("jesień jest piękna."))
        assertEquals("kim jest Jessica Alba", SpokenWords.stripWakeWord("kim jest Jessica Alba?"))
        assertEquals("hej co słychać", SpokenWords.stripWakeWord("hej co słychać"))
        assertEquals("", SpokenWords.stripWakeWord("Dżesika."))
    }

    @Test
    fun `stop is a whole utterance`() {
        assertTrue(SpokenWords.isStop("Dżesika, stop!"))
        assertFalse(SpokenWords.isStop("gdzie jest przystanek stop"))
    }

    @Test
    fun `stop over her own speech`() {
        assertTrue(SpokenWords.isStopDuring("było sobie królestwo przestań", "Było sobie królestwo za górami."))
        assertFalse(SpokenWords.isStopDuring("powiedz stop", "Gdy chcesz przerwać, powiedz stop."))
        assertTrue(SpokenWords.isStopDuring("stop", "Autobus stoi na przystanku nonstop."))
    }
}
