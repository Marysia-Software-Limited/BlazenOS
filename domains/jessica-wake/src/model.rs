//! openWakeWord inference pipeline (3-stage ONNX via `ort`), replicating
//! `openwakeword.utils.AudioFeatures` exactly so it matches the Python-trained
//! `models/wake/jessica.onnx`:
//!
//! audio i16 → **melspectrogram.onnx** → squeeze to `(frames, 32)` → transform
//! `x/10 + 2` → sliding 76-frame windows (step 8) → **embedding_model.onnx** →
//! `(W, 96)` → each 16-embedding window → **jessica.onnx** → score.
//! [`WakeModel::score`] takes the max score over the windows in the rolling buffer.

use std::collections::VecDeque;
use std::path::Path;

use anyhow::{anyhow, ensure, Context, Result};
use ndarray::{s, Array2, Array4, Axis};
use ort::session::Session;
use ort::value::Tensor;

/// Classifier used by [`WakeModel::load`].
pub const DEFAULT_CLASSIFIER: &str = "jessica.onnx";

const MEL_WINDOW: usize = 76;
const MEL_STEP: usize = 8;
const MEL_BINS: usize = 32;
const EMB_DIM: usize = 96;
const CLF_WINDOW: usize = 16;

pub struct WakeModel {
    melspec: Session,
    embedding: Session,
    classifier: Session,
    /// The last two scored windows, newest last; `None` when reuse is off.
    recent: Option<VecDeque<Embedded>>,
}

/// What the embedding stage saw and answered for one scored window.
struct Embedded {
    mel: Vec<f32>,
    embeddings: Vec<f32>,
}

impl Embedded {
    /// The embedding of a mel patch bit-equal in value to `patch`, if there is one.
    fn find(&self, patch: &[f32]) -> Option<&[f32]> {
        self.embeddings
            .chunks_exact(EMB_DIM)
            .zip(self.mel.windows(patch.len()).step_by(MEL_STEP * MEL_BINS))
            .find(|(_, seen)| *seen == patch)
            .map(|(embedding, _)| embedding)
    }
}

impl WakeModel {
    /// Load `melspectrogram.onnx`, `embedding_model.onnx` and
    /// [`DEFAULT_CLASSIFIER`] from one directory. The sessions are single-threaded:
    /// on the reference tablet a second thread cuts the time per score by a fifth
    /// but, with ONNX Runtime's spinning, doubles the CPU use.
    pub fn load(dir: &Path) -> Result<Self> {
        Self::load_with_classifier(dir, DEFAULT_CLASSIFIER)
    }

    /// Like [`WakeModel::load`] with another classifier file name.
    pub fn load_with_classifier(dir: &Path, classifier: &str) -> Result<Self> {
        Self::load_files(
            &dir.join("melspectrogram.onnx"),
            &dir.join("embedding_model.onnx"),
            &dir.join(classifier),
            1,
        )
    }

    /// Load the three stages from explicit paths, `intra_threads` per session.
    ///
    /// Without a prior [`crate::init_ort`], ONNX Runtime is taken from
    /// `ORT_DYLIB_PATH` (or the system library), and `ort` panics if it is missing.
    pub fn load_files(
        melspec: &Path,
        embedding: &Path,
        classifier: &Path,
        intra_threads: usize,
    ) -> Result<Self> {
        // Always an explicit thread count: ort's default grabs every core and
        // its spin-wait burned ~2.5 cores FLAT on a 16-thread desktop
        // (2026-09-08) for a model this small.
        let session = |p: &Path| -> Result<Session> {
            Session::builder()?
                .with_intra_threads(intra_threads)?
                .commit_from_file(p)
                .with_context(|| format!("loading {}", p.display()))
        };
        Ok(Self {
            melspec: session(melspec)?,
            embedding: session(embedding)?,
            classifier: session(classifier)?,
            recent: None,
        })
    }

    /// Reuse embeddings between overlapping calls of [`WakeModel::score`]. Scores stay
    /// the same: an embedding is reused only when its 76-frame mel patch equals an
    /// earlier one exactly. (Reusing by position alone would change them, because the
    /// mel stage clips relative to the loudest value of the whole window.) With the
    /// [`Detector`](crate::Detector)'s 200 ms step the patches of a window line up
    /// with those of two steps before, which saves up to 17 of 22 embeddings.
    pub fn reuse_embeddings(mut self) -> Self {
        self.recent = Some(VecDeque::new());
        self
    }

