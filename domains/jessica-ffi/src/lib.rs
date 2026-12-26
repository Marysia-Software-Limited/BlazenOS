//! C ABI + JNI bridge over [`jessica_core`].
//!
//! Two surfaces, one body:
//!
//! - **C ABI** (`extern "C"`, exported via `staticlib` + `cdylib`).
//!   Bindings on iOS go through cbindgen → `jessica_ffi.h` → the
//!   `JessicaCore` Swift Package at `ios/JessicaCore/` (monorepo-relative),
//!   which ships `JessicaFFI.xcframework` as a `binaryTarget` from M1.
//! - **JNI** (`#[cfg(target_os = "android")]`). Bindings on Android
//!   are hand-written `Java_os_blazen_jessica_core_*` functions that
//!   delegate to the same internal API, consumed by
//!   `android/core/.../JessicaCoreNative.kt`.
//!
//! Invariants:
//! - All input strings are `(*const u8, usize)` byte buffers — they
//!   do NOT have to be NUL-terminated. UTF-8 is enforced; invalid
//!   UTF-8 returns the standard "bad input" sentinel.
//! - Returned strings are heap-allocated NUL-terminated C strings.
//!   The caller MUST hand them back via [`jessica_ffi_free_string`].
//! - All handle operations are panic-safe (panics are caught and
//!   reported as the "internal error" sentinel — never unwound across
//!   the FFI boundary).

#![deny(unsafe_op_in_unsafe_fn)]
#![allow(clippy::missing_safety_doc)]

use std::ffi::{c_char, CString};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::Mutex;

use jessica_core::{InMemoryStore, IntentRouter, MemoryStore, SyncLog, SyncMergeOutcome};

#[cfg(target_os = "android")]
pub mod jni_bridge;
#[cfg(feature = "wake")]
pub mod wake;

// ---------------------------------------------------------------------------
// Handle
// ---------------------------------------------------------------------------

/// Opaque handle to the per-process Jessica state. Behind a `Mutex`
/// so the iOS `MainActor` and the Android `Dispatchers.Main` can
/// both reach it safely.
pub struct JessicaHandle {
    inner: Mutex<JessicaInner>,
}

#[derive(Default)]
struct JessicaInner {
    router: Option<IntentRouter>,
    log: SyncLog,
    store: InMemoryStore,
}

impl JessicaHandle {
    fn new() -> Self {
        Self {
            inner: Mutex::new(JessicaInner::default()),
        }
    }
}

// ---------------------------------------------------------------------------
// Merge outcome enum (mirrored from blazend-fabric)
// ---------------------------------------------------------------------------

/// Status code returned by [`jessica_ffi_merge_fact`].
///
/// Non-negative values are real outcomes; negative values are errors
/// (see `JESSICA_ERR_*` constants for the encoded reasons).
#[repr(i32)]
#[derive(Debug, Copy, Clone, PartialEq, Eq)]
pub enum JessicaMergeOutcome {
    /// Fact stored fresh.
    Accepted = 0,
    /// Identical fact already present — no-op.
    DuplicateNoOp = 1,
    /// Existing fact superseded by a newer one.
    ResolvedNewer = 2,
    /// Local fact kept; incoming fact discarded.
    ResolvedKeepLocal = 3,
}

impl From<SyncMergeOutcome> for JessicaMergeOutcome {
    fn from(value: SyncMergeOutcome) -> Self {
        match value {
            SyncMergeOutcome::Accepted => Self::Accepted,
            SyncMergeOutcome::DuplicateNoOp => Self::DuplicateNoOp,
            SyncMergeOutcome::ResolvedNewer => Self::ResolvedNewer,
            SyncMergeOutcome::ResolvedKeepLocal => Self::ResolvedKeepLocal,
        }
    }
}

/// Returned by FFI ops that need to signal a binary failure (instead
/// of a real outcome). Kept as separate constants so cbindgen emits
/// them as `#define`s — easier on Swift's importer.
pub const JESSICA_OK: i32 = 0;
pub const JESSICA_ERR_BAD_HANDLE: i32 = -1;
pub const JESSICA_ERR_BAD_UTF8: i32 = -2;
pub const JESSICA_ERR_BAD_INPUT: i32 = -3;
pub const JESSICA_ERR_PANIC: i32 = -99;

