//! `blazend-nlu` — fast-path intent router.
//!
//! Subscribes to `asr.final` (from `blazend-asr`), runs the shared
//! `jessica-core` regex intent router over the bilingual (EN+PL)
//! `configs/intents/system.yaml`, and publishes `nlu.intent` for every
//! match. Action/tool/confirm are resolved downstream by the orchestrator
//! from the same YAML, so the wire event carries only intent + language +
//! params + transcript. Misses are silent — the orchestrator falls back to
//! the LLM `brain`.
//!
//! This is the **appliance's consumer of the shared Rust core**: the exact
//! same `IntentRouter` that powers the iOS/Android apps via `jessica-ffi`.
//! See docs/14-RUST-PYTHON-SPLIT.md and docs/17-MOBILE-MONOREPO.md.

use std::path::{Path, PathBuf};
use std::time::Duration;

use blazend_ipc::{runtime_dir, Event, EventEnvelope, Publisher, Subscriber};
use clap::Parser;
use jessica_core::IntentRouter;

#[derive(Parser, Debug)]
#[command(name = "blazend-nlu", version)]
struct Args {
    /// Path to the intents YAML. Defaults to
    /// `$BLAZEN_CONFIG_ROOT/intents/system.yaml`, else the on-device
    /// `/etc/blazen/intents/system.yaml`.
    #[arg(long)]
    intents: Option<PathBuf>,
}

fn default_intents_path() -> PathBuf {
    match std::env::var("BLAZEN_CONFIG_ROOT") {
        Ok(root) => PathBuf::from(root).join("intents").join("system.yaml"),
        Err(_) => PathBuf::from("/etc/blazen/intents/system.yaml"),
    }
}

fn load_router(path: &Path) -> anyhow::Result<IntentRouter> {
    let yaml = std::fs::read_to_string(path)
        .map_err(|e| anyhow::anyhow!("reading intents {}: {e}", path.display()))?;
    IntentRouter::from_yaml(&yaml)
        .map_err(|e| anyhow::anyhow!("parsing intents {}: {e}", path.display()))
}

/// Pure routing step: turn an `asr.final` (language, text) into an optional
/// `nlu.intent` event. Side-effect-free so it is trivially unit-tested
/// across EN and PL.
fn route(router: &IntentRouter, language: &str, text: &str) -> Option<Event> {
    let m = router.match_intent(text, language)?;
    Some(Event::NluIntent {
        intent: m.name,
        language: m.language,
        params: m.params,
        transcript: text.to_string(),
        confidence: None,
        speaker_sim: None,
        speaker_owner: None,
    })
}

/// Copy the ASR-side quality fields into an outgoing NLU event so downstream
/// consumers (dispatcher confirmations, speaker policy) see them (2026-09-08).
fn carry_asr_fields(event: &mut Event, conf: f32, sim: Option<f32>, owner: Option<bool>) {
    match event {
        Event::NluIntent {
            confidence,
            speaker_sim,
            speaker_owner,
            ..
        }
        | Event::NluMiss {
            confidence,
            speaker_sim,
            speaker_owner,
            ..
        } => {
            *confidence = Some(conf);
            *speaker_sim = sim;
            *speaker_owner = owner;
        }
        _ => {}
    }
}

/// Connect to the ASR publisher socket, retrying until it appears.
async fn connect_asr(asr_sock: &Path) -> Subscriber {
    loop {
        match Subscriber::connect(asr_sock).await {
            Ok(s) => return s,
            Err(_) => tokio::time::sleep(Duration::from_millis(200)).await,
        }
    }
}

/// Run the router loop: read `asr.final`, publish `nlu.intent` on a match.
async fn run(asr_sock: PathBuf, nlu_sock: PathBuf, router: IntentRouter) -> anyhow::Result<()> {
    let publisher = Publisher::bind(&nlu_sock).await?;
    tracing::info!(socket = ?publisher.socket_path, intents = router.len(), "nlu online");
    let mut sub = connect_asr(&asr_sock).await;
    tracing::info!(asr = ?asr_sock, "nlu subscribed to asr.final");
    while let Some(env) = sub.next().await? {
        if let Event::AsrFinal {
            language,
            text,
            confidence,
            speaker_sim,
            speaker_owner,
        } = env.event
        {
            match route(&router, &language, &text) {
                Some(mut intent_event) => {
                    if let Event::NluIntent { ref intent, .. } = intent_event {
                        tracing::info!(%intent, %language, %text, "intent matched");
                    }
                    carry_asr_fields(&mut intent_event, confidence, speaker_sim, speaker_owner);
                    publisher
                        .publish(EventEnvelope::new("blazend-nlu", env.ts_ms, intent_event))
                        .await?;
                }
                None => {
                    tracing::debug!(%language, %text, "no fast-path intent → nlu.miss");
                    let mut miss = Event::NluMiss {
                        language,
                        transcript: text,
                        confidence: None,
                        speaker_sim: None,
                        speaker_owner: None,
                    };
                    carry_asr_fields(&mut miss, confidence, speaker_sim, speaker_owner);
                    publisher
                        .publish(EventEnvelope::new("blazend-nlu", env.ts_ms, miss))
                        .await?;
                }
            }
        }
    }
    Ok(())
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> anyhow::Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env().unwrap_or_else(|_| "info".into()),
        )
        .init();
    let args = Args::parse();
    let intents_path = args.intents.unwrap_or_else(default_intents_path);
    let router = load_router(&intents_path)?;
    run(
        runtime_dir().join("asr.sock"),
        runtime_dir().join("nlu.sock"),
        router,
    )
    .await
}

