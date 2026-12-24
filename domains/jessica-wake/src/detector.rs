//! Rolling-window detector over pushed PCM.
//!
//! Same numbers as the Pi unit's loop: the last 2.5 s of audio are scored every
//! 200 ms, starting once 1 s has arrived. The clock here is the audio itself
//! (samples pushed), so results do not depend on how the caller cuts its chunks.

use anyhow::Result;

use crate::WakeModel;

/// Input sample rate (Hz), mono.
pub const SAMPLE_RATE: usize = 16_000;
/// Audio kept and scored: 2.5 s.
pub const BUFFER_SAMPLES: usize = SAMPLE_RATE * 5 / 2;
/// New audio between two scorings: 200 ms.
pub const HOP_SAMPLES: usize = SAMPLE_RATE / 5;
/// Nothing is scored before this much audio has arrived: 1 s.
pub const MIN_SAMPLES: usize = SAMPLE_RATE;

/// Scores a window of mono 16 kHz audio. [`WakeModel`] in production, a fake in tests.
pub trait Scorer {
    fn score(&mut self, audio: &[i16]) -> Result<f32>;
}

impl Scorer for WakeModel {
    fn score(&mut self, audio: &[i16]) -> Result<f32> {
        WakeModel::score(self, audio)
    }
}

pub struct Detector<S: Scorer = WakeModel> {
    scorer: S,
    threshold: f32,
    refractory_samples: u64,
    buffer: Vec<i16>,
    since_score: usize,
    refractory_left: u64,
    last_score: f32,
    last_error: Option<String>,
}

impl<S: Scorer> Detector<S> {
    /// A word stays inside the 2.5 s window after it was spoken, so a
    /// `refractory_ms` below 2500 can report the same word twice unless the
    /// caller calls [`Detector::reset`] after a detection.
    pub fn new(scorer: S, threshold: f32, refractory_ms: u32) -> Self {
        Self {
            scorer,
            threshold,
            refractory_samples: u64::from(refractory_ms) * SAMPLE_RATE as u64 / 1000,
            buffer: Vec::with_capacity(BUFFER_SAMPLES + HOP_SAMPLES),
            since_score: 0,
            refractory_left: 0,
            last_score: 0.0,
            last_error: None,
        }
    }

    /// Feed any amount of audio. Returns the score of a detection (score ≥
    /// threshold outside the refractory time), at most one per call.
    ///
    /// A failed scoring counts as "no detection"; see [`Detector::last_error`].
    pub fn push(&mut self, mut pcm: &[i16]) -> Option<f32> {
        let mut hit = None;
        while !pcm.is_empty() {
            let (chunk, rest) = pcm.split_at(pcm.len().min(HOP_SAMPLES - self.since_score));
            pcm = rest;
            self.buffer.extend_from_slice(chunk);
            if self.buffer.len() > BUFFER_SAMPLES {
                self.buffer.drain(..self.buffer.len() - BUFFER_SAMPLES);
            }
            self.refractory_left = self.refractory_left.saturating_sub(chunk.len() as u64);
            self.since_score += chunk.len();
            if self.since_score < HOP_SAMPLES {
                break;
            }
            self.since_score = 0;
            if self.buffer.len() < MIN_SAMPLES {
                continue;
            }
            match self.scorer.score(&self.buffer) {
                Ok(score) => {
                    self.last_score = score;
                    self.last_error = None;
                    if hit.is_none() && score >= self.threshold && self.refractory_left == 0 {
                        self.refractory_left = self.refractory_samples;
                        hit = Some(score);
                    }
                }
                Err(e) => self.last_error = Some(format!("{e:#}")),
            }
        }
        hit
    }

    /// Score of the most recently scored window (0 before the first one).
    pub fn last_score(&self) -> f32 {
        self.last_score
    }

    /// Why the most recent scoring failed; `None` once one succeeds again.
    pub fn last_error(&self) -> Option<&str> {
        self.last_error.as_deref()
    }

