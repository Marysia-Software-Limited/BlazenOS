//! A bad ONNX Runtime path must be an error, not a panic (the release profile
//! aborts on panic, which would take the whole app down).

use std::path::Path;

use jessica_wake::init_ort;

#[test]
fn unusable_libraries_are_errors() {
    let missing = init_ort(Path::new("/nonexistent/libonnxruntime.so")).unwrap_err();
    assert!(format!("{missing:#}").contains("/nonexistent/libonnxruntime.so"));

    assert!(init_ort(Path::new("")).is_err());

    // Not a shared library at all.
    let manifest = Path::new(env!("CARGO_MANIFEST_DIR")).join("Cargo.toml");
    assert!(init_ort(&manifest).is_err());
}
