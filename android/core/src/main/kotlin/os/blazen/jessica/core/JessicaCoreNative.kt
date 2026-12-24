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

    // -- Wake word (domains/jessica-wake) ---------------------------------

    /**
     * Load the three ONNX models from [modelDir] with the ONNX Runtime at
     * [ortLibPath]. Returns a handle, or 0 on failure ([nativeWakeLastError]).
     */
    external fun nativeWakeNew(modelDir: String, ortLibPath: String, threshold: Float, refractoryMs: Int): Long

    /** Why the last [nativeWakeNew] failed. */
    external fun nativeWakeLastError(): String

    /** Push 16 kHz mono PCM16. Returns the score on a detection, a negative value otherwise. */
    external fun nativeWakePush(handle: Long, pcm: ShortArray, length: Int): Float

    /** Score of the most recent frame. */
    external fun nativeWakeLastScore(handle: Long): Float

    /** Release a handle obtained from [nativeWakeNew]. */
    external fun nativeWakeFree(handle: Long)
}
