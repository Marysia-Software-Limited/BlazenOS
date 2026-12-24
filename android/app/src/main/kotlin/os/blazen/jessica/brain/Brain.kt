package os.blazen.jessica.brain

import kotlinx.coroutines.flow.Flow

/** Answers open questions, sentence by sentence. The flow fails with [BrainException]. */
interface Brain {
    fun ask(question: String, language: String): Flow<String>
}

class BrainException(val reason: Reason, cause: Throwable? = null) : Exception(reason.name, cause) {
    enum class Reason { UNREACHABLE, TIMEOUT, UNAUTHORIZED, SERVER }
}
