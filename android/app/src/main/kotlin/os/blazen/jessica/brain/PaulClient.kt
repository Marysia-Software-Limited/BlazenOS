package os.blazen.jessica.brain

import java.io.IOException
import java.net.SocketTimeoutException
import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter
import java.util.Locale
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.channelFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.SerializationException
import kotlinx.serialization.Serializable
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody

/** Where paul is and how to authenticate. The token must never be logged. */
class PaulEndpoint(val url: String, val token: String?)

/** Streaming client for the OpenAI-compatible gateway on paul. */
class PaulClient(
    private val endpoint: () -> PaulEndpoint,
    private val firstTokenMs: Long = 12_000,
    connectMs: Long = 3_000,
    private val now: () -> ZonedDateTime = ZonedDateTime::now,
) : Brain {

    private val json = Json { ignoreUnknownKeys = true; encodeDefaults = true }
    private val http = OkHttpClient.Builder()
        .connectTimeout(connectMs, TimeUnit.MILLISECONDS)
        .readTimeout(30, TimeUnit.SECONDS)
        .build()

    private val history = ArrayDeque<Pair<Message, Message>>()

    override fun ask(question: String, language: String): Flow<String> = channelFlow {
        val call = http.newCall(chatRequest(question, language))
        val answer = StringBuffer()
        var timedOut = false
        // Ends the blocking read when the first token is late or the caller goes away.
        val guard = launch {
            try {
                delay(firstTokenMs)
                timedOut = answer.isEmpty()
                if (!timedOut) awaitCancellation()
            } finally {
                call.cancel()
            }
        }
        try {
            withContext(Dispatchers.IO) {
                val splitter = SentenceSplitter()
                call.execute().use { response ->
                    statusError(response.code)?.let { throw BrainException(it) }
                    val source = response.body!!.source()
                    while (true) {
                        val line = source.readUtf8Line() ?: break
                        if (!line.startsWith("data:")) continue
                        val data = line.removePrefix("data:").trim()
                        if (data == "[DONE]") break
                        val piece = json.decodeFromString<Chunk>(data).choices.firstOrNull()?.delta?.content ?: continue
                        answer.append(piece)
                        splitter.push(piece).forEach { send(it) }
                    }
                }
                splitter.flush()?.let { send(it) }
            }
            if (answer.isBlank()) throw BrainException(BrainException.Reason.SERVER)
        } catch (e: SerializationException) {
            throw BrainException(BrainException.Reason.SERVER, e)
        } catch (e: IOException) {
            ensureActive()
            val late = timedOut || (answer.isNotEmpty() && e is SocketTimeoutException)
            throw BrainException(
                if (late) BrainException.Reason.TIMEOUT else BrainException.Reason.UNREACHABLE,
                e,
            )
        } finally {
            guard.cancel()
            if (answer.isNotBlank()) remember(question, answer.toString())
        }
    }

    /** Ask the gateway for its model list: null when it answers, otherwise what is wrong. */
    suspend fun check(): BrainException.Reason? = withContext(Dispatchers.IO) {
        try {
            http.newCall(request("v1/models").build()).execute().use { statusError(it.code) }
        } catch (e: IOException) {
            BrainException.Reason.UNREACHABLE
        } catch (e: BrainException) {
            e.reason
        }
    }

    private fun statusError(code: Int): BrainException.Reason? = when (code) {
        in 200..299 -> null
        401, 403 -> BrainException.Reason.UNAUTHORIZED
        else -> BrainException.Reason.SERVER
    }

    private fun chatRequest(question: String, language: String): Request {
        val messages = buildList {
            add(Message("system", systemPrompt(language)))
            synchronized(history) { history.toList() }.forEach { (q, a) -> add(q); add(a) }
            add(Message("user", question))
        }
        val body = json.encodeToString(ChatBody(messages = messages))
        return request("v1/chat/completions").post(body.toRequestBody(JSON_TYPE)).build()
    }

    private fun request(path: String): Request.Builder {
        val target = endpoint()
        val url = "${target.url.trim().trimEnd('/')}/$path".toHttpUrlOrNull()
            ?: throw BrainException(BrainException.Reason.UNREACHABLE)
        return Request.Builder().url(url).apply {
            if (!target.token.isNullOrBlank()) header("Authorization", "Bearer ${target.token}")
        }
    }

    private fun remember(question: String, answer: String) = synchronized(history) {
        history.addLast(Message("user", question) to Message("assistant", answer))
        while (history.size > HISTORY_TURNS) history.removeFirst()
    }

    private fun systemPrompt(language: String): String {
        val en = language == "en"
        val locale = Locale.forLanguageTag(if (en) "en" else "pl")
        val time = now().format(DateTimeFormatter.ofPattern("EEEE, d MMMM yyyy, HH:mm", locale))
        return (if (en) PROMPT_EN else PROMPT_PL) + time + "."
    }

    @Serializable
    private data class Message(val role: String, val content: String)

    @Serializable
    private data class ChatBody(
        val model: String = "jessica-chat",
        val stream: Boolean = true,
        val messages: List<Message>,
    )

    @Serializable
    private data class Chunk(val choices: List<Choice> = emptyList())

    @Serializable
    private data class Choice(val delta: Delta = Delta())

    @Serializable
    private data class Delta(val content: String? = null)

    private companion object {
        const val HISTORY_TURNS = 6
        val JSON_TYPE = "application/json".toMediaType()

        const val PROMPT_PL =
            "Jesteś Dżesika, asystentka głosowa. Mówisz o sobie w rodzaju żeńskim. " +
                "Twoje odpowiedzi czyta na głos syntezator mowy osobie, która może nie widzieć ekranu. " +
                "Odpowiadaj zawsze po polsku, naturalnie i krótko: zwykle jedno do trzech zdań. " +
                "Nie używaj markdownu, list, emoji ani adresów stron. " +
                "Liczby, daty i jednostki zapisuj tak, jak się je wymawia. " +
                "Jeśli czegoś nie wiesz, powiedz to wprost. " +
                "Działasz na tablecie: nie włączysz stąd radia, muzyki ani urządzeń w domu. Teraz jest "
        const val PROMPT_EN =
            "You are Jessica, a voice assistant. " +
                "A speech synthesiser reads your answers aloud to someone who may not see the screen. " +
                "Always answer in English, naturally and briefly: usually one to three sentences. " +
                "Use no markdown, lists, emoji or web addresses. " +
                "Write numbers, dates and units the way they are spoken. " +
                "If you do not know something, say so plainly. " +
                "You run on a tablet: you cannot start the radio, music or devices in the house from here. It is now "
    }
}
