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
//! For `add_reminder` and `reminder_delete` the params also carry what the shared
//! core made of the words: `due`, `delay_s`, `day` (with `part`, `from` and `to`),
//! `subject` and `keys`; for `list_reminders` only the day (see [`enrich`]).
//!
//! With `--match` it answers one typed sentence on stdin/stdout and exits.
//!
//! This is the **appliance's consumer of the shared Rust core**: the exact
//! same `IntentRouter` that powers the iOS/Android apps via `jessica-ffi`.
//! See docs/14-RUST-PYTHON-SPLIT.md and docs/17-MOBILE-MONOREPO.md.

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use blazend_ipc::{runtime_dir, Event, EventEnvelope, Publisher, Subscriber};
use clap::Parser;
use jessica_core::{
    parse_reminder, parse_reminder_day, reminder_keys, IntentRouter, LocalDateTime, ReminderDay,
};
use serde::Deserialize;

#[derive(Parser, Debug)]
#[command(name = "blazend-nlu", version)]
struct Args {
    /// Path to the intents YAML. Defaults to
    /// `$BLAZEN_CONFIG_ROOT/intents/system.yaml`, else the on-device
    /// `/etc/blazen/intents/system.yaml`.
    #[arg(long)]
    intents: Option<PathBuf>,

    /// Match one sentence and exit: `{"language": "pl", "text": "…"}` on stdin,
    /// the event as one JSON line on stdout. No socket is opened and the sentence
    /// is not logged. For typed commands (the orchestrator's text door).
    #[arg(long = "match")]
    match_one: bool,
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
/// across EN and PL; `now` is the local time a spoken reminder is relative to.
fn route(
    router: &IntentRouter,
    language: &str,
    text: &str,
    now: Option<LocalDateTime>,
) -> Option<Event> {
    let mut m = router.match_intent(text, language)?;
    if let Some(now) = now {
        enrich(&m.name, &mut m.params, text, now);
    }
    Some(Event::NluIntent {
        intent: m.name,
        language: m.language,
        params: m.params,
        transcript: text.to_string(),
        confidence: None,
        speaker_sim: None,
        speaker_owner: None,
        request_id: None,
    })
}

/// A sentence no intent matches: the conversational brain answers it.
fn miss(language: String, transcript: String) -> Event {
    Event::NluMiss {
        language,
        transcript,
        confidence: None,
        speaker_sim: None,
        speaker_owner: None,
        request_id: None,
    }
}

/// One sentence for `--match`.
#[derive(Deserialize)]
struct MatchRequest {
    language: String,
    text: String,
}

/// `--match`: a JSON [`MatchRequest`] in, the envelope the daemon would publish out.
fn match_once(
    router: &IntentRouter,
    request: &str,
    now: Option<LocalDateTime>,
    ts_ms: u64,
) -> anyhow::Result<String> {
    let MatchRequest { language, text } = serde_json::from_str(request)?;
    let event = route(router, &language, &text, now).unwrap_or_else(|| miss(language, text));
    let envelope = EventEnvelope::new("blazend-nlu", ts_ms, event);
    Ok(serde_json::to_string(&envelope)?)
}

/// Add the time and the subject of a reminder command to its params, all optional:
///
/// * `due` — local `YYYY-MM-DDTHH:MM:SS`; absent when no time was recognised. To add for
///   "jutro rano" it is the usual hour of that part of the day,
/// * `delay_s` — elapsed seconds ("za 10 minut"); wins over `due`,
/// * `day` — `YYYY-MM-DD`: a day without an hour, to cancel or list what is due on it; then
///   there is no `due`. Not for `add_reminder`: she asks for the hour,
/// * `part`, `from`, `to` — next to `day` when a part of it was named ("jutro rano"): its
///   name (see [`jessica_core::DayPart`]) and the local times that bound it; `to` is not
///   included, and for a night it is on the next day,
/// * `subject` — the words that are not the time,
/// * `keys` — word stems of the subject, separated by spaces. Always set, so that its
///   absence tells the orchestrator that nobody has parsed the text.
///
/// "wszystkie alarmy i przypomnienia" means both, so there the captured `kind` is dropped.
///
/// `list_reminders` captures no text, so its day comes from the whole `utterance`.
fn enrich(intent: &str, params: &mut HashMap<String, String>, utterance: &str, now: LocalDateTime) {
    if intent == "list_reminders" {
        if let Some(named) = parse_reminder_day(utterance, now) {
            name_day(params, &named);
        }
        return;
    }
    if !matches!(intent, "add_reminder" | "reminder_delete") {
        return;
    }
    let text = params.get("text").cloned().unwrap_or_default();
    let mut text = text.as_str();
    if intent == "reminder_delete" {
        if let Some(rest) = after_second_kind(text) {
            text = rest;
            params.remove("kind");
        }
    }
    let day = (intent == "reminder_delete")
        .then(|| parse_reminder_day(text, now))
        .flatten();
    if let Some(named) = day {
        name_day(params, &named);
        params.insert("keys".into(), reminder_keys(&named.text).join(" "));
        params.insert("subject".into(), named.text);
        return;
    }
    let subject = match parse_reminder(text, now) {
        Some(request) => {
            params.insert("due".into(), request.due.to_string());
            if let Some(delay_s) = request.delay_s {
                params.insert("delay_s".into(), delay_s.to_string());
            }
            request.text
        }
        None => text
            .trim_matches([' ', ',', '.', ':', '!', '?'])
            .to_string(),
    };
    params.insert("keys".into(), reminder_keys(&subject).join(" "));
    params.insert("subject".into(), subject);
}

fn name_day(params: &mut HashMap<String, String>, named: &ReminderDay) {
    params.insert("day".into(), named.day.clone());
    if let Some(window) = named.window {
        params.insert("part".into(), window.part.name().into());
        params.insert("from".into(), window.from.to_string());
        params.insert("to".into(), window.to.to_string());
    }
}

/// "(wszystkie alarmy) i przypomnienia" names a second kind, not a subject.
fn after_second_kind(text: &str) -> Option<&str> {
    let mut words = text.trim_start().splitn(3, ' ');
    let (and, kind) = (words.next(), words.next().unwrap_or_default());
    let kind = kind.to_lowercase();
    let second_kind = matches!(and, Some("i" | "oraz" | "and"))
        && ["alarm", "budzik", "przypomnieni", "reminder"]
            .iter()
            .any(|k| kind.starts_with(k));
    second_kind.then(|| words.next().unwrap_or_default())
}

/// The wall clock in the system's time zone.
fn local_now() -> Option<LocalDateTime> {
    let seconds = SystemTime::now().duration_since(UNIX_EPOCH).ok()?.as_secs();
    let seconds = libc::time_t::try_from(seconds).ok()?;
    let mut tm = std::mem::MaybeUninit::<libc::tm>::uninit();
    // SAFETY: both pointers are valid for the call; `tm` is read only after success,
    // when localtime_r has filled it.
    let tm = unsafe {
        if libc::localtime_r(&seconds, tm.as_mut_ptr()).is_null() {
            return None;
        }
        tm.assume_init()
    };
    let field = |n: libc::c_int| u32::try_from(n).ok();
    LocalDateTime::new(
        i64::from(tm.tm_year) + 1900,
        field(tm.tm_mon + 1)?,
        field(tm.tm_mday)?,
        field(tm.tm_hour)?,
        field(tm.tm_min)?,
        field(tm.tm_sec)?.min(59), // a leap second
    )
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

/// Run the router loop: read `asr.final`, publish `nlu.intent` on a match. `clock`
/// gives the local time.
async fn run(
    asr_sock: PathBuf,
    nlu_sock: PathBuf,
    router: IntentRouter,
    clock: fn() -> Option<LocalDateTime>,
) -> anyhow::Result<()> {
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
            match route(&router, &language, &text, clock()) {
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
                    let mut miss = miss(language, text);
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
    let args = Args::parse();
    if args.match_one {
        let router = load_router(&args.intents.unwrap_or_else(default_intents_path))?;
        let request = std::io::read_to_string(std::io::stdin())?;
        let ts_ms = SystemTime::now().duration_since(UNIX_EPOCH)?.as_millis();
        println!(
            "{}",
            match_once(&router, &request, local_now(), u64::try_from(ts_ms)?)?
        );
        return Ok(());
    }
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env().unwrap_or_else(|_| "info".into()),
        )
        .init();
    let intents_path = args.intents.unwrap_or_else(default_intents_path);
    let router = load_router(&intents_path)?;
    run(
        runtime_dir().join("asr.sock"),
        runtime_dir().join("nlu.sock"),
        router,
        local_now,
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
  - name: add_reminder
    triggers:
      en: ['remind me (?P<text>.+)']
      pl: ['przypomnij mi (?P<text>.+)']
    action: tool_call
  - name: reminder_delete
    triggers:
      en: ['delete (the |(?P<all>all) )?(reminder|alarm)s?(?P<text>.*)']
      pl: ['usuń ((?P<all>wszystkie) )?(alarm|przypomnieni)\w*(?P<text>.*)']
    action: tool_call
"#;

    fn noon() -> Option<LocalDateTime> {
        "2026-12-24T14:05:20".parse().ok()
    }

    /// The params of a reminder command, without the captured `text`.
    fn reminder_params(language: &str, text: &str) -> Vec<(String, String)> {
        match route(&router(), language, text, noon()).expect("match") {
            Event::NluIntent { mut params, .. } => {
                params.remove("text").expect("text");
                let mut params: Vec<_> = params.into_iter().collect();
                params.sort();
                params
            }
            other => panic!("wrong event: {other:?}"),
        }
    }

    #[track_caller]
    fn check(language: &str, text: &str, expected: &[(&str, &str)]) {
        let got = reminder_params(language, text);
        let got: Vec<_> = got.iter().map(|(k, v)| (k.as_str(), v.as_str())).collect();
        assert_eq!(got, expected, "{text}");
    }

    #[test]
    fn a_reminder_carries_its_time_and_subject() {
        check(
            "pl",
            "przypomnij mi o siódmej o zielonej herbacie",
            &[
                ("due", "2026-12-25T07:00:00"),
                ("keys", "zielon herbac"),
                ("subject", "o zielonej herbacie"),
            ],
        );
        check(
            "en",
            "remind me in ten minutes about the pills",
            &[
                ("delay_s", "600"),
                ("due", "2026-12-24T14:15:20"),
                ("keys", "pill"),
                ("subject", "about the pills"),
            ],
        );
        // No time: she has to ask for it.
        check(
            "pl",
            "przypomnij mi o lekach.",
            &[("keys", "lek"), ("subject", "o lekach")],
        );
    }

    #[test]
    fn cancelling_carries_what_was_named() {
        check(
            "pl",
            "usuń przypomnienie o herbacie",
            &[("keys", "herbac"), ("subject", "o herbacie")],
        );
        check(
            "pl",
            "usuń alarm jutro o ósmej",
            &[
                ("due", "2026-12-25T08:00:00"),
                ("keys", ""),
                ("subject", ""),
            ],
        );
        check("pl", "usuń alarm", &[("keys", ""), ("subject", "")]);
        check(
            "pl",
            "usuń wszystkie alarmy i przypomnienia",
            &[("all", "wszystkie"), ("keys", ""), ("subject", "")],
        );
        check(
            "en",
            "delete all alarms and reminders about tea",
            &[("all", "all"), ("keys", "tea"), ("subject", "about tea")],
        );
    }

    #[test]
    fn a_day_without_an_hour_is_for_cancelling() {
        check(
            "pl",
            "usuń przypomnienie na 31 grudnia",
            &[("day", "2026-12-31"), ("keys", ""), ("subject", "")],
        );
        check(
            "pl",
            "usuń wszystkie przypomnienia na jutro o lekach",
            &[
                ("all", "wszystkie"),
                ("day", "2026-12-25"),
                ("keys", "lek"),
                ("subject", "o lekach"),
            ],
        );
        check(
            "en",
            "delete the alarm on Friday",
            &[("day", "2026-12-25"), ("keys", ""), ("subject", "")],
        );
        // Not for adding: she asks for the hour.
        check(
            "pl",
            "przypomnij mi jutro o lekach",
            &[("keys", "jutr lek"), ("subject", "jutro o lekach")],
        );
    }

    #[test]
    fn a_part_of_a_day_is_for_cancelling() {
        check(
            "pl",
            "usuń przypomnienie o lekach na jutro rano",
            &[
                ("day", "2026-12-25"),
                ("from", "2026-12-25T05:00:00"),
                ("keys", "lek"),
                ("part", "morning"),
                ("subject", "o lekach"),
                ("to", "2026-12-25T12:00:00"),
            ],
        );
        check(
            "en",
            "delete all reminders for tonight",
            &[
                ("all", "all"),
                ("day", "2026-12-24"),
                ("from", "2026-12-24T18:00:00"),
                ("keys", ""),
                ("part", "tonight"),
                ("subject", ""),
                ("to", "2026-12-25T05:00:00"),
            ],
        );
    }

    #[test]
    fn a_part_of_a_day_sets_its_usual_hour() {
        check(
            "pl",
            "przypomnij mi jutro rano o lekach",
            &[
                ("due", "2026-12-25T08:00:00"),
                ("keys", "lek"),
                ("subject", "o lekach"),
            ],
        );
        check(
            "en",
            "remind me tonight about the tea",
            &[
                ("due", "2026-12-24T20:00:00"),
                ("keys", "tea"),
                ("subject", "about the tea"),
            ],
        );
        // Today's morning is over: she asks for the hour.
        check(
            "pl",
            "przypomnij mi dziś rano o lekach",
            &[("keys", "dzi ran lek"), ("subject", "dziś rano o lekach")],
        );
    }

    #[test]
    fn a_list_may_be_of_one_day() {
        let day = |text: &str| {
            let mut params = HashMap::new();
            enrich("list_reminders", &mut params, text, noon().unwrap());
            (params.remove("day"), params.len())
        };
        assert_eq!(
            day("jakie mam przypomnienia na jutro"),
            (Some("2026-12-25".into()), 0)
        );
        assert_eq!(
            day("what reminders do I have on Friday"),
            (Some("2026-12-25".into()), 0)
        );
        assert_eq!(day("jakie mam przypomnienia"), (None, 0));
        let mut params = HashMap::new();
        let now = noon().unwrap();
        enrich("list_reminders", &mut params, "co mam na dziś w nocy", now);
        let expected = [
            ("day", "2026-12-24"),
            ("part", "night"),
            ("from", "2026-12-24T22:00:00"),
            ("to", "2026-12-25T05:00:00"),
        ];
        assert_eq!(params, expected.map(|(k, v)| (k.into(), v.into())).into());
    }

    #[test]
    fn a_second_kind_drops_the_first() {
        let kind = |text: &str| {
            let mut params: HashMap<String, String> =
                [("all", "wszystkie"), ("kind", "alarm"), ("text", text)]
                    .map(|(k, v)| (k.to_string(), v.to_string()))
                    .into();
            enrich("reminder_delete", &mut params, "", noon().unwrap());
            params.remove("kind")
        };
        assert_eq!(kind(""), Some("alarm".into()));
        assert_eq!(kind(" o ósmej"), Some("alarm".into()));
        assert_eq!(kind(" i przypomnienia"), None);
        assert_eq!(kind(" and reminders about tea"), None);
    }

    #[test]
    fn other_intents_and_a_missing_clock_add_nothing() {
        for (text, now) in [
            ("ustaw głośność na 30", noon()),
            ("przypomnij mi o siódmej o lekach", None),
        ] {
            match route(&router(), "pl", text, now).expect("match") {
                Event::NluIntent { params, .. } => assert_eq!(params.len(), 1, "{text}"),
                other => panic!("wrong event: {other:?}"),
            }
        }
    }

    #[test]
    fn a_typed_sentence_is_matched_like_a_spoken_one() {
        let ask = |request: &str| -> serde_json::Value {
            let line = match_once(&router(), request, noon(), 7).expect("answer");
            assert!(!line.contains('\n'));
            serde_json::from_str(&line).expect("json")
        };
        let hit = ask(r#"{"language": "pl", "text": "przypomnij mi o siódmej o lekach"}"#);
        assert_eq!(hit["topic"], "nlu.intent");
        assert_eq!(hit["data"]["intent"], "add_reminder");
        assert_eq!(hit["data"]["params"]["due"], "2026-12-25T07:00:00");
        assert_eq!(hit["data"]["params"]["subject"], "o lekach");
        assert!(hit["data"].get("request_id").is_none());
        let miss = ask(r#"{"language": "en", "text": "tell me a story\nplease"}"#);
        assert_eq!(miss["topic"], "nlu.miss");
        assert_eq!(miss["data"]["transcript"], "tell me a story\nplease");
        assert_eq!(miss["data"]["language"], "en");
        assert!(match_once(&router(), "not json", noon(), 7).is_err());
    }

    #[test]
    fn the_system_clock_is_readable() {
        assert!(local_now().is_some());
    }

    fn router() -> IntentRouter {
        IntentRouter::from_yaml(TEST_INTENTS).expect("test intents parse")
    }

    #[test]
    fn routes_en_intent() {
        let r = router();
        let ev = route(&r, "en", "what time is it", noon()).expect("EN match");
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
        let ev = route(&r, "pl", "ustaw głośność na 30", noon()).expect("PL match");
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
        assert!(route(&r, "en", "tell me a story about dragons", noon()).is_none());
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
        tokio::spawn(async move { run(asr_c, nlu_c, r, noon).await.unwrap() });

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

        // A reminder → its time and subject, relative to the injected clock.
        asr_pub
            .publish(EventEnvelope::new(
                "blazend-asr",
                250,
                Event::AsrFinal {
                    language: "pl".into(),
                    text: "przypomnij mi jutro wieczorem o ósmej o lekach".into(),
                    confidence: 0.9,
                    speaker_sim: None,
                    speaker_owner: None,
                },
            ))
            .await
            .unwrap();

        let env = tokio::time::timeout(Duration::from_secs(3), nlu_sub.next())
            .await
            .expect("reminder nlu.intent timed out")
            .unwrap()
            .unwrap();
        match env.event {
            Event::NluIntent { intent, params, .. } => {
                assert_eq!(intent, "add_reminder");
                assert_eq!(params["due"], "2026-12-25T20:00:00");
                assert_eq!(params["subject"], "o lekach");
                assert_eq!(params["keys"], "lek");
                assert!(!params.contains_key("delay_s"));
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
        // Another day than today, with and without a place; rain stays rain.
        for (text, language, name, when, place) in [
            (
                "jaka będzie pogoda jutro",
                "pl",
                "weather_query",
                "jutro",
                None,
            ),
            (
                "Jaka pogoda jutro w Gdańsku?",
                "pl",
                "weather_query",
                "jutro",
                Some("Gdańsku"),
            ),
            (
                "pogoda w Gdańsku jutro",
                "pl",
                "weather_query",
                "jutro",
                Some("Gdańsku"),
            ),
            (
                "czy będzie jutro mróz",
                "pl",
                "weather_query",
                "jutro",
                None,
            ),
            (
                "weather in London the day after tomorrow",
                "en",
                "weather_query",
                "the day after tomorrow",
                Some("London"),
            ),
            (
                "how cold will it be tomorrow",
                "en",
                "weather_query",
                "tomorrow",
                None,
            ),
            (
                "czy jutro będzie padać",
                "pl",
                "rain_forecast",
                "jutro",
                None,
            ),
            // A weekday, alone and with a city in either order.
            (
                "Czy w sobotę będzie padać?",
                "pl",
                "rain_forecast",
                "sobotę",
                None,
            ),
            (
                "czy w sobotę w Gdańsku będzie padać",
                "pl",
                "rain_forecast",
                "sobotę",
                Some("Gdańsku"),
            ),
            (
                "czy będzie padać w Gdańsku w niedzielę",
                "pl",
                "rain_forecast",
                "niedzielę",
                Some("Gdańsku"),
            ),
            (
                "Jaka będzie pogoda w sobotę w Gdańsku?",
                "pl",
                "weather_query",
                "sobotę",
                Some("Gdańsku"),
            ),
            ("prognoza na środę", "pl", "weather_query", "środę", None),
            (
                "will it rain in Gdansk on Friday",
                "en",
                "rain_forecast",
                "Friday",
                Some("Gdansk"),
            ),
            (
                "weather in London on Sunday",
                "en",
                "weather_query",
                "Sunday",
                Some("London"),
            ),
        ] {
            let m = router.match_intent(text, language).expect(text);
            assert_eq!(m.name, name, "{text}");
            assert_eq!(
                m.params.get("when").map(String::as_str),
                Some(when),
                "{text}"
            );
            assert_eq!(m.params.get("place").map(String::as_str), place, "{text}");
        }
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
        assert!(cancel("usuń wszystkie moje przypomnienia", "pl").1);
        assert!(!cancel("skasuj moje alarmy", "pl").1);
        assert!(cancel("delete all my reminders", "en").1);

        // … but a reminder to cancel something cancels nothing.
        for (text, language) in [
            ("przypomnij mi o ósmej odwołaj alarm", "pl"),
            ("przypomnij, skasuj moje alarmy o ósmej", "pl"),
            ("remind me at eight to delete my reminders", "en"),
        ] {
            let m = router.match_intent(text, language).expect("reminder");
            assert_eq!(m.name, "add_reminder", "{text}");
        }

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
            ("obudź mnie jutro rano", "pl", "2026-12-25T08:00:00", ""),
            (
                "ustaw budzik na jutro rano",
                "pl",
                "2026-12-25T08:00:00",
                "",
            ),
            (
                "przypomnij mi wieczorem o herbacie",
                "pl",
                "2026-12-24T19:00:00",
                "o herbacie",
            ),
            (
                "wake me up tomorrow morning",
                "en",
                "2026-12-25T08:00:00",
                "",
            ),
            (
                "przypomnij mi 31 grudnia o dziewiątej o lekach",
                "pl",
                "2026-12-31T09:00:00",
                "o lekach",
            ),
            (
                "ustaw budzik na pierwszego stycznia na ósmą",
                "pl",
                "2027-01-01T08:00:00",
                "",
            ),
            (
                "przypomnij mi za tydzień w piątek o 9 o lekach",
                "pl",
                "2027-01-01T09:00:00",
                "o lekach",
            ),
            (
                "przypomnij mi w przyszłym tygodniu w piątek o 9 o lekach",
                "pl",
                "2027-01-01T09:00:00",
                "o lekach",
            ),
            (
                "przypomnij mi pierwszego o 9 zapłacić czynsz",
                "pl",
                "2027-01-01T09:00:00",
                "zapłacić czynsz",
            ),
            (
                "remind me next week on Friday at nine about the pills",
                "en",
                "2027-01-01T09:00:00",
                "about the pills",
            ),
            (
                "remind me on December 31st at nine about the pills",
                "en",
                "2026-12-31T09:00:00",
                "about the pills",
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