#[cfg(test)]
mod tests {
    use super::*;

    const TEST_INTENTS: &str = r#"
version: 1
intents:
  - name: time_query
    triggers:
      en: ["what time is it", "what's the time"]
      pl: ["która godzina", "która jest godzina"]
    action: tool_call
    tool: clock.time
  - name: volume_set
    triggers:
      en: ['set (the )?volume to (?P<value>\d{1,3})']
      pl: ['ustaw głośność na (?P<value>\d{1,3})']
    action: mutate
"#;

    fn router() -> IntentRouter {
        IntentRouter::from_yaml(TEST_INTENTS).expect("test intents parse")
    }

    #[test]
    fn routes_en_intent() {
        let r = router();
        let ev = route(&r, "en", "what time is it").expect("EN match");
        match ev {
            Event::NluIntent {
                intent,
                language,
                transcript,
                ..
            } => {
                assert_eq!(intent, "time_query");
                assert_eq!(language, "en");
                assert_eq!(transcript, "what time is it");
            }
            other => panic!("wrong event: {other:?}"),
        }
    }

    #[test]
    fn routes_pl_intent_with_params() {
        let r = router();
        let ev = route(&r, "pl", "ustaw głośność na 30").expect("PL match");
        match ev {
            Event::NluIntent {
                intent,
                language,
                params,
                ..
            } => {
                assert_eq!(intent, "volume_set");
                assert_eq!(language, "pl");
                assert_eq!(params.get("value").map(String::as_str), Some("30"));
            }
            other => panic!("wrong event: {other:?}"),
        }
    }

    #[test]
    fn miss_returns_none() {
        let r = router();
        assert!(route(&r, "en", "tell me a story about dragons").is_none());
    }