// ---------------------------------------------------------------------------
// Lifecycle
// ---------------------------------------------------------------------------

/// Create a new Jessica state handle.
///
/// The caller owns the returned pointer and MUST eventually call
/// [`jessica_ffi_free`] on it.
#[unsafe(no_mangle)]
pub extern "C" fn jessica_ffi_new() -> *mut JessicaHandle {
    Box::into_raw(Box::new(JessicaHandle::new()))
}

/// Free a handle obtained from [`jessica_ffi_new`]. Calling with NULL
/// is a no-op. Double-free is undefined behaviour.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn jessica_ffi_free(handle: *mut JessicaHandle) {
    if handle.is_null() {
        return;
    }
    drop(unsafe { Box::from_raw(handle) });
}

/// Free a string returned from [`jessica_ffi_match_intent`] or
/// [`jessica_ffi_version`]. NULL is a no-op.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn jessica_ffi_free_string(ptr: *mut c_char) {
    if ptr.is_null() {
        return;
    }
    drop(unsafe { CString::from_raw(ptr) });
}

/// Library version string (NUL-terminated). The caller owns the
/// returned buffer and MUST free it via [`jessica_ffi_free_string`].
#[unsafe(no_mangle)]
pub extern "C" fn jessica_ffi_version() -> *mut c_char {
    let v = format!(
        "jessica-ffi {} (mobile-core {})",
        env!("CARGO_PKG_VERSION"),
        env!("CARGO_PKG_VERSION")
    );
    CString::new(v)
        .expect("static string is nul-free")
        .into_raw()
}

// ---------------------------------------------------------------------------
// Intent routing
// ---------------------------------------------------------------------------

/// Load the YAML intent catalogue.
///
/// Returns `JESSICA_OK` on success or one of the `JESSICA_ERR_*`
/// constants on failure. The YAML format matches
/// `blazen_os/configs/intents/system.yaml`.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn jessica_ffi_load_intents(
    handle: *mut JessicaHandle,
    yaml_ptr: *const u8,
    yaml_len: usize,
) -> i32 {
    flatten_status(with_handle(handle, |state| {
        let bytes = unsafe { read_slice(yaml_ptr, yaml_len)? };
        let yaml = std::str::from_utf8(bytes).map_err(|_| JESSICA_ERR_BAD_UTF8)?;
        let router = IntentRouter::from_yaml(yaml).map_err(|_| JESSICA_ERR_BAD_INPUT)?;
        state.router = Some(router);
        Ok(JESSICA_OK)
    }))
}

/// How many intents are currently loaded.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn jessica_ffi_intent_count(handle: *mut JessicaHandle) -> i64 {
    with_handle(handle, |state| {
        Ok(state.router.as_ref().map_or(0, IntentRouter::len) as i64)
    })
    .unwrap_or(-1)
}

/// Match a spoken transcript against the loaded catalogue.
///
/// Returns NULL when no intent matches. On a match, returns a
/// heap-allocated NUL-terminated JSON string the caller owns and
/// must free via [`jessica_ffi_free_string`].
///
/// The JSON shape is the serde-default for [`IntentMatch`]:
/// ```json
/// {"name": "...", "language": "pl", "action": "...", "tool": null, "params": {}, "confirm": "never"}
/// ```
#[unsafe(no_mangle)]
pub unsafe extern "C" fn jessica_ffi_match_intent(
    handle: *mut JessicaHandle,
    transcript_ptr: *const u8,
    transcript_len: usize,
    language_ptr: *const u8,
    language_len: usize,
) -> *mut c_char {
    let result: Result<Option<String>, i32> = with_handle(handle, |state| {
        let transcript_bytes = unsafe { read_slice(transcript_ptr, transcript_len)? };
        let language_bytes = unsafe { read_slice(language_ptr, language_len)? };
        let transcript = std::str::from_utf8(transcript_bytes).map_err(|_| JESSICA_ERR_BAD_UTF8)?;
        let language = std::str::from_utf8(language_bytes).map_err(|_| JESSICA_ERR_BAD_UTF8)?;
        let router = match &state.router {
            Some(r) => r,
            None => return Ok(None),
        };
        let m = match router.match_intent(transcript, language) {
            Some(m) => m,
            None => return Ok(None),
        };
        let json = serde_json::to_string(&m).map_err(|_| JESSICA_ERR_BAD_INPUT)?;
        Ok(Some(json))
    });
    json_or_null(result)
}