    /// Forget the buffered audio and the refractory time.
    pub fn reset(&mut self) {
        self.buffer.clear();
        self.since_score = 0;
        self.refractory_left = 0;
        self.last_score = 0.0;
        self.last_error = None;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use anyhow::anyhow;

    /// Scores by the loudest sample in the window (i16::MAX → 1.0) and records
    /// every window it was given; a window ending in `i16::MIN` fails.
    #[derive(Default)]
    struct Fake {
        windows: Vec<Vec<i16>>,
    }

    impl Scorer for Fake {
        fn score(&mut self, audio: &[i16]) -> Result<f32> {
            self.windows.push(audio.to_vec());
            if audio.last() == Some(&i16::MIN) {
                return Err(anyhow!("fake failure"));
            }
            let peak = audio.iter().copied().max().unwrap_or(0);
            Ok(f32::from(peak) / f32::from(i16::MAX))
        }
    }

    fn detector(refractory_ms: u32) -> Detector<Fake> {
        Detector::new(Fake::default(), 0.5, refractory_ms)
    }

    #[test]
    fn waits_for_one_second_then_scores_every_hop() {
        let mut d = detector(0);
        d.push(&vec![0; MIN_SAMPLES - 1]);
        assert!(d.scorer.windows.is_empty());
        d.push(&[0]);
        assert_eq!(d.scorer.windows.len(), 1);
        assert_eq!(d.scorer.windows[0].len(), MIN_SAMPLES);
        d.push(&vec![0; HOP_SAMPLES - 1]);
        assert_eq!(d.scorer.windows.len(), 1);
        d.push(&[0]);
        assert_eq!(d.scorer.windows.len(), 2);
    }

    #[test]
    fn window_is_the_last_two_and_a_half_seconds() {
        let audio: Vec<i16> = (0..SAMPLE_RATE * 4).map(|i| (i % 30_000) as i16).collect();
        let mut d = detector(0);
        d.push(&audio);
        let last = d.scorer.windows.last().unwrap();
        assert_eq!(last.len(), BUFFER_SAMPLES);
        assert_eq!(last[..], audio[audio.len() - BUFFER_SAMPLES..]);
    }

    #[test]
    fn chunk_size_does_not_change_what_is_scored() {
        let audio: Vec<i16> = (0..SAMPLE_RATE * 4).map(|i| (i % 9_000) as i16).collect();
        let mut whole = detector(1500);
        whole.push(&audio);
        for chunk in [1, 160, 1280, 5000] {
            let mut d = detector(1500);
            for c in audio.chunks(chunk) {
                d.push(c);
            }
            assert!(d.scorer.windows == whole.scorer.windows, "chunk {chunk}");
        }
    }

    #[test]
    fn reports_once_then_stays_silent_for_the_refractory_time() {
        let mut d = detector(1000);
        let hop = vec![i16::MAX; HOP_SAMPLES];
        let hits: Vec<usize> = (0..16).filter(|_| d.push(&hop).is_some()).collect();
        // First scoring after the 5th hop (1 s), then every 1000 ms = 5 hops.
        assert_eq!(hits, [4, 9, 14]);
        assert_eq!(d.last_score(), 1.0);
    }

    #[test]
    fn threshold_is_inclusive_and_misses_only_update_last_score() {
        let mut d = Detector::new(Fake::default(), 1.0, 0);
        assert_eq!(d.push(&vec![i16::MAX / 2; MIN_SAMPLES]), None);
        assert!(d.last_score() > 0.4 && d.last_score() < 0.6);
        assert_eq!(d.push(&vec![i16::MAX; HOP_SAMPLES]), Some(1.0));
    }

    #[test]
    fn a_long_push_reports_one_detection() {
        let mut d = detector(200);
        assert_eq!(d.push(&vec![i16::MAX; SAMPLE_RATE * 5]), Some(1.0));
        // The refractory time of that one detection is long over.
        assert_eq!(d.push(&vec![i16::MAX; HOP_SAMPLES]), Some(1.0));
    }

    #[test]
    fn scorer_failure_is_kept_and_clears_on_success() {
        let mut d = detector(0);
        assert_eq!(d.push(&vec![i16::MIN; MIN_SAMPLES]), None);
        assert_eq!(d.last_error(), Some("fake failure"));
        assert!(d.push(&vec![i16::MAX; HOP_SAMPLES]).is_some());
        assert_eq!(d.last_error(), None);
    }

    #[test]
    fn reset_forgets_audio_and_refractory() {
        let mut d = detector(60_000);
        assert!(d.push(&vec![i16::MAX; MIN_SAMPLES]).is_some());
        d.reset();
        assert_eq!(d.last_score(), 0.0);
        assert!(d.push(&vec![i16::MAX; MIN_SAMPLES - 1]).is_none());
        assert!(d.push(&[i16::MAX]).is_some());
    }
}
