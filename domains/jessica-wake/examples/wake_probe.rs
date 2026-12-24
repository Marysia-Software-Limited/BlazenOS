//! Wake-model probe for a host or an Android device
//! (build it with `cargo ndk -t arm64-v8a build --release -p jessica-wake --example wake_probe`):
//! `wake_probe <model_dir> <libonnxruntime> [raw mono-16k-i16 file]`
//!
//! Prints the score of the audio (default: 1 s of silence) and what the detector
//! costs per 80 ms frame, both in wall time and in CPU time of the whole process.

use std::path::Path;
use std::time::Instant;

use anyhow::{Context, Result};
use jessica_wake::{init_ort, Detector, WakeModel, SAMPLE_RATE};

const FRAME: usize = SAMPLE_RATE * 80 / 1000;
const SECONDS: usize = 20;

fn cpu_ms() -> f64 {
    let mut t = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    // SAFETY: `t` is a valid out-pointer for the call.
    unsafe { libc::clock_gettime(libc::CLOCK_PROCESS_CPUTIME_ID, &mut t) };
    t.tv_sec as f64 * 1e3 + t.tv_nsec as f64 / 1e6
}

fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().collect();
    let dir = args.get(1).context("usage: wake_probe <model_dir> <ort>")?;
    let ort = args.get(2).context("usage: wake_probe <model_dir> <ort>")?;
    let audio: Vec<i16> = match args.get(3) {
        Some(raw) => std::fs::read(raw)?
            .chunks_exact(2)
            .map(|b| i16::from_le_bytes([b[0], b[1]]))
            .collect(),
        None => vec![0; SAMPLE_RATE],
    };

    let start = Instant::now();
    init_ort(Path::new(ort))?;
    let mut model = WakeModel::load(Path::new(dir))?;
    println!("load      {:.1} ms", start.elapsed().as_secs_f64() * 1e3);
    println!(
        "score     {:.6} ({} samples)",
        model.score(&audio)?,
        audio.len()
    );

    // Real-time pace: idle gaps between frames are where thread-pool spinning
    // and CPU frequency scaling show up, as they would in the app.
    let mut detector = Detector::new(model, 0.5, 2500);
    let frames = SECONDS * SAMPLE_RATE / FRAME;
    let mut worst = 0.0f64;
    let mut busy = 0.0f64;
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
        worst = worst.max(ms);
        let due = std::time::Duration::from_millis(80 * (i as u64 + 1));
        std::thread::sleep(due.saturating_sub(start.elapsed()));
    }
    if let Some(e) = detector.last_error() {
        println!("error     {e}");
    }
    let cpu = cpu_ms() - cpu;
    println!(
        "per 80 ms wall {:.2} ms avg, {worst:.1} ms worst; CPU {:.2} ms = {:.1} % of one core",
        busy / frames as f64,
        cpu / frames as f64,
        cpu / (frames as f64 * 80.0) * 100.0
    );
    Ok(())
}