    /// End-to-end IPC path: a stand-in ASR publisher feeds `asr.final` into a
    /// live `run()` loop; we assert the matching `nlu.intent` comes out on the
    /// nlu socket. Exercises both EN and PL through the real wire format.
    #[tokio::test]
    async fn ipc_asr_final_to_nlu_intent() {
        let dir = std::env::temp_dir().join(format!("blazend-nlu-test-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let asr_sock = dir.join("asr.sock");
        let nlu_sock = dir.join("nlu.sock");

        // Stand-in for blazend-asr.
        let asr_pub = Publisher::bind(&asr_sock).await.unwrap();
        tokio::time::sleep(Duration::from_millis(30)).await;

        // The unit under test.
        let r = router();
        let asr_c = asr_sock.clone();
        let nlu_c = nlu_sock.clone();
        tokio::spawn(async move { run(asr_c, nlu_c, r).await.unwrap() });

        // Let run() bind nlu.sock and connect to asr.sock.
        tokio::time::sleep(Duration::from_millis(400)).await;

        // Stand-in for the orchestrator: read nlu.intent.
        let mut nlu_sub = Subscriber::connect(&nlu_sock).await.unwrap();
        tokio::time::sleep(Duration::from_millis(50)).await;

        // EN utterance → time_query.
        asr_pub
            .publish(EventEnvelope::new(
                "blazend-asr",
                100,
                Event::AsrFinal {
                    language: "en".into(),
                    text: "what time is it".into(),
                    confidence: 0.9,
                    speaker_sim: None,
                    speaker_owner: None,
                },
            ))
            .await
            .unwrap();

        let env = tokio::time::timeout(Duration::from_secs(3), nlu_sub.next())
            .await
            .expect("nlu.intent timed out")
            .unwrap()
            .unwrap();
        assert_eq!(env.source, "blazend-nlu");
        match env.event {
            Event::NluIntent {
                intent, language, ..
            } => {
                assert_eq!(intent, "time_query");
                assert_eq!(language, "en");
            }
            other => panic!("wrong event: {other:?}"),
        }

        // PL utterance with a slot → volume_set / value=45.
        asr_pub
            .publish(EventEnvelope::new(
                "blazend-asr",
                200,
                Event::AsrFinal {
                    language: "pl".into(),
                    text: "ustaw głośność na 45".into(),
                    confidence: 0.9,
                    speaker_sim: Some(0.8),
                    speaker_owner: Some(true),
                },
            ))
            .await
            .unwrap();

        let env = tokio::time::timeout(Duration::from_secs(3), nlu_sub.next())
            .await
            .expect("PL nlu.intent timed out")
            .unwrap()
            .unwrap();
        match env.event {
            Event::NluIntent { intent, params, .. } => {
                assert_eq!(intent, "volume_set");
                assert_eq!(params.get("value").map(String::as_str), Some("45"));
            }
            other => panic!("wrong event: {other:?}"),
        }

        // Unmatched utterance → nlu.miss (routed to the conversational brain).
        asr_pub
            .publish(EventEnvelope::new(
                "blazend-asr",
                300,
                Event::AsrFinal {
                    language: "pl".into(),
                    text: "opowiedz mi bajkę o smoku".into(),
                    confidence: 0.9,
                    speaker_sim: None,
                    speaker_owner: None,
                },
            ))
            .await
            .unwrap();

        let env = tokio::time::timeout(Duration::from_secs(3), nlu_sub.next())
            .await
            .expect("nlu.miss timed out")
            .unwrap()
            .unwrap();
        match env.event {
            Event::NluMiss {
                language,
                transcript,
                confidence,
                ..
            } => {
                assert_eq!(language, "pl");
                assert_eq!(transcript, "opowiedz mi bajkę o smoku");
                assert_eq!(confidence, Some(0.9)); // ASR fields carried through
            }
            other => panic!("expected nlu.miss, got: {other:?}"),
        }

        let _ = std::fs::remove_dir_all(&dir);
    }

    /// Conformance: the real shared `configs/intents/system.yaml` must compile
    /// in the Rust router (Rust regex is stricter than Python — no lookaround/
    /// backrefs — so a bad trigger fails here, not on the device).
    #[test]
    fn real_system_intents_compile() {
        let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../../../configs/intents/system.yaml");
        let yaml = std::fs::read_to_string(&path).expect("read system.yaml");
        let router =
            IntentRouter::from_yaml(&yaml).expect("system.yaml compiles in the Rust router");
        assert!(router.len() > 20);
        // The Phase 4d command intents route + capture slots as expected.
        assert_eq!(
            router
                .match_intent("jaka jest pogoda", "pl")
                .map(|m| m.name),
            Some("weather_query".into())
        );
        let m = router
            .match_intent("pogoda w Gdańsku", "pl")
            .expect("weather w/ city");
        assert_eq!(m.params.get("place").map(String::as_str), Some("Gdańsku"));
        // Memory writes capture their slots and out-rank the broad radio trigger.
        let r = router
            .match_intent("zapamiętaj że radio gra fajnie", "pl")
            .expect("remember");
        assert_eq!(r.name, "remember_note");
        assert_eq!(
            r.params.get("text").map(String::as_str),
            Some("radio gra fajnie")
        );
        let n = router
            .match_intent("mam na imię Paweł", "pl")
            .expect("name");
        assert_eq!(n.name, "set_name");
        assert_eq!(n.params.get("name").map(String::as_str), Some("Paweł"));

        // Cancelling: one reminder by its subject, or all of them.
        let cancel = |text: &str, language: &str| {
            let m = router.match_intent(text, language).expect("cancel");
            assert_eq!(m.name, "reminder_delete", "{text}");
            let subject = m.params["text"].trim().to_string();
            (subject, m.params.contains_key("all"))
        };
        assert_eq!(
            cancel("usuń przypomnienie o herbacie", "pl"),
            ("o herbacie".into(), false)
        );
        assert_eq!(cancel("anuluj budzik", "pl"), (String::new(), false));
        assert!(!cancel("odwołaj przypomnienie", "pl").1);
        assert!(cancel("usuń wszystkie przypomnienia", "pl").1);
        assert_eq!(
            cancel("delete the reminder about tea", "en"),
            ("about tea".into(), false)
        );
        assert!(cancel("delete all reminders", "en").1);

        // What add_reminder captures is enough for the shared time parser.
        let now = "2026-12-24T14:05:00".parse().unwrap();
        for (text, language, due, subject) in [
            (
                "przypomnij mi o lekach o ósmej",
                "pl",
                "2026-12-25T08:00:00",
                "o lekach",
            ),
            ("nastaw budzik na siódmą", "pl", "2026-12-25T07:00:00", ""),
            (
                "ustaw budzik za kwadrans ósma",
                "pl",
                "2026-12-25T07:45:00",
                "",
            ),
            (
                "obudź mnie o wpół do siódmej",
                "pl",
                "2026-12-25T06:30:00",
                "",
            ),
            (
                "remind me to take my pills at eight",
                "en",
                "2026-12-25T08:00:00",
                "take my pills",
            ),
            (
                "set an alarm for half past seven",
                "en",
                "2026-12-25T07:30:00",
                "",
            ),
        ] {
            let m = router.match_intent(text, language).expect("reminder");
            assert_eq!(m.name, "add_reminder", "{text}");
            let r = jessica_core::parse_reminder(&m.params["text"], now).expect("time");
            assert_eq!(
                (r.due.to_string().as_str(), r.text.as_str()),
                (due, subject),
                "{text}"
            );
        }
    }
}