// ---------------------------------------------------------------------------
// Sync log
// ---------------------------------------------------------------------------

/// Merge an incoming fact into the local sync log.
///
/// Returns one of [`JessicaMergeOutcome`] cast to `i32`, or a
/// `JESSICA_ERR_*` value on bad input.
///
/// `fact_json_ptr` must point at a buffer containing a valid
/// [`Fact`](jessica_core::Fact) serialised as JSON.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn jessica_ffi_merge_fact(
    handle: *mut JessicaHandle,
    fact_json_ptr: *const u8,
    fact_json_len: usize,
) -> i32 {
    flatten_status(with_handle(handle, |state| {
        let bytes = unsafe { read_slice(fact_json_ptr, fact_json_len)? };
        let fact: jessica_core::Fact =
            serde_json::from_slice(bytes).map_err(|_| JESSICA_ERR_BAD_INPUT)?;
        Ok(JessicaMergeOutcome::from(state.log.merge(fact)) as i32)
    }))
}

/// Number of distinct facts in the local sync log.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn jessica_ffi_fact_count(handle: *mut JessicaHandle) -> i64 {
    with_handle(handle, |state| Ok(state.log.len() as i64)).unwrap_or(-1)
}

/// Look up a fact by its ULID. Returns NULL when the id is unknown
/// or on bad input. On success, returns a heap-allocated
/// NUL-terminated JSON string the caller owns.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn jessica_ffi_get_fact(
    handle: *mut JessicaHandle,
    id_ptr: *const u8,
    id_len: usize,
) -> *mut c_char {
    let result: Result<Option<String>, i32> = with_handle(handle, |state| {
        let bytes = unsafe { read_slice(id_ptr, id_len)? };
        let id = std::str::from_utf8(bytes).map_err(|_| JESSICA_ERR_BAD_UTF8)?;
        let Some(fact) = state.log.get(id) else {
            return Ok(None);
        };
        let json = serde_json::to_string(fact).map_err(|_| JESSICA_ERR_BAD_INPUT)?;
        Ok(Some(json))
    });
    json_or_null(result)
}

// ---------------------------------------------------------------------------
// Context — notes
// ---------------------------------------------------------------------------

/// Add a note to the local context store.
///
/// `now` is an RFC 3339 timestamp string — the portable core takes its
/// clock injected, so the caller supplies "now". Returns the created
/// [`Note`](jessica_core::Note) (with its assigned id) as a
/// heap-allocated NUL-terminated JSON string the caller owns and must
/// free via [`jessica_ffi_free_string`], or NULL on bad input.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn jessica_ffi_add_note(
    handle: *mut JessicaHandle,
    text_ptr: *const u8,
    text_len: usize,
    title_ptr: *const u8,
    title_len: usize,
    now_ptr: *const u8,
    now_len: usize,
) -> *mut c_char {
    let result: Result<Option<String>, i32> = with_handle(handle, |state| {
        let text = utf8(unsafe { read_slice(text_ptr, text_len)? })?;
        let title = utf8(unsafe { read_slice(title_ptr, title_len)? })?;
        let now = utf8(unsafe { read_slice(now_ptr, now_len)? })?;
        let note = state.store.add_note(text, title, now);
        let json = serde_json::to_string(&note).map_err(|_| JESSICA_ERR_BAD_INPUT)?;
        Ok(Some(json))
    });
    json_or_null(result)
}

