package os.blazen.jessica.brain

/** Cuts a streamed answer into sentences so that speech can start with the first one. */
class SentenceSplitter {

    private val buffer = StringBuilder()

    /** Add a chunk; returns the sentences it completed. */
    fun push(chunk: String): List<String> {
        buffer.append(chunk)
        val out = mutableListOf<String>()
        while (true) {
            val end = sentenceEnd() ?: break
            clean(buffer.substring(0, end))?.let(out::add)
            buffer.delete(0, end)
        }
        return out
    }

    /** The unfinished rest, once the stream has ended. */
    fun flush(): String? = clean(buffer.toString()).also { buffer.clear() }

    /** Index just after the first complete sentence; needs to see what follows the full stop. */
    private fun sentenceEnd(): Int? {
        for (i in buffer.indices) {
            val c = buffer[i]
            if (c == '\n') return i + 1
            if (c !in ".!?…") continue
            val next = (i + 1 until buffer.length).firstOrNull { !buffer[it].isWhitespace() } ?: return null
            if (next == i + 1) continue
            if (c == '.' && !endsSentence(i, buffer[next])) continue
            return i + 1
        }
        return null
    }

    private fun endsSentence(dot: Int, next: Char): Boolean {
        val word = buffer.substring(0, dot).takeLastWhile { it.isLetterOrDigit() }.lowercase()
        return when {
            word in ABBREVIATIONS -> false
            word.isNotEmpty() && word.all(Char::isDigit) -> next.isUpperCase() // "24. grudnia"
            word.length == 1 && word[0].isLetter() -> false // initials
            else -> true
        }
    }

    /** Drop markdown the model may still produce; null when nothing speakable is left. */
    private fun clean(text: String): String? =
        text.replace(MARKDOWN, "").replace(BULLET, "").trim().takeIf { t -> t.any(Char::isLetterOrDigit) }

    private companion object {
        val MARKDOWN = Regex("[*_`#]+")
        val BULLET = Regex("""^\s*[-•]\s+""")
        val ABBREVIATIONS = setOf(
            "np", "tzn", "tzw", "godz", "ul", "al", "dr", "prof", "inż", "mgr", "św", "wg", "nr",
            "mr", "mrs", "ms", "vs",
        )
    }
}
