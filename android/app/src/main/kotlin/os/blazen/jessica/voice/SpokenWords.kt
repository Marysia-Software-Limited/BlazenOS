package os.blazen.jessica.voice

/** Text-level handling of the wake word and of the "stop" commands. */
object SpokenWords {

    /** The wake word and the spellings speech recognisers give it, with an optional "hej"/"ok". */
    private val WAKE_PREFIX = Regex(
        """^\s*(?:(?:hej|hey|ok|okej|okay)[\s,]+)?""" +
            """(?:d[żzź]+[ey]s+[iy]+[ck]+(?:a|o|ą|ę|i|u)?|jess?[iy][ck]+(?:a|o|ą|ę|i)?|gess?ica|d[żz]ess?ica)""" +
            """(?=$|[\s,.!?…])[\s,.!?…]*""",
        RegexOption.IGNORE_CASE,
    )

    private val STOP = setOf(
        "stop", "dość", "dosyć", "cicho", "cisza", "przestań", "wystarczy", "zamilcz",
        "quiet", "be quiet", "enough", "shut up",
    )

    private val EDGES = charArrayOf(' ', '.', ',', '!', '?', '…')

    /** [transcript] without a leading wake word and without edge punctuation. */
    fun stripWakeWord(transcript: String): String =
        transcript.replaceFirst(WAKE_PREFIX, "").trim(*EDGES)

    /** True when [transcript] is addressed to Jessica by name. */
    fun startsWithWakeWord(transcript: String): Boolean = WAKE_PREFIX.containsMatchIn(transcript)

    /** True when the whole utterance is a stop command. */
    fun isStop(transcript: String): Boolean =
        stripWakeWord(transcript).lowercase() in STOP

    /**
     * True when [transcript], heard while Jessica says [spoken], ends with a
     * stop word that is not part of her own sentence.
     */
    fun isStopDuring(transcript: String, spoken: String): Boolean {
        if (isStop(transcript)) return !contains(spoken, stripWakeWord(transcript))
        val last = transcript.trim(*EDGES).substringAfterLast(' ').lowercase()
        return last in STOP && !contains(spoken, last)
    }

    private fun contains(spoken: String, words: String) =
        Regex("""(?<![\p{L}])${Regex.escape(words)}(?![\p{L}])""", RegexOption.IGNORE_CASE).containsMatchIn(spoken)
}
