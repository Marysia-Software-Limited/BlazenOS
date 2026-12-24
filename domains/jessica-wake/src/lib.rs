//! `jessica-wake` — the wake-word pipeline shared by the Pi 5 appliance and the
//! mobile apps.
//!
//! - [`WakeModel`]: the three openWakeWord ONNX stages, audio in → score out.
//! - [`Detector`]: rolling window + threshold + refractory time over pushed PCM,
//!   with an optional energy [`Gate`] that skips scoring in a quiet room.
//! - [`init_ort`]: loads ONNX Runtime from a path known only at runtime (Android).
//!
//! Input is always mono 16 kHz `i16`. There is no audio I/O, no IPC and no async
//! runtime here: capturing audio and acting on a detection belong to the platform.
//! The Pi unit (`blazend-wake`) uses [`WakeModel`] with its own ring-polling loop.

#![deny(unsafe_op_in_unsafe_fn)]

mod detector;
mod model;
mod runtime;

pub use detector::{Detector, Gate, Scorer, BUFFER_SAMPLES, HOP_SAMPLES, MIN_SAMPLES, SAMPLE_RATE};
pub use model::{WakeModel, DEFAULT_CLASSIFIER};
pub use runtime::init_ort;
