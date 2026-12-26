package os.blazen.jessica.core

/**
 * JNI surface implemented by the Rust crate `jessica-ffi`. The native
 * library is loaded once on first reference to this object; signatures
 * here MUST match `domains/jessica-ffi/src/jni_bridge.rs` byte-for-byte.
 *
 * When the library is not packaged (JVM unit tests, an APK built without
 * `make native`), [LIB_AVAILABLE] is false and [JessicaCore] uses its
 * pure-Kotlin fallback.
 */
object JessicaCoreNative {

    /** True once `libjessica_ffi.so` has been loaded into this process. */
    val LIB_AVAILABLE: Boolean =
        runCatching { System.loadLibrary("jessica_ffi") }.isSuccess

    /** `jessica_ffi_new` — returns an opaque handle. */
    external fun nativeNew(): Long

    /** `jessica_ffi_free` — releases a handle obtained from [nativeNew]. */
    external fun nativeFree(handle: Long)

    /** `jessica_ffi_load_intents` — returns one of the JESSICA_OK / ERR codes. */
    external fun nativeLoadIntents(handle: Long, yaml: ByteArray): Int

    /** `jessica_ffi_match_intent` — returns a JSON [IntentMatch] or null. */
    external fun nativeMatchIntent(handle: Long, transcript: String, language: String): String?

    /** `jessica_ffi_merge_fact` — returns a JessicaMergeOutcome or ERR. */
    external fun nativeMergeFact(handle: Long, factJson: ByteArray): Int

    /** `jessica_ffi_fact_count`. */
    external fun nativeFactCount(handle: Long): Long

    /** `jessica_ffi_intent_count`. */
    external fun nativeIntentCount(handle: Long): Long

    /**
     * `jessica_ffi_add_note` — returns the created note as JSON, or null.
     * `now` is an RFC 3339 timestamp (the core takes its clock injected).
     */
    external fun nativeAddNote(handle: Long, text: String, title: String, now: String): String?

    /** `jessica_ffi_note_count`. */
    external fun nativeNoteCount(handle: Long): Long

    /** `jessica_ffi_recall_notes` — JSON array of notes (empty query → all), or null. */
    external fun nativeRecallNotes(handle: Long, query: String): String?

    /**
     * `jessica_ffi_parse_reminder` — the due time and the remaining words of a spoken
     * reminder as JSON (see [ReminderTime]), or null when no time is recognised.
     * `now` is local time as `YYYY-MM-DDTHH:MM:SS`, without an offset.
     */
    external fun nativeParseReminder(utterance: String, now: String): String?

    /**
     * `jessica_ffi_parse_reminder_day` — the day and the remaining words of a spoken
     * reminder that names a day or a part of it but no hour, as JSON (see [ReminderDay]), else null.
     * `now` is as in [nativeParseReminder].
     */
    external fun nativeParseReminderDay(utterance: String, now: String): String?

    /**
     * `jessica_ffi_reminder_keys` — the stems of the telling words of a reminder's subject
     * as a JSON array. Two subjects match when they share one.
     */
    external fun nativeReminderKeys(subject: String): String?

    // --- Wake word (`jessica-ffi` cargo feature `wake`, on by default) ---

    /**
     * `jessica_ffi_wake_new` — loads the wake models; returns a detector handle, or 0
     * on failure ([nativeWakeLastError] says why). Call it off the main thread.
     *
     * [modelDir] holds `melspectrogram.onnx`, `embedding_model.onnx` and `jessica.onnx`
     * as real files (not APK assets). [ortLibPath] is ONNX Runtime 1.22 or newer:
     * `"libonnxruntime.so"` when it is packaged in this app, else an absolute path; the
     * same value on every call. [threshold] is in (0, 1]. With a [refractoryMs] below
     * 2500 one spoken word can be reported twice.
     */
    external fun nativeWakeNew(
        modelDir: String,
        ortLibPath: String,
        threshold: Float,
        refractoryMs: Int,
    ): Long

    /**
     * `jessica_ffi_wake_push` — feeds the first [length] samples of mono 16 kHz PCM.
     * Returns the score (≥ 0) once per detection, -1 when there is none, -2 on failure.
     * Every 200 ms of audio one call runs the models, unless the gate skips them:
     * use a dedicated thread.
     */
    external fun nativeWakePush(handle: Long, pcm: ShortArray, length: Int): Float

    /**
     * `jessica_ffi_wake_set_gate` — run the models only if a frame of at most 80 ms
     * reached [rmsFloor] (RMS of the 16-bit samples) in the last [hangoverMs]. Skipped
     * windows count as score 0, all others are scored as without a gate. [rmsFloor] 0
     * turns the gate off. A new detector starts with 150 and 2500 ms, the
     * whole scoring window; a shorter hangover can lose a detection, because the score
     * often peaks after the word.
     */
    external fun nativeWakeSetGate(handle: Long, rmsFloor: Int, hangoverMs: Int)

    /** `jessica_ffi_wake_last_score` — score of the last window (0 when the gate skipped it), -2 on a bad handle. */
    external fun nativeWakeLastScore(handle: Long): Float

    /** `jessica_ffi_wake_free` — no other wake call may be using [handle]. */
    external fun nativeWakeFree(handle: Long)

    /** `jessica_ffi_wake_last_error` — the last wake failure, or an empty string. */
    external fun nativeWakeLastError(): String
}
