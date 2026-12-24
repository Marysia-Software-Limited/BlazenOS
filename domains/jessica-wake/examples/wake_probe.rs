//! Wake-model probe for a host or an Android device
//! (build it with `cargo ndk -t arm64-v8a build --release -p jessica-wake --example wake_probe`):
//! `wake_probe <model_dir> <libonnxruntime> [audio] [rms_floor] [reuse]`
//!
//! `audio` is a raw mono 16 kHz `i16` file (looped), or `noise:<rms>` for white noise;
//! `rms_floor` above 0 turns on the energy gate, `reuse` the embedding reuse. The
//! `scores` line is a hash of all scores: equal hashes mean bit-equal scores.
//!
//! Prints the score of the audio (default: 1 s of silence) and what the detector
//! costs per 80 ms frame, both in wall time and in CPU time of the whole process.

use std::hash::Hasher;
use std::path::Path;
use std::time::Instant;

use anyhow::{Context, Result};
use jessica_wake::{init_ort, Detector, Gate, WakeModel, SAMPLE_RATE};

const FRAME: usize = SAMPLE_RATE * 80 / 1000;
const SECONDS: usize = 30;

fn cpu_ms() -> f64 {
    let mut t = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    // SAFETY: `t` is a valid out-pointer for the call.
    unsafe { libc::clock_gettime(libc::CLOCK_PROCESS_CPUTIME_ID, &mut t) };
    t.tv_sec as f64 * 1e3 + t.tv_nsec as f64 / 1e6
}

/// Ten seconds of uniform white noise (deterministic).
fn noise(rms: f32) -> Vec<i16> {
    let peak = rms * 3f32.sqrt();
    let mut x: u32 = 7;
    (0..SAMPLE_RATE * 10)
        .map(|_| {
            x = x.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
            (((x >> 8) as f32 / (1u32 << 23) as f32 - 1.0) * peak) as i16
        })
        .collect()
}

fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().collect();
    let dir = args.get(1).context("usage: wake_probe <model_dir> <ort>")?;
    let ort = args.get(2).context("usage: wake_probe <model_dir> <ort>")?;
    let audio: Vec<i16> = match args.get(3) {
        Some(a) if a.starts_with("noise:") => noise(a["noise:".len()..].parse()?),
        Some(raw) => std::fs::read(raw)?
            .chunks_exact(2)
            .map(|b| i16::from_le_bytes([b[0], b[1]]))
            .collect(),
        None => vec![0; SAMPLE_RATE],
    };

    let start = Instant::now();
    init_ort(Path::new(ort))?;
    let mut model = WakeModel::load(Path::new(dir))?;
    if args.get(5).is_some_and(|a| a == "reuse") {
        model = model.reuse_embeddings();
    }
    println!("load      {:.1} ms", start.elapsed().as_secs_f64() * 1e3);
    println!(
        "score     {:.6} ({} samples)",
        model.score(&audio)?,
        audio.len()
    );

    // Real-time pace: idle gaps between frames are where thread-pool spinning
    // and CPU frequency scaling show up, as they would in the app.
    let mut detector = Detector::new(model, 0.5, 2500);
    let rms_floor = args.get(4).map_or(Ok(0), |a| a.parse())?;
    if rms_floor > 0 {
        detector.set_gate(Some(Gate {
            rms_floor,
            ..Gate::default()
        }));
    }
    let frames = SECONDS * SAMPLE_RATE / FRAME;
    let mut worst = 0.0f64;
    let mut busy = 0.0f64;
    let mut hash = std::hash::DefaultHasher::new();
    let cpu = cpu_ms();
    let start = Instant::now();
    for i in 0..frames {
        let at = (i * FRAME) % audio.len();
        let frame: Vec<i16> = audio.iter().cycle().skip(at).take(FRAME).copied().collect();
        let t = Instant::now();
        if let Some(score) = detector.push(&frame) {
            println!("detection {score:.4} at {} ms", (i + 1) * 80);
        }
        let ms = t.elapsed().as_secs_f64() * 1e3;
        busy += ms;
        hash.write_u32(detector.last_score().to_bits());
        worst = worst.max(ms);
        let due = std::time::Duration::from_millis(80 * (i as u64 + 1));
        std::thread::sleep(due.saturating_sub(start.elapsed()));
    }
    if let Some(e) = detector.last_error() {
        println!("error     {e}");
    }
    let cpu = cpu_ms() - cpu;
    println!("scores    {:016x}", hash.finish());
    println!(
        "per 80 ms wall {:.2} ms avg, {worst:.1} ms worst; CPU {:.2} ms = {:.1} % of one core",
        busy / frames as f64,
        cpu / frames as f64,
        cpu / (frames as f64 * 80.0) * 100.0
    );
    Ok(())
}
