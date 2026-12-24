//! C ABI over [`jessica_wake`]: a wake-word detector fed with PCM by the caller.
//!
//! Only built with the `wake` cargo feature (default). ONNX Runtime is not
//! linked; it is loaded by [`jessica_ffi_wake_new`] from the path it is given.

use std::ffi::{c_char, CString};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::path::Path;
use std::sync::Mutex;

use jessica_wake::{init_ort, Detector, Gate, WakeModel};

use crate::{read_slice, utf8, JESSICA_ERR_BAD_HANDLE, JESSICA_OK};

/// Returned by [`jessica_ffi_wake_push`] when nothing was detected.
pub const JESSICA_WAKE_NONE: f32 = -1.0;
/// Returned by the wake functions on failure; see [`jessica_ffi_wake_last_error`].
pub const JESSICA_WAKE_ERROR: f32 = -2.0;

/// Opaque wake-word detector. Behind a `Mutex`, so any thread may use it.
pub struct JessicaWake {
    detector: Mutex<Detector>,
}

static LAST_ERROR: Mutex<String> = Mutex::new(String::new());

pub(crate) fn set_error(message: impl Into<String>) {
    let mut slot = LAST_ERROR.lock().unwrap_or_else(|e| e.into_inner());
    *slot = message.into();
}

/// Run `op`; a failure or a panic is recorded as the last error.
fn guarded<R>(op: impl FnOnce() -> Result<R, String>) -> Option<R> {
    let result =
        catch_unwind(AssertUnwindSafe(op)).unwrap_or_else(|_| Err("internal panic".into()));
    result.map_err(set_error).ok()
}

/// Create a detector for mono 16 kHz audio.
///
/// `model_dir` holds `melspectrogram.onnx`, `embedding_model.onnx` and
/// `jessica.onnx`. `ort_path` is the ONNX Runtime (1.22 or newer) library: a file
/// path, or on Android the bare name `libonnxruntime.so`. One process uses one ONNX
/// Runtime, so every call must pass the same `ort_path`. `threshold` is in (0, 1].
/// After a detection the detector stays silent for `refractory_ms`; the word remains
/// in its 2.5 s window, so less than 2500 can report one word twice.
///
/// A new detector skips the models while the room is quiet; see
/// [`jessica_ffi_wake_set_gate`].
///
/// Returns NULL on failure (see [`jessica_ffi_wake_last_error`]). The caller owns
/// the detector and MUST release it with [`jessica_ffi_wake_free`]. This loads
/// models: call it off the UI thread.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn jessica_ffi_wake_new(
    model_dir_ptr: *const u8,
    model_dir_len: usize,
    ort_path_ptr: *const u8,
    ort_path_len: usize,
    threshold: f32,
    refractory_ms: u32,
) -> *mut JessicaWake {
    guarded(|| {
        let bad = |code: i32| format!("bad path argument ({code})");
        let model_dir = unsafe { read_slice(model_dir_ptr, model_dir_len) }
            .and_then(utf8)
            .map_err(bad)?;
        let ort_path = unsafe { read_slice(ort_path_ptr, ort_path_len) }
            .and_then(utf8)
            .map_err(bad)?;
        // Written so that NaN is refused too.
        if !(threshold > 0.0 && threshold <= 1.0) {
            return Err(format!("threshold {threshold} is outside (0, 1]"));
        }
        init_ort(Path::new(ort_path)).map_err(|e| format!("{e:#}"))?;
        let model = WakeModel::load(Path::new(model_dir))
            .map_err(|e| format!("{e:#}"))?
            .reuse_embeddings();
        let mut detector = Detector::new(model, threshold, refractory_ms);
        detector.set_gate(Some(Gate::default()));
        Ok(Box::into_raw(Box::new(JessicaWake {
            detector: Mutex::new(detector),
        })))
    })
    .unwrap_or(std::ptr::null_mut())
}

/// Feed `len` samples of mono 16 kHz PCM, in chunks of any size.
///
/// Returns the score (≥ 0) once per detection, [`JESSICA_WAKE_NONE`] when there is
/// none, [`JESSICA_WAKE_ERROR`] on failure. Every 200 ms of audio one call runs the
/// models unless the gate skips them (about 0.1 s on a mid-range tablet): do not call it on the UI thread or
/// inside an audio callback.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn jessica_ffi_wake_push(
    wake: *mut JessicaWake,
    pcm: *const i16,
    len: usize,
) -> f32 {
    guarded(|| {
        let wake = unsafe { wake.as_ref() }.ok_or("wake handle is null")?;
        let pcm = match (pcm.is_null(), len) {
            (_, 0) => &[],
            (true, _) => return Err("pcm is null".into()),
            (false, _) => unsafe { std::slice::from_raw_parts(pcm, len) },
        };
        let mut detector = wake.detector.lock().map_err(|e| e.to_string())?;
        match detector.push(pcm) {
            Some(score) => Ok(score),
            None => match detector.last_error() {
                Some(e) => Err(e.to_owned()),
                None => Ok(JESSICA_WAKE_NONE),
            },
        }
    })
    .unwrap_or(JESSICA_WAKE_ERROR)
}

