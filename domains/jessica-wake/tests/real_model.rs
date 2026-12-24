//! Runs the real models when they are on this machine (`make models`), else skips.

use std::path::{Path, PathBuf};

use jessica_wake::{
    init_ort, Detector, Gate, WakeModel, BUFFER_SAMPLES, DEFAULT_CLASSIFIER, SAMPLE_RATE,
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

/// Speech clips: raw mono 16 kHz `i16` files, e.g.
/// `echo "Dżesika!" | piper -m pl_PL-gosia-medium.onnx -f a.wav` then
/// `ffmpeg -i a.wav -af adelay=1000,apad=pad_dur=3 -ar 16000 -ac 1 -f s16le a.raw`.
fn clips() -> Vec<(String, Vec<i16>)> {
    let dir = repo_root().join("rpi5/tests/fixtures/audio/wake");
    let mut clips: Vec<_> = std::fs::read_dir(&dir)
        .into_iter()
        .flatten()
        .flatten()
        .filter(|f| f.path().extension().is_some_and(|e| e == "raw"))
        .map(|f| {
            let pcm = std::fs::read(f.path())
                .unwrap()
                .chunks_exact(2)
                .map(|b| i16::from_le_bytes([b[0], b[1]]))
                .collect();
            (f.file_name().to_string_lossy().into_owned(), pcm)
        })
        .collect();
    if clips.is_empty() {
        println!("SKIP: no *.raw speech clips in {}", dir.display());
    }
    clips.sort();
    clips
}

/// The clip with its peak at `peak`, over room noise of about RMS 70 (the idle
/// level of the reference tablet).
fn in_a_room(clip: &[i16], peak: i32) -> Vec<i16> {
    let loudest = clip.iter().map(|s| i32::from(s.unsigned_abs())).max();
    let loudest = loudest.unwrap_or(1).max(1);
    let mut x: u32 = 7;
    clip.iter()
        .map(|&s| {
            x = x.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
            let noise = (x >> 16) as i32 % 243 - 121;
            (i32::from(s) * peak / loudest + noise) as i16
        })
        .collect()
}

#[test]
fn gate_and_embedding_reuse_change_no_score() {
    let Some(dir) = models() else { return };
    let threshold = 0.4; // the Android app's
    let mut detections = 0;
    for (name, clip) in clips() {
        for (level, audio) in [
            ("full scale", clip.clone()),
            ("peak 16000", in_a_room(&clip, 16_000)),
            ("peak 3000", in_a_room(&clip, 3_000)),
            ("peak 1500", in_a_room(&clip, 1_500)),
        ] {
            let run = |gate: Option<Gate>| {
                let mut model = WakeModel::load(&dir).unwrap();
                if gate.is_some() {
                    model = model.reuse_embeddings();
                }
                let mut d = Detector::new(model, threshold, 2500);
                d.set_gate(gate);
                let (mut hits, mut scores) = (Vec::new(), Vec::new());
                for (i, frame) in audio.chunks(1280).enumerate() {
                    if let Some(score) = d.push(frame) {
                        hits.push(((i + 1) * 80, score));
                    }
                    scores.push(d.last_score());
                }
                assert_eq!(d.last_error(), None);
                (hits, scores)
            };
            let peak = |s: &[f32]| s.iter().copied().fold(0.0, f32::max);
            let (plain, plain_scores) = run(None);
            let (gated, gated_scores) = run(Some(Gate::default()));
            println!("{name} {level}: {plain:?} / {gated:?}");
            assert_eq!(gated, plain, "{name}, {level}");
            // Whatever the gate did not skip is the very same score.
            for (g, p) in gated_scores.iter().zip(&plain_scores) {
                assert!(*g == 0.0 || g == p, "{name}, {level}: {g} instead of {p}");
            }
            assert_eq!(peak(&gated_scores), peak(&plain_scores), "{name}, {level}");
            println!("    peak {} / {}", peak(&plain_scores), peak(&gated_scores));
            detections += plain.len();
        }
    }
    println!("{detections} detections compared");
}

#[test]
fn reused_embeddings_give_bit_equal_scores_on_noise() {
    let Some(dir) = models() else { return };
    let audio = in_a_room(&vec![1; SAMPLE_RATE * 6], 1);
    let run = |model: WakeModel| {
        let mut d = Detector::new(model, 0.4, 2500);
        let score = |f| {
            d.push(f);
            d.last_score().to_bits()
        };
        audio.chunks(3200).map(score).collect::<Vec<_>>()
    };
    let plain = run(WakeModel::load(&dir).unwrap());
    let reused = run(WakeModel::load(&dir).unwrap().reuse_embeddings());
    assert_eq!(plain, reused);
}
