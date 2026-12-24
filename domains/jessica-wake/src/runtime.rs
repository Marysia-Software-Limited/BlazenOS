//! Loading ONNX Runtime from an explicit path.

use std::ffi::CStr;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

use anyhow::{anyhow, bail, ensure, Context, Result};

static LOADED: Mutex<Option<PathBuf>> = Mutex::new(None);

/// Load ONNX Runtime from `path` and use it for every model in this process.
///
/// `path` is a file path or, on Android, the bare name `libonnxruntime.so`: apps
/// normally keep native libraries inside the APK, where only the linker finds them.
/// Call it before loading the first model. Repeating it with the same path is a
/// no-op; another path is an error, because `ort` binds one library per process.
///
/// `ort` panics on a missing or too old library, and the release profile turns a
/// panic into an abort of the whole app, so both are checked here first.
pub fn init_ort(path: &Path) -> Result<()> {
    let mut loaded = LOADED.lock().map_err(|_| anyhow!("ORT init lock"))?;
    if let Some(previous) = loaded.as_ref() {
        ensure!(
            previous == path,
            "ONNX Runtime is already loaded from {}",
            previous.display()
        );
        return Ok(());
    }
    let name = path
        .to_str()
        .context("ONNX Runtime path is not valid UTF-8")?;
    ensure!(!name.is_empty(), "ONNX Runtime path is empty");
    check_library(path)?;
    ort::init_from(name)
        .with_name("jessica-wake")
        .with_telemetry(false)
        .commit()?;
    *loaded = Some(path.to_path_buf());
    Ok(())
}

/// Open the library and check that it offers the API version `ort` was built for.
fn check_library(path: &Path) -> Result<()> {
    if !path.is_absolute() {
        // `ort` resolves relative names against the executable and unwraps this.
        std::env::current_exe().context("cannot resolve a relative ONNX Runtime path")?;
    }
    // SAFETY: loading a library runs its initialisers; the caller chose this file
    // as the ONNX Runtime to run in this process.
    let lib = unsafe { libloading::Library::new(path) }
        .with_context(|| format!("cannot load ONNX Runtime from {}", path.display()))?;
    // SAFETY: `OrtGetApiBase` has this signature in every ONNX Runtime release, and
    // the struct it returns is static data of the library, which is still open.
    let (version, has_api) = unsafe {
        let get_base: libloading::Symbol<unsafe extern "C" fn() -> *const ort::sys::OrtApiBase> =
            lib.get(b"OrtGetApiBase")
                .with_context(|| format!("{} is not ONNX Runtime", path.display()))?;
        let base = get_base();
        ensure!(!base.is_null(), "OrtGetApiBase returned null");
        let version = CStr::from_ptr(((*base).GetVersionString)())
            .to_string_lossy()
            .into_owned();
        // Asking an older library for a newer API prints to stderr and returns null.
        let has_api = !((*base).GetApi)(ort::sys::ORT_API_VERSION).is_null();
        (version, has_api)
    };
    // Never unload it: `ort` opens the same library again right after this.
    std::mem::forget(lib);
    if !has_api {
        bail!(
            "ONNX Runtime {version} is too old; 1.{}.0 or newer is needed",
            ort::MINOR_VERSION
        );
    }
    Ok(())
}