/// Set the energy gate: the models run only if a frame of at most 80 ms reached
/// `rms_floor` (RMS of the `i16` samples) in the last `hangover_ms`. Skipped windows
/// count as score 0; all others are scored exactly as without a gate. `rms_floor` 0
/// turns the gate off. A new detector uses 150 and 2500 ms, the whole
/// scoring window; a shorter hangover saves more but can lose a detection, because the
/// score often peaks after the word.
///
/// Returns `JESSICA_OK`, or `JESSICA_ERR_BAD_HANDLE` on a NULL handle.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn jessica_ffi_wake_set_gate(
    wake: *mut JessicaWake,
    rms_floor: u16,
    hangover_ms: u32,
) -> i32 {
    guarded(|| {
        let wake = unsafe { wake.as_ref() }.ok_or("wake handle is null")?;
        let mut detector = wake.detector.lock().map_err(|e| e.to_string())?;
        detector.set_gate((rms_floor > 0).then_some(Gate {
            rms_floor,
            hangover_ms,
        }));
        Ok(JESSICA_OK)
    })
    .unwrap_or(JESSICA_ERR_BAD_HANDLE)
}

/// Score of the most recent window: 0 before the first one and while the gate skips,
/// [`JESSICA_WAKE_ERROR`] on a bad handle. For near-miss logs and threshold tuning.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn jessica_ffi_wake_last_score(wake: *mut JessicaWake) -> f32 {
    guarded(|| {
        let wake = unsafe { wake.as_ref() }.ok_or("wake handle is null")?;
        let detector = wake.detector.lock().map_err(|e| e.to_string())?;
        Ok(detector.last_score())
    })
    .unwrap_or(JESSICA_WAKE_ERROR)
}

/// Release a detector. NULL is a no-op. No other call may be using it.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn jessica_ffi_wake_free(wake: *mut JessicaWake) {
    if !wake.is_null() {
        drop(unsafe { Box::from_raw(wake) });
    }
}

/// The most recent wake failure in this process, empty if there was none. Never
/// NULL; free it with [`jessica_ffi_free_string`](crate::jessica_ffi_free_string).
#[unsafe(no_mangle)]
pub extern "C" fn jessica_ffi_wake_last_error() -> *mut c_char {
    let message = LAST_ERROR.lock().unwrap_or_else(|e| e.into_inner());
    CString::new(message.replace('\0', " "))
        .unwrap_or_default()
        .into_raw()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::ffi::CStr;

    fn last_error() -> String {
        let ptr = jessica_ffi_wake_last_error();
        let text = unsafe { CStr::from_ptr(ptr) }.to_str().unwrap().to_owned();
        unsafe { crate::jessica_ffi_free_string(ptr) };
        text
    }

    unsafe fn new(dir: &str, ort: &str, threshold: f32) -> *mut JessicaWake {
        unsafe {
            jessica_ffi_wake_new(
                dir.as_ptr(),
                dir.len(),
                ort.as_ptr(),
                ort.len(),
                threshold,
                2500,
            )
        }
    }

    // One test: the last error is process-wide and tests run in parallel.
    #[test]
    fn failures_are_reported_not_thrown() {
        unsafe {
            assert!(new("/m", "/nonexistent/libonnxruntime.so", 0.5).is_null());
            assert!(last_error().contains("/nonexistent/libonnxruntime.so"));

            for threshold in [0.0, 1.5, f32::NAN] {
                assert!(new("/m", "/o", threshold).is_null());
                assert!(last_error().contains("threshold"));
            }

            let null = std::ptr::null_mut();
            assert_eq!(
                jessica_ffi_wake_push(null, [0i16].as_ptr(), 1),
                JESSICA_WAKE_ERROR
            );
            assert_eq!(last_error(), "wake handle is null");
            assert_eq!(jessica_ffi_wake_last_score(null), JESSICA_WAKE_ERROR);
            assert_eq!(
                jessica_ffi_wake_set_gate(null, 150, 1000),
                JESSICA_ERR_BAD_HANDLE
            );
            jessica_ffi_wake_free(null);
        }
    }
}
