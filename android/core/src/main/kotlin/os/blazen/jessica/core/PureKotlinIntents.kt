package os.blazen.jessica.core

import java.util.regex.Pattern

/**
 * Fallback intent matcher for builds without `libjessica_ffi.so`.
 *
 * **Not** a YAML parser — it reads only the shape used by
 * `configs/intents/system.yaml` (one `- name:` per intent, `triggers:` with
 * `en:`/`pl:` lists, `action:`, `tool:`). Matching follows
 * `domains/jessica-core/src/intent.rs`: first intent wins, the given
 * language is tried before the other one. New business logic belongs in Rust.
 */
internal class PureKotlinIntents {

    private class Trigger(val pattern: Pattern, val groups: List<String>)

    private class Entry(val name: String) {
        var action = "query"
        var tool: String? = null
        val triggers = mutableMapOf<String, MutableList<Trigger>>()
    }

    private var entries = listOf<Entry>()

    fun load(yaml: String): Boolean {
        val loaded = mutableListOf<Entry>()
        var inTriggers = false
        var language: String? = null

        for (raw in yaml.lineSequence()) {
            val line = raw.trim()
            if (line.isEmpty() || line.startsWith("#")) continue
            if (line.startsWith("- name:")) {
                loaded += Entry(line.substringAfter(':').trim())
                inTriggers = false
                continue
            }
            val entry = loaded.lastOrNull() ?: continue
            val list = line.substringAfter(':', "").trim()
            when {
                line == "triggers:" -> inTriggers = true
                inTriggers && LANGUAGE_KEY.containsMatchIn(line) -> {
                    language = line.substringBefore(':')
                    QUOTED.findAll(list).forEach { entry.add(language!!, it.value) }
                }
                inTriggers && line.startsWith("- ") -> language?.let { entry.add(it, line.drop(2).trim()) }
                else -> {
                    inTriggers = false
                    if (line.startsWith("action:")) entry.action = list
                    if (line.startsWith("tool:")) entry.tool = list
                }
            }
        }
        entries = loaded
        return loaded.isNotEmpty()
    }

    fun match(transcript: String, language: String): IntentMatch? {
        val text = transcript.trim()
        val order = if (language == "en") listOf("en", "pl") else listOf("pl", "en")
        for (entry in entries) {
            for (lang in order) {
                for (trigger in entry.triggers[lang].orEmpty()) {
                    val m = trigger.pattern.matcher(text)
                    if (!m.find()) continue
                    val params = trigger.groups.mapNotNull { g -> m.group(g)?.let { g to it } }.toMap()
                    return IntentMatch(entry.name, lang, entry.action, entry.tool, params)
                }
            }
        }
        return null
    }

    fun count(): Int = entries.size

    private fun Entry.add(language: String, scalar: String) {
        val regex = unquote(scalar).replace("(?P<", "(?<")
        triggers.getOrPut(language) { mutableListOf() } +=
            Trigger(compile(regex), GROUP_NAME.findAll(regex).map { it.groupValues[1] }.toList())
    }

    private fun unquote(scalar: String): String = when {
        scalar.startsWith('"') -> scalar.trim('"').replace(ESCAPE) { it.groupValues[1] }
        scalar.startsWith('\'') -> scalar.trim('\'').replace("''", "'")
        else -> scalar
    }

    /** Android's regex engine is always Unicode-aware and rejects the flag the JVM needs for it. */
    private fun compile(regex: String): Pattern {
        val flags = Pattern.CASE_INSENSITIVE or Pattern.UNICODE_CASE
        return runCatching { Pattern.compile(regex, flags or UNICODE_CLASSES) }
            .getOrElse { Pattern.compile(regex, flags) }
    }

    private companion object {
        const val UNICODE_CLASSES = 0x100
        val LANGUAGE_KEY = Regex("^(en|pl):")
        val QUOTED = Regex(""""(?:[^"\\]|\\.)*"""")
        val ESCAPE = Regex("""\\(.)""")
        val GROUP_NAME = Regex("""\(\?<([a-zA-Z]\w*)>""")
    }
}
