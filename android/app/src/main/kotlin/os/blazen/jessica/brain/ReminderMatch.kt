package os.blazen.jessica.brain

import os.blazen.jessica.data.Reminder

/**
 * Finds the reminder meant by "usuń przypomnienie o herbacie", whatever the Polish endings.
 * The word stems come from the Rust core (`jessica_core::reminder_keys`); those here are the
 * fallback without `libjessica_ffi.so` (JVM tests).
 */
internal object ReminderMatch {

    private val WORD = Regex("""\p{L}+|\d+""")

    /** Words that name no reminder. */
    private val EMPTY = setOf(
        "o", "na", "w", "we", "z", "ze", "za", "do", "od", "i", "u", "to", "ten", "te", "tym", "że", "żeby", "mi",
        "mam", "mnie", "mój", "moje", "się", "proszę", "a", "an", "the", "about", "for", "at", "in", "on", "of",
        "and", "my", "me", "that", "please",
    )

    private val ENDINGS = listOf(
        "iami", "iach", "iom", "ami", "ach", "iem", "iej", "om", "em", "ie", "ia", "ią", "ię", "iu", "io", "ej", "ów",
        "owi", "a", "ą", "e", "ę", "i", "o", "u", "y", "s",
    ).sortedByDescending { it.length }

    /** The words of [subject] that say something. */
    fun words(subject: String): List<String> =
        WORD.findAll(subject.lowercase()).map { it.value }.filter { it !in EMPTY }.toList()

    /**
     * The reminders that share the most words with [words]; empty when none shares any.
     * [keysOf] gives the core's stems, of which [words] are then some, or null without the core.
     */
    fun best(
        words: List<String>,
        reminders: List<Reminder>,
        keysOf: (String) -> List<String>? = { null },
    ): List<Reminder> {
        val scores = reminders.associateWith { reminder ->
            val keys = keysOf(reminder.text)
            if (keys != null) {
                words.count { it in keys }
            } else {
                val own = words(reminder.text)
                words.count { word -> own.any { same(it, word) } }
            }
        }
        val best = scores.values.maxOrNull() ?: 0
        return if (best == 0) emptyList() else reminders.filter { scores[it] == best }
    }

    /** Equal stems; longer ones may differ in the last consonant (herbat-ę, herbac-ie). */
    private fun same(a: String, b: String): Boolean {
        val x = stem(a)
        val y = stem(b)
        return x == y || (x.length == y.length && x.length >= 4 && x.dropLast(1) == y.dropLast(1))
    }

    private fun stem(word: String): String {
        val ending = ENDINGS.firstOrNull { word.endsWith(it) && word.length - it.length >= 3 } ?: return word
        return word.removeSuffix(ending)
    }
}
