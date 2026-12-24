package os.blazen.jessica.brain

import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test

class SentenceSplitterTest {

    private fun split(text: String, chunk: Int = 3): List<String> {
        val splitter = SentenceSplitter()
        return text.chunked(chunk).flatMap(splitter::push) + listOfNotNull(splitter.flush())
    }

    @Test
    fun `cuts at sentence ends whatever the chunks`() {
        for (chunk in 1..20) {
            assertEquals(
                listOf("Tak!", "To prawda.", "Czy coś jeszcze?"),
                split("Tak! To prawda. Czy coś jeszcze?", chunk),
            )
        }
    }

    @Test
    fun `keeps abbreviations, dates and decimals together`() {
        val text = "Spotkanie jest 24. grudnia o godz. 15.30, np. w domu. Potem kolacja."
        assertEquals(listOf("Spotkanie jest 24. grudnia o godz. 15.30, np. w domu.", "Potem kolacja."), split(text))
        assertEquals(listOf("Mam ich 5.", "To dużo."), split("Mam ich 5. To dużo."))
    }

    @Test
    fun `drops markdown and lines without words`() {
        assertEquals(listOf("Lista", "pierwsza", "druga"), split("**Lista**\n\n- pierwsza\n- druga\n---\n"))
    }

    @Test
    fun `releases the first sentence as soon as the second begins`() {
        val splitter = SentenceSplitter()
        assertEquals(emptyList<String>(), splitter.push("Dzień dobry."))
        assertEquals(listOf("Dzień dobry."), splitter.push(" J"))
    }
}
