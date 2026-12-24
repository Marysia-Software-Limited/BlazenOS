package os.blazen.jessica.brain

import java.net.ServerSocket
import kotlin.concurrent.thread
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.toList
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okhttp3.mockwebserver.SocketPolicy
import org.junit.jupiter.api.AfterEach
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Assertions.fail
import org.junit.jupiter.api.Test

class PaulClientTest {

    private val server = MockWebServer()
    private var token: String? = "test-token"
    private val client = PaulClient(
        endpoint = { PaulEndpoint(server.url("/").toString(), token) },
        firstTokenMs = 500,
        connectMs = 500,
    )

    @AfterEach
    fun stop() = server.shutdown()

    private fun sse(vararg pieces: String) = MockResponse()
        .setHeader("Content-Type", "text/event-stream")
        .setBody(
            ": ping\n\n" +
                pieces.joinToString("") { """data: {"id":"x","choices":[{"index":0,"delta":{"content":"$it"}}]}""" + "\n\n" } +
                "data: {\"choices\":[{\"delta\":{},\"finish_reason\":\"stop\"}]}\n\ndata: [DONE]\n\n",
        )

    private fun failure(language: String = "pl"): BrainException.Reason = runBlocking {
        try {
            withTimeout(5_000) { client.ask("pytanie", language).toList() }
            fail("expected a BrainException")
        } catch (e: BrainException) {
            e.reason
        }
    }

    @Test
    fun `streams sentences and sends the token, model and polish prompt`() = runBlocking {
        server.enqueue(sse("Dzień", " dobry. Jak", " się masz?"))
        assertEquals(listOf("Dzień dobry.", "Jak się masz?"), client.ask("cześć", "pl").toList())

        val request = server.takeRequest()
        val body = request.body.readUtf8()
        assertEquals("/v1/chat/completions", request.path)
        assertEquals("Bearer test-token", request.getHeader("Authorization"))
        assertTrue(""""model":"jessica-chat","stream":true""" in body)
        assertTrue("Jesteś Dżesika" in body)
    }

    @Test
    fun `delivers the first sentence before the answer is complete`() = runBlocking {
        // MockWebServer holds back the headers of a throttled body, so this uses a bare socket.
        ServerSocket(0).use { socket ->
            thread(isDaemon = true) {
                socket.accept().use { peer ->
                    val event = """data: {"choices":[{"delta":{"content":"Pierwsze zdanie. Drugie"}}]}"""
                    peer.getOutputStream().write(
                        "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\n$event\n\n".toByteArray(),
                    )
                    Thread.sleep(5_000) // the rest of the answer never comes
                }
            }
            val streaming = PaulClient({ PaulEndpoint("http://127.0.0.1:${socket.localPort}", null) })
            assertEquals("Pierwsze zdanie.", withTimeout(3_000) { streaming.ask("cześć", "pl").first() })
        }
    }

    @Test
    fun `keeps the last six turns`() = runBlocking {
        repeat(8) {
            server.enqueue(sse("odpowiedź $it"))
            client.ask("pytanie $it", "en").toList()
        }
        val last = (1..8).map { server.takeRequest() }.last().body.readUtf8()
        assertTrue("You are Jessica" in last)
        assertFalse("pytanie 0" in last)
        assertTrue("pytanie 1" in last && "odpowiedź 6" in last && "pytanie 7" in last)
    }

    @Test
    fun `401 without a token`() {
        token = null
        server.enqueue(MockResponse().setResponseCode(401).setBody("""{"error":"unauthorized"}"""))
        assertEquals(BrainException.Reason.UNAUTHORIZED, failure())
        assertNull(server.takeRequest().getHeader("Authorization"))
    }

    @Test
    fun `no first token in time is a timeout`() {
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.NO_RESPONSE))
        assertEquals(BrainException.Reason.TIMEOUT, failure())
    }

    @Test
    fun `server errors, garbage and empty answers`() {
        server.enqueue(MockResponse().setResponseCode(502))
        assertEquals(BrainException.Reason.SERVER, failure())
        server.enqueue(MockResponse().setBody("data: nonsense\n\n"))
        assertEquals(BrainException.Reason.SERVER, failure())
        server.enqueue(sse())
        assertEquals(BrainException.Reason.SERVER, failure())
    }

    @Test
    fun `nobody listening is unreachable`() {
        server.start()
        val url = server.url("/").toString()
        server.shutdown()
        val offline = PaulClient({ PaulEndpoint(url, null) }, connectMs = 500)
        val reason = runBlocking {
            runCatching { offline.ask("pytanie", "pl").toList() }.exceptionOrNull() as BrainException
        }.reason
        assertEquals(BrainException.Reason.UNREACHABLE, reason)
    }

    @Test
    fun `cancelling ends a hanging request at once`() = runBlocking {
        server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.NO_RESPONSE))
        val patient = PaulClient({ PaulEndpoint(server.url("/").toString(), null) })
        val job = launch { patient.ask("pytanie", "pl").toList() }
        delay(300)
        withTimeout(1_000) {
            job.cancel()
            job.join()
        }
    }

    @Test
    fun `check reports the state of the gateway`() = runBlocking {
        server.enqueue(MockResponse().setBody("""{"data":[]}"""))
        assertNull(client.check())
        server.enqueue(MockResponse().setResponseCode(401))
        assertEquals(BrainException.Reason.UNAUTHORIZED, client.check())
    }
}
