package os.blazen.jessica.data

import java.io.File
import java.nio.file.Path
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertNotEquals
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import org.junit.jupiter.api.io.TempDir

class ReminderStoreTest {

    @TempDir
    lateinit var dir: Path
    private val file get() = File(dir.toFile(), "reminders.json")

    @Test
    fun `survives a restart, soonest first`() {
        ReminderStore(file).apply {
            add("o lekach", 2_000, "pl")
            add("", 1_000, "en")
        }
        assertEquals(listOf("" to 1_000L, "o lekach" to 2_000L), ReminderStore(file).pending().map { it.text to it.dueMs })
    }

    @Test
    fun `is delivered once and its id is not reused`() {
        val store = ReminderStore(file)
        val first = store.add("o lekach", 1_000, "pl")
        assertEquals("o lekach", store.remove(first.id)?.text)
        assertNull(store.remove(first.id))
        assertNotEquals(first.id, ReminderStore(file).add("o herbacie", 1_000, "pl").id)
    }

    @Test
    fun `a damaged file is set aside`() {
        file.writeText("{ nonsense")
        val store = ReminderStore(file)
        assertTrue(store.pending().isEmpty())
        assertTrue(File(file.path + ".damaged").exists())
        store.add("o lekach", 1_000, "pl")
        assertEquals(1, ReminderStore(file).pending().size)
    }
}
