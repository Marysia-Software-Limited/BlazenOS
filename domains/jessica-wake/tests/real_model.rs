//! Runs the real models when they are on this machine (`make models`), else skips.

use std::path::{Path, PathBuf};

use jessica_wake::{
    init_ort, Detector, WakeModel, BUFFER_SAMPLES, DEFAULT_CLASSIFIER, SAMPLE_RATE,
};

fn repo_root() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../..")
}

/// `ORT_DYLIB_PATH`, else the library inside the repo venv's `onnxruntime` package.
fn onnxruntime() -> Option<PathBuf> {
    if let Some(p) = std::env::var_os("ORT_DYLIB_PATH").filter(|p| !p.is_empty()) {
        return Some(p.into());
    }
    let pythons = std::fs::read_dir(repo_root().join(".venv/lib")).ok()?;
    pythons
        .flatten()
        .filter_map(|py| std::fs::read_dir(py.path().join("site-packages/onnxruntime/capi")).ok())
        .flat_map(|dir| dir.flatten())
        .find(|f| {
            f.file_name()
                .to_string_lossy()
                .starts_with("libonnxruntime.so")
        })
        .map(|f| f.path())
}

/// The model directory with ONNX Runtime loaded, or `None` with a printed reason.
fn models() -> Option<PathBuf> {
    let dir = repo_root().join("models/wake");
    for f in [
        "melspectrogram.onnx",
        "embedding_model.onnx",
        DEFAULT_CLASSIFIER,
    ] {
        if !dir.join(f).exists() {
            println!(
                "SKIP: {} is missing (run `make models`)",
                dir.join(f).display()
            );
            return None;
        }
    }
    let Some(lib) = onnxruntime() else {
        println!("SKIP: no ONNX Runtime (ORT_DYLIB_PATH unset, none in .venv)");
        return None;
    };
    init_ort(&lib).expect("ONNX Runtime loads");
    Some(dir)
}

#[test]
fn silence_scores_low_and_too_short_audio_scores_zero() {
    let Some(dir) = models() else { return };
    let mut model = WakeModel::load(&dir).unwrap();
    let score = model.score(&vec![0; BUFFER_SAMPLES]).unwrap();
    assert!((0.0..0.1).contains(&score), "silence scored {score}");
    // 1 s gives fewer than the 16 embeddings the classifier needs.
    assert_eq!(model.score(&vec![0; SAMPLE_RATE]).unwrap(), 0.0);
}

#[test]
fn detector_scores_exactly_what_the_model_scores() {
    let Some(dir) = models() else { return };
    // Deterministic noise bursts; any non-trivial signal will do.
    let mut x: u32 = 1;
    let audio: Vec<i16> = (0..BUFFER_SAMPLES)
        .map(|i| {
            x = x.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
            let noise = (x >> 18) as i16 - 8192;
            if (i / 4000) % 2 == 0 {
                noise
            } else {
                noise / 16
            }
        })
        .collect();
    let expected = WakeModel::load(&dir).unwrap().score(&audio).unwrap();
    let mut detector = Detector::new(WakeModel::load(&dir).unwrap(), 2.0, 0);
    for chunk in audio.chunks(1280) {
        assert_eq!(detector.push(chunk), None);
    }
    assert_eq!(detector.last_error(), None);
    assert!((detector.last_score() - expected).abs() < 1e-5);
}

#[test]
fn missing_classifier_is_an_error_that_names_the_file() {
    let Some(dir) = models() else { return };
    let err = WakeModel::load_with_classifier(&dir, "absent.onnx")
        .err()
        .expect("must fail");
    assert!(format!("{err:#}").contains("absent.onnx"), "{err:#}");
}
