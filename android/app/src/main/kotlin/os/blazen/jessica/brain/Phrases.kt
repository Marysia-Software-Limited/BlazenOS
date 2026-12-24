package os.blazen.jessica.brain

import android.content.Context
import android.content.res.Configuration
import androidx.annotation.StringRes
import java.util.Locale

/** Spoken phrases, looked up by the language of the conversation rather than the device locale. */
fun interface Phrases {
    fun text(@StringRes id: Int, language: String, vararg args: Any): String
}

/** [Phrases] backed by `res/values{,-pl}/strings.xml` (keys `reply_*`). */
class ResourcePhrases(context: Context) : Phrases {

    private val resources = listOf("pl", "en").associateWith { language ->
        val configuration = Configuration(context.resources.configuration)
        configuration.setLocale(Locale.forLanguageTag(language))
        context.createConfigurationContext(configuration).resources
    }

    override fun text(id: Int, language: String, vararg args: Any): String =
        resources.getValue(if (language == "en") "en" else "pl").getString(id, *args)
}