/// Number of notes in the local context store.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn jessica_ffi_note_count(handle: *mut JessicaHandle) -> i64 {
    with_handle(handle, |state| Ok(state.store.notes().len() as i64)).unwrap_or(-1)
}

/// Recall notes whose text or title contains `query` (case-insensitive);
/// an empty query returns every note. Returns a JSON array of
/// [`Note`](jessica_core::Note)s — a heap-allocated NUL-terminated string
/// the caller owns and must free via [`jessica_ffi_free_string`] — or NULL
/// on bad input.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn jessica_ffi_recall_notes(
    handle: *mut JessicaHandle,
    query_ptr: *const u8,
    query_len: usize,
) -> *mut c_char {
    let result: Result<Option<String>, i32> = with_handle(handle, |state| {
        let q = utf8(unsafe { read_slice(query_ptr, query_len)? })?;
        let query = if q.is_empty() { None } else { Some(q) };
        let notes = state.store.recall(query);
        let json = serde_json::to_string(&notes).map_err(|_| JESSICA_ERR_BAD_INPUT)?;
        Ok(Some(json))
    });
    json_or_null(result)
}

// ---------------------------------------------------------------------------
// Reminder times
// ---------------------------------------------------------------------------

/// Split a spoken reminder into its due time and the remaining words, Polish or
/// English, in digits or words.
///
/// `now` is the caller's local time as `YYYY-MM-DDTHH:MM:SS`, without an offset: the
/// core has no clock and no time zones. Returns NULL when no time is recognised, when
/// "today" was said and the time has passed, or on bad input. Otherwise returns a
/// heap-allocated NUL-terminated JSON string the caller owns and must free via
/// [`jessica_ffi_free_string`]:
/// ```json
/// {"due": "2026-12-24T14:15:20", "delay_s": 600, "text": "o herbacie"}
/// ```
/// `due` is local wall-clock time. `delay_s` is null unless elapsed time was asked
/// for ("in 10 minutes"); then add it to now instead of using `due`, which is an hour
/// off when the clocks change in between. A part of the day without an hour is its usual
/// one: 8:00 for "jutro rano".
#[unsafe(no_mangle)]
pub unsafe extern "C" fn jessica_ffi_parse_reminder(
    utterance_ptr: *const u8,
    utterance_len: usize,
    now_ptr: *const u8,
    now_len: usize,
) -> *mut c_char {
    let result = catch_unwind(|| {
        let utterance = utf8(unsafe { read_slice(utterance_ptr, utterance_len)? })?;
        let now = utf8(unsafe { read_slice(now_ptr, now_len)? })?;
        let now = now.parse().map_err(|()| JESSICA_ERR_BAD_INPUT)?;
        jessica_core::parse_reminder(utterance, now)
            .map(|request| serde_json::to_string(&request).map_err(|_| JESSICA_ERR_BAD_INPUT))
            .transpose()
    });
    json_or_null(result.unwrap_or(Err(JESSICA_ERR_PANIC)))
}

/// The day of a spoken reminder that names a day but no hour ("na 31 grudnia", "for
/// tomorrow"), to cancel or list what is due on it. Ask this one first for those: with a
/// part of the day [`jessica_ffi_parse_reminder`] returns its usual hour.
///
/// `now` is as in [`jessica_ffi_parse_reminder`]. Returns NULL when no day or also an hour
/// was named, or on bad input. Otherwise returns a heap-allocated NUL-terminated JSON
/// string the caller owns and must free via [`jessica_ffi_free_string`]; `text` holds the
/// words that do not name the day:
/// ```json
/// {"day": "2026-12-31", "text": "o herbacie"}
/// ```
/// With a part of the day ("na jutro rano", "tonight") also `part` (`morning`, `noon`,
/// `afternoon`, `evening`, `night` or `tonight`) and the local times `from` and `to` that
/// bound it; `to` is not included and is on the next day for a night:
/// ```json
/// {"day": "2026-12-31", "part": "night", "from": "2026-12-31T22:00:00",
///  "to": "2027-01-01T05:00:00", "text": "o herbacie"}
/// ```
#[unsafe(no_mangle)]
pub unsafe extern "C" fn jessica_ffi_parse_reminder_day(
    utterance_ptr: *const u8,
    utterance_len: usize,
    now_ptr: *const u8,
    now_len: usize,
) -> *mut c_char {
    let result = catch_unwind(|| {
        let utterance = utf8(unsafe { read_slice(utterance_ptr, utterance_len)? })?;
        let now = utf8(unsafe { read_slice(now_ptr, now_len)? })?;
        let now = now.parse().map_err(|()| JESSICA_ERR_BAD_INPUT)?;
        jessica_core::parse_reminder_day(utterance, now)
            .map(|day| serde_json::to_string(&day).map_err(|_| JESSICA_ERR_BAD_INPUT))
            .transpose()
    });
    json_or_null(result.unwrap_or(Err(JESSICA_ERR_PANIC)))
}