    /// `audio` (mono 16 kHz i16) → mel spectrogram `(frames, 32)`, with the
    /// openWakeWord `x/10 + 2` transform applied.
    fn melspectrogram(&mut self, audio: &[i16]) -> Result<Array2<f32>> {
        let samples: Vec<f32> = audio.iter().map(|&s| s as f32).collect();
        let input = Array2::from_shape_vec((1, samples.len()), samples)?;
        let out = self
            .melspec
            .run(ort::inputs!["input" => Tensor::from_array(input)?])?;
        let (_, data) = out[0].try_extract_tensor::<f32>()?;
        let frames = data.len() / MEL_BINS;
        let mut spec = Array2::from_shape_vec((frames, MEL_BINS), data.to_vec())?;
        spec.mapv_inplace(|v| v / 10.0 + 2.0);
        Ok(spec)
    }

    /// Mel `(frames, 32)` → embeddings `(W, 96)` via 76-frame windows (step 8).
    fn embeddings(&mut self, spec: &Array2<f32>) -> Result<Array2<f32>> {
        let frames = spec.shape()[0];
        if frames < MEL_WINDOW {
            return Ok(Array2::zeros((0, EMB_DIM)));
        }
        let mel = spec.as_slice().context("mel is not contiguous")?;
        let patches: Vec<&[f32]> = mel
            .windows(MEL_WINDOW * MEL_BINS)
            .step_by(MEL_STEP * MEL_BINS)
            .collect();
        let known: Vec<Option<&[f32]>> = patches
            .iter()
            .map(|patch| {
                self.recent
                    .iter()
                    .flatten()
                    .rev()
                    .find_map(|e| e.find(patch))
            })
            .collect();
        let missing: Vec<&[f32]> = patches
            .iter()
            .zip(&known)
            .filter_map(|(patch, known)| known.is_none().then_some(*patch))
            .collect();
        let fresh = if missing.is_empty() {
            Vec::new()
        } else {
            let shape = (missing.len(), MEL_WINDOW, MEL_BINS, 1);
            let batch = Array4::from_shape_vec(shape, missing.concat())?;
            let out = self
                .embedding
                .run(ort::inputs!["input_1" => Tensor::from_array(batch)?])?;
            let (_, data) = out[0].try_extract_tensor::<f32>()?;
            ensure!(data.len() == missing.len() * EMB_DIM, "embedding size");
            data.to_vec()
        };
        let mut fresh = fresh.chunks_exact(EMB_DIM);
        let mut embeddings: Vec<f32> = Vec::with_capacity(patches.len() * EMB_DIM);
        for known in &known {
            let embedding = known.or_else(|| fresh.next()).context("embedding count")?;
            embeddings.extend_from_slice(embedding);
        }
        let count = patches.len();
        if let Some(recent) = &mut self.recent {
            if recent.len() == 2 {
                recent.pop_front();
            }
            recent.push_back(Embedded {
                mel: mel.to_vec(),
                embeddings: embeddings.clone(),
            });
        }
        Array2::from_shape_vec((count, EMB_DIM), embeddings).map_err(|e| anyhow!(e))
    }

    /// Max wake score over the 16-embedding windows in `audio`.
    pub fn score(&mut self, audio: &[i16]) -> Result<f32> {
        let spec = self.melspectrogram(audio)?;
        let emb = self.embeddings(&spec)?;
        let w = emb.shape()[0];
        if w < CLF_WINDOW {
            return Ok(0.0);
        }
        let mut best = 0.0f32;
        for j in 0..=(w - CLF_WINDOW) {
            let window = emb
                .slice(s![j..j + CLF_WINDOW, ..])
                .to_owned()
                .insert_axis(Axis(0));
            let out = self
                .classifier
                .run(ort::inputs!["x" => Tensor::from_array(window)?])?;
            let (_, data) = out[0].try_extract_tensor::<f32>()?;
            best = best.max(data[0]);
        }
        Ok(best)
    }
}
