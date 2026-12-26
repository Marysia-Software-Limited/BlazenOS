import Foundation

/// FFI seam — the only place that ever calls into Rust.
///
/// M0 stub: every method returns `nil` or `0`. The body is filled in
/// during M1 once `JessicaFFI.xcframework` is built from
/// `domains/jessica-ffi`. The function names and signatures match the
/// C ABI exported by `jessica-ffi/src/lib.rs` and consumed by Swift
/// via cbindgen-generated headers.
///
/// Keep this seam thin: every public Swift type lives elsewhere.
enum JessicaFFI {

    /// `jessica_ffi_new` — returns an opaque handle (M1).
    static func makeHandle() -> OpaquePointer? { nil }

    /// `jessica_ffi_free` — releases a handle (M1).
    static func free(_ handle: OpaquePointer?) {}

    /// `jessica_ffi_load_intents` — returns one of the JESSICA_OK / ERR codes.
    static func loadIntents(_ handle: OpaquePointer?, yaml: String) -> Int32 {
        JESSICA_ERR_BAD_HANDLE
    }

    /// `jessica_ffi_match_intent` — returns the FFI's JSON output or nil.
    static func matchIntent(
        _ handle: OpaquePointer?,
        transcript: String,
        language: String
    ) -> String? {
        nil
    }

    /// `jessica_ffi_intent_count`.
    static func intentCount(_ handle: OpaquePointer?) -> Int64 { 0 }

    /// `jessica_ffi_add_note` — returns the created note as JSON, or nil (M1).
    /// `now` is an RFC 3339 timestamp (the core takes its clock injected).
    static func addNote(
        _ handle: OpaquePointer?,
        text: String,
        title: String,
        now: String
    ) -> String? {
        nil
    }

    /// `jessica_ffi_note_count`.
    static func noteCount(_ handle: OpaquePointer?) -> Int64 { 0 }

    /// `jessica_ffi_recall_notes` — JSON array of notes (empty query → all), or nil (M1).
    static func recallNotes(_ handle: OpaquePointer?, query: String) -> String? { nil }

    /// `jessica_ffi_parse_reminder` — the due time and the remaining words of a spoken
    /// reminder as JSON, or nil when no time is recognised (M1). `now` is local time as
    /// `YYYY-MM-DDTHH:MM:SS`, without an offset.
    static func parseReminder(_ utterance: String, now: String) -> String? { nil }

    /// `jessica_ffi_parse_reminder_day` — the day (`YYYY-MM-DD`) and the remaining words of
    /// a spoken reminder that names a day but no hour as JSON, else nil (M1). For "jutro
    /// rano" also `part` and its bounds `from` and `to`, see `jessica_ffi.h`.
    static func parseReminderDay(_ utterance: String, now: String) -> String? { nil }

    /// `jessica_ffi_reminder_keys` — the word stems of a reminder's subject as a JSON
    /// array, or nil (M1). Two subjects match when they share one.
    static func reminderKeys(_ subject: String) -> String? { nil }

    // MARK: Wake word — declared to keep the FFI contract three-way; not wired to audio.
    // The C declarations are visible when JESSICA_FFI_WAKE is defined.

    /// `jessica_ffi_wake_new` — loads the wake models and ONNX Runtime from `ortLibPath`;
    /// nil on failure, see `wakeLastError`.
    static func makeWake(
        modelDir: String,
        ortLibPath: String,
        threshold: Float,
        refractoryMs: UInt32
    ) -> OpaquePointer? {
        nil
    }

    /// `jessica_ffi_wake_push` — mono 16 kHz PCM; the score (≥ 0) once per detection,
    /// else `JESSICA_WAKE_NONE` or `JESSICA_WAKE_ERROR`.
    static func wakePush(_ wake: OpaquePointer?, pcm: [Int16]) -> Float { JESSICA_WAKE_ERROR }

    /// `jessica_ffi_wake_set_gate` — skip the models unless a frame reached `rmsFloor`
    /// in the last `hangoverMs`; `rmsFloor` 0 turns the gate off.
    static func setWakeGate(_ wake: OpaquePointer?, rmsFloor: UInt16, hangoverMs: UInt32) {}

    /// `jessica_ffi_wake_last_score`.
    static func wakeLastScore(_ wake: OpaquePointer?) -> Float { JESSICA_WAKE_ERROR }

    /// `jessica_ffi_wake_free`.
    static func freeWake(_ wake: OpaquePointer?) {}

    /// `jessica_ffi_wake_last_error` — empty when nothing failed.
    static func wakeLastError() -> String { "" }
}

let JESSICA_OK: Int32 = 0
let JESSICA_ERR_BAD_HANDLE: Int32 = -1
let JESSICA_ERR_BAD_UTF8: Int32 = -2
let JESSICA_ERR_BAD_INPUT: Int32 = -3
let JESSICA_ERR_PANIC: Int32 = -99
let JESSICA_WAKE_NONE: Float = -1.0
let JESSICA_WAKE_ERROR: Float = -2.0