/// The words of a reminder's subject that say something, as stems, so that "o
/// herbacie" finds "kupić herbatę": two subjects match when they share a key.
///
/// Returns a heap-allocated NUL-terminated JSON array of strings (empty when no word
/// says anything) the caller owns and must free via [`jessica_ffi_free_string`] — or
/// NULL on bad input.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn jessica_ffi_reminder_keys(
    subject_ptr: *const u8,
    subject_len: usize,
) -> *mut c_char {
    let result = catch_unwind(|| {
        let subject = utf8(unsafe { read_slice(subject_ptr, subject_len)? })?;
        serde_json::to_string(&jessica_core::reminder_keys(subject))
            .map(Some)
            .map_err(|_| JESSICA_ERR_BAD_INPUT)
    });
    json_or_null(result.unwrap_or(Err(JESSICA_ERR_PANIC)))
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

/// Safe handle access: locks the inner state, runs `op`, catches
/// panics. The returned `Result` is left to the caller — entry
/// points that flatten to `i32` use [`flat_status`] below.
pub(crate) fn with_handle<F, R>(handle: *mut JessicaHandle, op: F) -> Result<R, i32>
where
    F: FnOnce(&mut JessicaInner) -> Result<R, i32>,
{
    if handle.is_null() {
        return Err(JESSICA_ERR_BAD_HANDLE);
    }
    let handle = unsafe { &*handle };
    let mut guard = handle.inner.lock().map_err(|_| JESSICA_ERR_BAD_HANDLE)?;
    catch_unwind(AssertUnwindSafe(|| op(&mut guard))).unwrap_or(Err(JESSICA_ERR_PANIC))
}

/// Read a `(*const u8, usize)` buffer into a slice. Treats
/// `(null, 0)` as the empty slice; rejects `(null, N>0)`.
pub(crate) unsafe fn read_slice<'a>(ptr: *const u8, len: usize) -> Result<&'a [u8], i32> {
    if len == 0 {
        return Ok(&[]);
    }
    if ptr.is_null() {
        return Err(JESSICA_ERR_BAD_INPUT);
    }
    Ok(unsafe { std::slice::from_raw_parts(ptr, len) })
}

/// Decode a byte slice as UTF-8, mapping failure to the standard sentinel.
pub(crate) fn utf8(bytes: &[u8]) -> Result<&str, i32> {
    std::str::from_utf8(bytes).map_err(|_| JESSICA_ERR_BAD_UTF8)
}

/// Collapse a `Result<i32, i32>` returned by [`with_handle`] into the
/// flat `i32` status code expected by C ABI entry points.
pub(crate) fn flatten_status(result: Result<i32, i32>) -> i32 {
    result.unwrap_or_else(|code| code)
}

/// Turn a JSON-or-error result into an owned C string, or NULL. `None`
/// (no result) and every error collapse to NULL — the C ABI signals
/// "nothing / bad input" the same way for all the string-returning ops.
pub(crate) fn json_or_null(result: Result<Option<String>, i32>) -> *mut c_char {
    match result {
        Ok(Some(json)) => CString::new(json)
            .map(CString::into_raw)
            .unwrap_or(std::ptr::null_mut()),
        _ => std::ptr::null_mut(),
    }
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;
    use std::ffi::CStr;

    const INTENT_YAML: &str = r#"
version: 1
intents:
  - name: volume_up
    triggers:
      en: ["louder"]
      pl: ["g(ł|l)o(ś|s)niej"]
    action: mutate
"#;

    #[test]
    fn lifecycle_and_match() {
        unsafe {
            let h = jessica_ffi_new();
            assert!(!h.is_null());

            let yaml = INTENT_YAML.as_bytes();
            assert_eq!(
                jessica_ffi_load_intents(h, yaml.as_ptr(), yaml.len()),
                JESSICA_OK
            );
            assert_eq!(jessica_ffi_intent_count(h), 1);

            let transcript = "głośniej".as_bytes();
            let lang = "pl".as_bytes();
            let ptr = jessica_ffi_match_intent(
                h,
                transcript.as_ptr(),
                transcript.len(),
                lang.as_ptr(),
                lang.len(),
            );
            assert!(!ptr.is_null());
            let s = CStr::from_ptr(ptr).to_str().unwrap().to_owned();
            jessica_ffi_free_string(ptr);
            let v: serde_json::Value = serde_json::from_str(&s).unwrap();
            assert_eq!(v["name"], "volume_up");
            assert_eq!(v["language"], "pl");

            jessica_ffi_free(h);
        }
    }

    #[test]
    fn match_returns_null_when_no_intents_loaded() {
        unsafe {
            let h = jessica_ffi_new();
            let t = b"anything";
            let l = b"pl";
            assert!(
                jessica_ffi_match_intent(h, t.as_ptr(), t.len(), l.as_ptr(), l.len()).is_null()
            );
            jessica_ffi_free(h);
        }
    }

    #[test]
    fn note_lifecycle_add_count_recall() {
        unsafe {
            let h = jessica_ffi_new();

            let text = "kup mleko".as_bytes();
            let title = "zakupy".as_bytes();
            let now = "2026-06-29T10:00:00".as_bytes();
            let ptr = jessica_ffi_add_note(
                h,
                text.as_ptr(),
                text.len(),
                title.as_ptr(),
                title.len(),
                now.as_ptr(),
                now.len(),
            );
            assert!(!ptr.is_null());
            let created = CStr::from_ptr(ptr).to_str().unwrap().to_owned();
            jessica_ffi_free_string(ptr);
            let note: serde_json::Value = serde_json::from_str(&created).unwrap();
            assert_eq!(note["id"], "note-1");
            assert_eq!(note["text"], "kup mleko");

            assert_eq!(jessica_ffi_note_count(h), 1);

            // Recall by a fragment of the title (case-insensitive).
            let q = "ZAKUPY".as_bytes();
            let rptr = jessica_ffi_recall_notes(h, q.as_ptr(), q.len());
            assert!(!rptr.is_null());
            let hits = CStr::from_ptr(rptr).to_str().unwrap().to_owned();
            jessica_ffi_free_string(rptr);
            let arr: serde_json::Value = serde_json::from_str(&hits).unwrap();
            assert_eq!(arr.as_array().unwrap().len(), 1);

            // Empty query returns all notes.
            let rptr = jessica_ffi_recall_notes(h, std::ptr::null(), 0);
            let all = CStr::from_ptr(rptr).to_str().unwrap().to_owned();
            jessica_ffi_free_string(rptr);
            assert_eq!(
                serde_json::from_str::<serde_json::Value>(&all)
                    .unwrap()
                    .as_array()
                    .unwrap()
                    .len(),
                1
            );

            jessica_ffi_free(h);
        }
    }

    #[test]
    fn parse_reminder_returns_json_or_null() {
        let parse = |utterance: &str, now: &str| unsafe {
            let ptr = jessica_ffi_parse_reminder(
                utterance.as_ptr(),
                utterance.len(),
                now.as_ptr(),
                now.len(),
            );
            if ptr.is_null() {
                return None;
            }
            let json = CStr::from_ptr(ptr).to_str().unwrap().to_owned();
            jessica_ffi_free_string(ptr);
            Some(json)
        };
        let now = "2026-12-24T14:05:20";
        // The literal is also what the Kotlin side is tested against.
        assert_eq!(
            parse("za dziesięć minut o herbacie", now).as_deref(),
            Some(r#"{"due":"2026-12-24T14:15:20","delay_s":600,"text":"o herbacie"}"#)
        );
        assert_eq!(
            parse("jutro o siódmej", now).as_deref(),
            Some(r#"{"due":"2026-12-25T07:00:00","delay_s":null,"text":""}"#)
        );
        assert_eq!(
            parse("jutro rano o lekach", now).as_deref(),
            Some(r#"{"due":"2026-12-25T08:00:00","delay_s":null,"text":"o lekach"}"#)
        );
        assert_eq!(parse("o herbacie", now), None);
        assert_eq!(parse("o siódmej", "wczoraj"), None);
        unsafe {
            let bad = [0xffu8];
            assert!(jessica_ffi_parse_reminder(bad.as_ptr(), 1, now.as_ptr(), now.len()).is_null());
            assert!(
                jessica_ffi_parse_reminder(std::ptr::null(), 5, now.as_ptr(), now.len()).is_null()
            );
        }
    }

    #[test]
    fn parse_reminder_day_returns_json_or_null() {
        let parse = |utterance: &[u8], now: &str| unsafe {
            let ptr = jessica_ffi_parse_reminder_day(
                utterance.as_ptr(),
                utterance.len(),
                now.as_ptr(),
                now.len(),
            );
            if ptr.is_null() {
                return None;
            }
            let json = CStr::from_ptr(ptr).to_str().unwrap().to_owned();
            jessica_ffi_free_string(ptr);
            Some(json)
        };
        let now = "2026-12-24T14:05:20";
        // The literal is also what the Kotlin side is tested against.
        assert_eq!(
            parse("na 31 grudnia o herbacie".as_bytes(), now).as_deref(),
            Some(r#"{"day":"2026-12-31","text":"o herbacie"}"#)
        );
        assert_eq!(
            parse("na 31 grudnia w nocy o herbacie".as_bytes(), now).as_deref(),
            Some(
                r#"{"day":"2026-12-31","part":"night","from":"2026-12-31T22:00:00","to":"2027-01-01T05:00:00","text":"o herbacie"}"#
            )
        );
        assert_eq!(parse(b"jutro o 8", now), None);
        assert_eq!(parse(b"o herbacie", now), None);
        assert_eq!(parse(b"jutro", "wczoraj"), None);
        assert_eq!(parse(&[0xff], now), None);
    }

    #[test]
    fn reminder_keys_returns_a_json_array_or_null() {
        let keys = |subject: &[u8]| unsafe {
            let ptr = jessica_ffi_reminder_keys(subject.as_ptr(), subject.len());
            if ptr.is_null() {
                return None;
            }
            let json = CStr::from_ptr(ptr).to_str().unwrap().to_owned();
            jessica_ffi_free_string(ptr);
            Some(json)
        };
        assert_eq!(
            keys("o zielonej herbacie".as_bytes()).as_deref(),
            Some(r#"["zielon","herbac"]"#)
        );
        assert_eq!(keys(b"").as_deref(), Some("[]"));
        assert_eq!(keys(&[0xff]), None);
        unsafe { assert!(jessica_ffi_reminder_keys(std::ptr::null(), 5).is_null()) };
    }

    #[test]
    fn note_count_on_null_handle_is_minus_one() {
        unsafe {
            assert_eq!(jessica_ffi_note_count(std::ptr::null_mut()), -1);
        }
    }

    #[test]
    fn null_handle_is_rejected() {
        unsafe {
            let yaml = b"version: 1\nintents: []";
            let rc = jessica_ffi_load_intents(std::ptr::null_mut(), yaml.as_ptr(), yaml.len());
            assert_eq!(rc, JESSICA_ERR_BAD_HANDLE);
        }
    }
}
