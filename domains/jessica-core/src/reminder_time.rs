//! Spoken reminder times, Polish first, English as the counterpart.
//!
//! [`parse_reminder`] splits "za dziesięć minut o herbacie" or "tomorrow at half
//! past seven about the pills" into a due time and the remaining words. It knows
//! digits and words, never reads a clock and holds no time zones: the caller passes
//! its local time and resolves the answer in its own zone.
//!
//! An hour without "rano"/"wieczorem"/"am"/"pm" is taken on the 24-hour clock at its
//! next occurrence: at 14:05 both "o 8" and "o ósmej" mean 8:00 tomorrow.

use std::fmt;
use std::str::FromStr;
use std::sync::OnceLock;

use regex::Regex;
use serde::Serialize;

const DAY_S: i64 = 86_400;

/// A wall-clock time without a zone, to the second.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub struct LocalDateTime {
    /// Seconds since 1970-01-01T00:00:00 of the same wall clock.
    seconds: i64,
}

impl LocalDateTime {
    /// None when a field is out of range.
    pub fn new(
        year: i64,
        month: u32,
        day: u32,
        hour: u32,
        minute: u32,
        second: u32,
    ) -> Option<Self> {
        if !(1..=9999).contains(&year)
            || !(1..=12).contains(&month)
            || day == 0
            || hour > 23
            || minute > 59
            || second > 59
        {
            return None;
        }
        let days = days_from_civil(year, month, day);
        if civil_from_days(days) != (year, month, day) {
            return None; // 30 February
        }
        let clock = i64::from(hour * 3600 + minute * 60 + second);
        Some(Self {
            seconds: days * DAY_S + clock,
        })
    }

    fn plus_seconds(self, seconds: i64) -> Self {
        Self {
            seconds: self.seconds + seconds,
        }
    }

    /// `minute_of_day` on the date `days` later.
    fn at(self, days: i64, minute_of_day: i64) -> Self {
        Self {
            seconds: (self.seconds.div_euclid(DAY_S) + days) * DAY_S + minute_of_day * 60,
        }
    }
}

impl fmt::Display for LocalDateTime {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let (year, month, day) = civil_from_days(self.seconds.div_euclid(DAY_S));
        let s = self.seconds.rem_euclid(DAY_S);
        write!(
            f,
            "{year:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}",
            s / 3600,
            s / 60 % 60,
            s % 60
        )
    }
}

impl FromStr for LocalDateTime {
    type Err = ();

    /// `YYYY-MM-DDTHH:MM[:SS[.fraction]]`; the fraction is dropped.
    fn from_str(s: &str) -> Result<Self, ()> {
        static ISO: OnceLock<Regex> = OnceLock::new();
        let iso = ISO.get_or_init(|| {
            Regex::new(r"^([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2})(?::([0-9]{2})(?:\.[0-9]+)?)?$")
                .expect("valid regex")
        });
        let c = iso.captures(s).ok_or(())?;
        let field = |i: usize| c.get(i).map_or(0, |m| m.as_str().parse().unwrap_or(0));
        Self::new(
            i64::from(field(1)),
            field(2),
            field(3),
            field(4),
            field(5),
            field(6),
        )
        .ok_or(())
    }
}

impl Serialize for LocalDateTime {
    fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.collect_str(self)
    }
}

/// Days since 1970-01-01 in the proleptic Gregorian calendar.
fn days_from_civil(year: i64, month: u32, day: u32) -> i64 {
    // Years start in March, so the leap day is the last one.
    let y = if month <= 2 { year - 1 } else { year };
    let day_of_year = (153 * ((i64::from(month) + 9) % 12) + 2) / 5 + i64::from(day) - 1;
    y * 365 + y.div_euclid(4) - y.div_euclid(100) + y.div_euclid(400) + day_of_year - 719_468
}

fn civil_from_days(days: i64) -> (i64, u32, u32) {
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1_460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let day = doy - (153 * mp + 2) / 5 + 1;
    let month = if mp < 10 { mp + 3 } else { mp - 9 };
    let year = yoe + era * 400 + i64::from(month <= 2);
    (year, month as u32, day as u32)
}

/// What a spoken reminder asks for.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct ReminderRequest {
    /// Local wall-clock time.
    pub due: LocalDateTime,
    /// Set for "za 10 minut" and the like: elapsed seconds from now. It wins over
    /// [`due`](Self::due), which is an hour off when the clocks change in between.
    pub delay_s: Option<i64>,
    /// The words that are not the time; empty for a plain alarm.
    pub text: String,
}

/// None when no time is recognised, or when "today" was said and it has passed.
pub fn parse_reminder(utterance: &str, now: LocalDateTime) -> Option<ReminderRequest> {
    let words = Words::new(utterance);
    let body = words.lead();

    if let Some((from, (to, when))) = words.find(body, |i| words.relative(i)) {
        let (due, delay_s) = match when {
            Relative::Seconds(s) => (now.plus_seconds(s), Some(s)),
            Relative::Days { days, minutes } => {
                (now.plus_seconds(days * DAY_S + minutes * 60), None)
            }
        };
        return Some(ReminderRequest {
            due,
            delay_s,
            text: words.subject(body, &[(from, to)]),
        });
    }

    let (from, (to, clock)) = words.find(body, |i| words.clock(i))?;
    let day = words.find(body, |i| words.day(i));
    let minute = clock.minute_of_day();
    let due = match day {
        Some((_, (_, days))) if days > 0 => now.at(days, minute),
        // Midnight "today" is the one that is coming.
        Some(_) if clock.midnight => now.at(1, 0),
        _ if now.at(0, minute) > now => now.at(0, minute),
        Some(_) => return None, // "today at 8", said at noon
        None => now.at(1, minute),
    };
    let mut spans = vec![(from, to)];
    spans.extend(day.map(|(from, (to, _))| (from, to)));
    Some(ReminderRequest {
        due,
        delay_s: None,
        text: words.subject(body, &spans),
    })
}

enum Relative {
    Seconds(i64),
    Days { days: i64, minutes: i64 },
}

#[derive(Default)]
struct Clock {
    hour: i64,
    /// Minutes past the hour; negative in "za kwadrans ósma".
    offset: i64,
    midnight: bool,
}

impl Clock {
    fn minute_of_day(&self) -> i64 {
        (self.hour * 60 + self.offset).rem_euclid(24 * 60)
    }
}

/// Grammatical case of a Polish hour: "ósmej" or "ósma"/"ósmą".
#[derive(Clone, Copy, PartialEq)]
enum Case {
    Locative,
    Nominative,
}

struct Word {
    start: usize,
    end: usize,
    /// Lower case, without Polish diacritics.
    plain: String,
    /// Ends in "ę" or "ą".
    accusative: bool,
}

/// The utterance as words and numbers. Parsing functions take the index of a word
/// and return the index after what they recognised.
struct Words<'a> {
    source: &'a str,
    list: Vec<Word>,
}

impl<'a> Words<'a> {
    fn new(source: &'a str) -> Self {
        static WORD: OnceLock<Regex> = OnceLock::new();
        let word = WORD.get_or_init(|| {
            Regex::new(r"[0-9]+(?:[:.][0-9]+)?|\p{L}+(?:['’]\p{L}+)*").expect("valid regex")
        });
        let list = word
            .find_iter(source)
            .map(|m| {
                let lower = m.as_str().to_lowercase();
                Word {
                    start: m.start(),
                    end: m.end(),
                    accusative: lower.ends_with(['ę', 'ą']),
                    plain: lower.chars().map(without_diacritic).collect(),
                }
            })
            .collect();
        Self { source, list }
    }

    /// The word at `i`, or an empty string past the end.
    fn at(&self, i: usize) -> &str {
        self.list.get(i).map_or("", |w| &w.plain)
    }

    fn is(&self, i: usize, options: &[&str]) -> bool {
        options.contains(&self.at(i))
    }

    fn starts(&self, i: usize, prefixes: &[&str]) -> bool {
        prefixes.iter().any(|p| self.at(i).starts_with(p))
    }

    fn sequence(&self, i: usize, words: &[&str]) -> Option<usize> {
        let end = i + words.len();
        (i..end)
            .zip(words)
            .all(|(j, w)| self.at(j) == *w)
            .then_some(end)
    }

    fn any_sequence(&self, i: usize, options: &[&[&str]]) -> Option<usize> {
        options.iter().find_map(|words| self.sequence(i, words))
    }

    /// What stands between the words `i - 1` and `i`.
    fn gap(&self, i: usize) -> &str {
        match (
            i.checked_sub(1).and_then(|p| self.list.get(p)),
            self.list.get(i),
        ) {
            (Some(before), Some(word)) => &self.source[before.end..word.start],
            _ => "",
        }
    }

    fn find<T>(&self, from: usize, parse: impl Fn(usize) -> Option<T>) -> Option<(usize, T)> {
        (from..self.list.len()).find_map(|i| Some((i, parse(i)?)))
    }

    /// Skip the command verb.
    fn lead(&self) -> usize {
        self.any_sequence(
            0,
            &[
                &["przypomnij", "mi"],
                &["przypomnij"],
                &["obudz", "mnie"],
                &["remind", "me"],
                &["wake", "me", "up"],
                &["wake", "me"],
            ],
        )
        .unwrap_or(0)
    }

    /// The words from `body` on without `spans`, tidied up.
    fn subject(&self, body: usize, spans: &[(usize, usize)]) -> String {
        static CONNECTIVE: OnceLock<Regex> = OnceLock::new();
        let connective = CONNECTIVE.get_or_init(|| {
            Regex::new(r"(?i)^(?:[żz]eby|[żz]e|[żz]ebym|abym|to|that)\s+").expect("valid regex")
        });
        let mut rest = String::new();
        let mut from = if body == 0 {
            0
        } else {
            self.list[body - 1].end
        };
        let mut spans = spans.to_vec();
        spans.sort_unstable();
        for (first, after) in spans {
            rest.push_str(&self.source[from..self.list[first].start]);
            rest.push(' ');
            from = self.list[after - 1].end;
        }
        rest.push_str(&self.source[from..]);
        let rest = rest.split_whitespace().collect::<Vec<_>>().join(" ");
        let rest = rest.trim_matches([' ', ',', '.', ':', '!', '?']);
        connective.replace(rest, "").into_owned()
    }

    // -- Relative times ------------------------------------------------------

    /// "za 10 minut", "za dwie godziny i kwadrans", "in an hour".
    fn relative(&self, i: usize) -> Option<(usize, Relative)> {
        // "za kwadrans ósma" is a clock time.
        if !self.is(i, &["za", "in"]) || self.to_the_hour(i).is_some() {
            return None;
        }
        let i = i + 1;
        let fixed = [
            (
                30,
                self.any_sequence(i, &[&["pol", "godziny"], &["half", "an", "hour"]]),
            ),
            (90, self.sequence(i, &["poltorej", "godziny"])),
            (15, self.sequence(i, &["kwadrans"])),
        ];
        if let Some((minutes, end)) = fixed.iter().find_map(|(m, end)| Some((*m, (*end)?))) {
            let (end, extra) = self.extra_minutes(end, false);
            return Some((end, Relative::Seconds((minutes + extra) * 60)));
        }

        let (unit, n) = match self.number(i) {
            Some((end, n)) => (end, n),
            None if self.is(i, &["a", "an"]) => (i + 1, 1),
            None => (i, 1),
        };
        // "za dwie i pół godziny"
        if let Some(end) = self.any_sequence(
            unit,
            &[&["i", "pol", "godziny"], &["and", "a", "half", "hours"]],
        ) {
            return (unit > i).then_some((end, Relative::Seconds(n * 3600 + 1800)));
        }
        let hours = self.starts(unit, &["godzin", "hour"]);
        let (end, extra) = self.extra_minutes(unit + 1, hours);
        let when = if self.starts(unit, &["sekund", "second"]) {
            Relative::Seconds(n + extra * 60)
        } else if self.is_minutes(unit) {
            Relative::Seconds((n + extra) * 60)
        } else if hours {
            Relative::Seconds((n * 60 + extra) * 60)
        } else if self.is(unit, &["dni", "dzien"]) || self.starts(unit, &["day"]) {
            Relative::Days {
                days: n,
                minutes: extra,
            }
        } else {
            return None;
        };
        Some((end, when))
    }

    /// "i 15 minut"; after hours also "i pół", "i kwadrans", "and a half".
    fn extra_minutes(&self, i: usize, after_hours: bool) -> (usize, i64) {
        if !self.is(i, &["i", "and"]) {
            return (i, 0);
        }
        if after_hours {
            if let Some(end) = self.any_sequence(i + 1, &[&["pol"], &["a", "half"]]) {
                return (end, 30);
            }
            if let Some(end) = self.any_sequence(i + 1, &[&["kwadrans"], &["a", "quarter"]]) {
                return (end, 15);
            }
        }
        match self.number(i + 1) {
            Some((end, n)) if self.is_minutes(end) => (end + 1, n),
            _ => (i, 0),
        }
    }

    fn is_minutes(&self, i: usize) -> bool {
        self.starts(i, &["minut"]) || self.is(i, &["min"])
    }

    // -- Clock times ---------------------------------------------------------

    fn clock(&self, i: usize) -> Option<(usize, Clock)> {
        self.noon_or_midnight(i)
            .or_else(|| self.to_the_hour(i))
            .or_else(|| self.around_the_hour(i))
            .or_else(|| self.plain_hour(i))
    }

    fn noon_or_midnight(&self, i: usize) -> Option<(usize, Clock)> {
        if let Some(end) =
            self.any_sequence(i, &[&["w", "poludnie"], &["at", "noon"], &["for", "noon"]])
        {
            return Some((
                end,
                Clock {
                    hour: 12,
                    ..Clock::default()
                },
            ));
        }
        let end = self.any_sequence(
            i,
            &[&["o", "polnocy"], &["at", "midnight"], &["for", "midnight"]],
        )?;
        Some((
            end,
            Clock {
                midnight: true,
                ..Clock::default()
            },
        ))
    }

    /// "za kwadrans ósma", "za dziesięć minut ósma".
    fn to_the_hour(&self, i: usize) -> Option<(usize, Clock)> {
        if self.at(i) != "za" {
            return None;
        }
        let (mut end, minutes) = self.quarter_or_minutes(i + 1)?;
        if self.is_minutes(end) {
            end += 1;
        }
        let (end, hour) = self.polish_hour(end, Case::Nominative)?;
        let found = self.with_half_of_day(end, hour, -minutes)?;
        // "za 10 minut druga dawka" is ten minutes from now.
        let next = self.at(found.0);
        let ends = found.0 > end
            || next.is_empty()
            || !self.gap(end).trim().is_empty()
            || ["o", "ze", "zeby", "i"].contains(&next)
            || (next.len() > 3 && next.ends_with('c'))
            || self.day(end).is_some();
        ends.then_some(found)
    }

    /// "wpół do ósmej", "kwadrans po siódmej", "half past seven", "a quarter to 8".
    fn around_the_hour(&self, i: usize) -> Option<(usize, Clock)> {
        let prefixed = self.is(i, &["o", "na", "at", "for"]);
        let i = if prefixed { i + 1 } else { i };

        if self.is(i, &["wpol"]) || (prefixed && self.at(i) == "pol") {
            let hour = self.sequence(i + 1, &["do"])?;
            let (end, hour) = self
                .polish_hour(hour, Case::Locative)
                .or_else(|| self.digit_hour(hour))?;
            return self.with_half_of_day(end, hour, -30);
        }
        if let Some(hour) = self.sequence(i, &["half", "past"]) {
            let (end, hour) = self.english_hour(hour)?;
            return self.with_half_of_day(end, hour, 30);
        }

        let article = usize::from(self.at(i) == "a");
        let (mut end, minutes) = self.quarter_or_minutes(i + article)?;
        let quarter = self.is(i + article, &["kwadrans", "quarter"]);
        if self.is_minutes(end) {
            end += 1;
        }
        let (sign, polish) = match self.at(end) {
            "po" => (1, Some(Case::Locative)),
            "przed" => (-1, Some(Case::Nominative)),
            // "give ten to two people" is not a time; "at ten to two" is.
            "past" | "after" if quarter || prefixed => (1, None),
            "to" | "till" if quarter || prefixed => (-1, None),
            _ => return None,
        };
        let (end, hour) = match polish {
            Some(case) => self
                .polish_hour(end + 1, case)
                .or_else(|| self.digit_hour(end + 1).filter(|_| quarter))?,
            None => self.english_hour(end + 1)?,
        };
        self.with_half_of_day(end, hour, sign * minutes)
    }

    /// "o 17:30", "na siódmą", "o siódmej trzydzieści", "at seven thirty pm".
    fn plain_hour(&self, i: usize) -> Option<(usize, Clock)> {
        if !self.is(i, &["o", "na", "at", "for"]) {
            return None;
        }
        let named = self.is(i + 1, &["godzine", "godzinie"]);
        let i_hour = i + 1 + usize::from(named);
        if let Some((end, hour, minute)) = self.digits(i_hour) {
            let end = end + usize::from(self.at(end) == "o'clock");
            return self.with_half_of_day(end, hour, minute);
        }

        let (after_hour, hour) = match self.at(i) {
            "o" => self.polish_hour(i_hour, Case::Locative)?,
            "na" => self.polish_hour(i_hour, Case::Nominative)?,
            _ => self.number(i_hour)?,
        };
        let (end, minute) = self.minutes(after_hour).unwrap_or((after_hour, 0));
        let end = end + usize::from(self.at(end) == "o'clock");
        let found = self.with_half_of_day(end, hour, minute)?;
        let bare = found.0 == after_hour && !named;
        (!bare || self.can_follow_hour(self.at(i), after_hour)).then_some(found)
    }

    /// False when the "hour" belongs to the next word: "o pierwszej pomocy", "na
    /// drugą stronę", "for two people". When in doubt no time is found, and she asks.
    fn can_follow_hour(&self, preposition: &str, i: usize) -> bool {
        let next = self.at(i);
        if next.is_empty() || !self.gap(i).trim().is_empty() || self.day(i).is_some() {
            return true;
        }
        match preposition {
            // A locative follows ("o trzeciej dawce"); "leki" and "tabletki" cannot be one.
            "o" => {
                const FREE: [&str; 9] = [
                    "ze", "zeby", "zebysmy", "mi", "i", "by", "aby", "nie", "prosze",
                ];
                FREE.contains(&next)
                    || self.number(i).is_some()
                    || next.ends_with("ki")
                    || next.ends_with("gi")
                    || !next.ends_with(['e', 'i', 'y'])
            }
            "na" => !self.list[i].accusative,
            "at" => !["point", "time", "of", "stage"].contains(&next),
            _ => ["to", "that", "about", "at", "on", "in", "and", "please"].contains(&next),
        }
    }

    /// Finish a clock time with "rano", "wieczorem", "po południu", "am", "in the evening".
    fn with_half_of_day(&self, i: usize, hour: i64, offset: i64) -> Option<(usize, Clock)> {
        let morning = self
            .any_sequence(i, &[&["rano"], &["am"], &["in", "the", "morning"]])
            .or_else(|| self.dotted(i, "a"));
        let afternoon = self
            .any_sequence(
                i,
                &[
                    &["wieczorem"],
                    &["po", "poludniu"],
                    &["pm"],
                    &["in", "the", "evening"],
                    &["in", "the", "afternoon"],
                ],
            )
            .or_else(|| self.dotted(i, "p"));
        let hour = match hour {
            h if afternoon.is_some() && h < 12 => h + 12,
            12 if morning.is_some() => 0,
            h => h,
        };
        let clock = Clock {
            hour,
            offset,
            midnight: false,
        };
        (hour <= 23 && offset < 60).then_some((morning.or(afternoon).unwrap_or(i), clock))
    }

    /// "a.m." and "p.m."
    fn dotted(&self, i: usize, letter: &str) -> Option<usize> {
        self.sequence(i, &[letter, "m"])
            .filter(|_| self.gap(i + 1) == ".")
    }

    /// "17", "17:30", "8.15"; not a part of a longer number.
    fn digits(&self, i: usize) -> Option<(usize, i64, i64)> {
        let word = self.list.get(i)?;
        let mut tail = self.source[word.end..].chars();
        let next = tail.next();
        if matches!(next, Some(':' | '.')) && tail.next().is_some_and(|c| c.is_ascii_digit()) {
            return None;
        }
        let (hour, minute) = word
            .plain
            .split_once([':', '.'])
            .unwrap_or((&word.plain, "00"));
        if hour.len() > 2 || minute.len() != 2 {
            return None;
        }
        Some((i + 1, hour.parse().ok()?, minute.parse().ok()?))
    }

    fn digit_hour(&self, i: usize) -> Option<(usize, i64)> {
        let (end, hour, _) = self.digits(i).filter(|_| self.at(i).len() <= 2)?;
        Some((end, hour))
    }

    fn english_hour(&self, i: usize) -> Option<(usize, i64)> {
        self.digit_hour(i).or_else(|| self.number(i))
    }

    /// Minutes after an hour in words: "trzydzieści", "zero pięć", "oh five", "15".
    /// One to nine need the zero, or "o ósmej dwie tabletki" would be 8:02.
    fn minutes(&self, i: usize) -> Option<(usize, i64)> {
        if self.is(i, &["zero", "oh"]) {
            if self.at(i + 1) == "zero" {
                return Some((i + 2, 0));
            }
            return self.number(i + 1).filter(|(_, n)| *n < 10);
        }
        let (end, n) = self.number(i).filter(|(_, n)| (10..60).contains(n))?;
        // "o ósmej dziesięć tabletek", "o ósmej 20 kropli"
        let counted = self.gap(end).trim().is_empty()
            && (self.at(end).ends_with("ek")
                || self.at(end).ends_with("ow")
                || self.at(end) == "kropli");
        (!counted).then_some((end, n))
    }

    fn quarter_or_minutes(&self, i: usize) -> Option<(usize, i64)> {
        if self.is(i, &["kwadrans", "quarter"]) {
            return Some((i + 1, 15));
        }
        self.number(i).filter(|(_, n)| (1..60).contains(n))
    }

    /// 0, 1, 2 days ahead.
    fn day(&self, i: usize) -> Option<(usize, i64)> {
        match self.at(i) {
            "pojutrze" => Some((i + 1, 2)),
            "jutro" | "tomorrow" => Some((i + 1, 1)),
            "dzisiaj" | "dzis" | "today" => Some((i + 1, 0)),
            _ => Some((self.sequence(i, &["the", "day", "after", "tomorrow"])?, 2)),
        }
    }

    // -- Numbers -------------------------------------------------------------

    /// A cardinal number: up to four digits, or words up to 199.
    fn number(&self, i: usize) -> Option<(usize, i64)> {
        let word = self.at(i);
        if word.starts_with(|c: char| c.is_ascii_digit()) {
            return (word.len() <= 4)
                .then(|| word.parse().ok())?
                .map(|n| (i + 1, n));
        }
        if word == "sto" {
            return Some(
                self.below_hundred(i + 1)
                    .map_or((i + 1, 100), |(end, n)| (end, 100 + n)),
            );
        }
        self.below_hundred(i)
    }

    fn below_hundred(&self, i: usize) -> Option<(usize, i64)> {
        const TENS: [(&str, &str); 8] = [
            ("dwadziescia", "twenty"),
            ("trzydziesci", "thirty"),
            ("czterdziesci", "forty"),
            ("piecdziesiat", "fifty"),
            ("szescdziesiat", "sixty"),
            ("siedemdziesiat", "seventy"),
            ("osiemdziesiat", "eighty"),
            ("dziewiecdziesiat", "ninety"),
        ];
        const SMALL: [&[&str]; 19] = [
            &["jeden", "jedna", "one"],
            &["dwa", "dwie", "two"],
            &["trzy", "three"],
            &["cztery", "four"],
            &["piec", "five"],
            &["szesc", "six"],
            &["siedem", "seven"],
            &["osiem", "eight"],
            &["dziewiec", "nine"],
            &["dziesiec", "ten"],
            &["jedenascie", "eleven"],
            &["dwanascie", "twelve"],
            &["trzynascie", "thirteen"],
            &["czternascie", "fourteen"],
            &["pietnascie", "fifteen"],
            &["szesnascie", "sixteen"],
            &["siedemnascie", "seventeen"],
            &["osiemnascie", "eighteen"],
            &["dziewietnascie", "nineteen"],
        ];
        let word = self.at(i);
        let small = |i: usize| {
            SMALL
                .iter()
                .position(|names| self.is(i, names))
                .map(|p| p as i64 + 1)
        };
        if let Some(tens) = TENS.iter().position(|(pl, en)| word == *pl || word == *en) {
            let tens = (tens as i64 + 2) * 10;
            return Some(match small(i + 1).filter(|n| *n < 10) {
                Some(units) => (i + 2, tens + units),
                None => (i + 1, tens),
            });
        }
        small(i).map(|n| (i + 1, n))
    }

    /// An hour as an ordinal: "siódmej", "dwudziestą pierwszą".
    fn polish_hour(&self, i: usize, case: Case) -> Option<(usize, i64)> {
        const STEMS: [&str; 21] = [
            "zerow",
            "pierwsz",
            "drug",
            "trzeci",
            "czwart",
            "piat",
            "szost",
            "siodm",
            "osm",
            "dziewiat",
            "dziesiat",
            "jedenast",
            "dwunast",
            "trzynast",
            "czternast",
            "pietnast",
            "szesnast",
            "siedemnast",
            "osiemnast",
            "dziewietnast",
            "dwudziest",
        ];
        let ordinal = |i: usize| {
            let stem = match case {
                Case::Locative => self.at(i).strip_suffix("ej")?,
                Case::Nominative => self.at(i).strip_suffix('a')?,
            };
            let stem = if stem == "drugi" { "drug" } else { stem };
            STEMS.iter().position(|s| *s == stem).map(|n| n as i64)
        };
        match (ordinal(i)?, ordinal(i + 1)) {
            // Up to 29, so that "dwudziestej piątej" is refused and not read as 20:00.
            (20, Some(units)) if (1..10).contains(&units) => Some((i + 2, 20 + units)),
            (hour, _) => Some((i + 1, hour)),
        }
    }
}

fn without_diacritic(c: char) -> char {
    match c {
        'ą' => 'a',
        'ć' => 'c',
        'ę' => 'e',
        'ł' => 'l',
        'ń' => 'n',
        'ó' => 'o',
        'ś' => 's',
        'ź' | 'ż' => 'z',
        '’' => '\'',
        c => c,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const NOW: &str = "2026-12-24T14:05:20";

    fn parse(utterance: &str) -> Option<ReminderRequest> {
        parse_reminder(utterance, NOW.parse().unwrap())
    }

    #[track_caller]
    fn check(utterance: &str, due: &str, text: &str) {
        let got = parse(utterance).map(|r| (r.due.to_string(), r.text));
        assert_eq!(
            got,
            Some((due.to_string(), text.to_string())),
            "{utterance}"
        );
    }

    /// A plain alarm at `time` on the 24th (after 14:05) or the 25th.
    #[track_caller]
    fn check_clock(utterance: &str, time: &str) {
        let day = if time > "14:05" { "24" } else { "25" };
        check(utterance, &format!("2026-12-{day}T{time}:00"), "");
    }

    // -- The cases of the Kotlin ReminderPhraseTest ----------------------------

    #[test]
    fn relative_times_in_digits() {
        check(
            "za 10 minut o herbacie",
            "2026-12-24T14:15:20",
            "o herbacie",
        );
        check("za minutę o herbacie", "2026-12-24T14:06:20", "o herbacie");
        check("za 30 sekund", "2026-12-24T14:05:50", "");
        check(
            "za godzinę żeby wyłączyć piekarnik",
            "2026-12-24T15:05:20",
            "wyłączyć piekarnik",
        );
        check(
            "za 2 godziny i 15 minut o praniu",
            "2026-12-24T16:20:20",
            "o praniu",
        );
        check(
            "za pół godziny o obiedzie",
            "2026-12-24T14:35:20",
            "o obiedzie",
        );
        check(
            "za półtorej godziny o obiedzie",
            "2026-12-24T15:35:20",
            "o obiedzie",
        );
        check(
            "za kwadrans o obiedzie",
            "2026-12-24T14:20:20",
            "o obiedzie",
        );
        check(
            "za 3 dni o urodzinach",
            "2026-12-27T14:05:20",
            "o urodzinach",
        );
        check(
            "in 10 minutes about the tea",
            "2026-12-24T14:15:20",
            "about the tea",
        );
        check("in an hour to call mom", "2026-12-24T15:05:20", "call mom");
    }

    #[test]
    fn clock_times_in_digits() {
        check("o 17:30 o spotkaniu", "2026-12-24T17:30:00", "o spotkaniu");
        check("o spotkaniu o 17:30", "2026-12-24T17:30:00", "o spotkaniu");
        check(
            "o godzinie 17 że mam zadzwonić",
            "2026-12-24T17:00:00",
            "mam zadzwonić",
        );
        check("jutro o 8 o lekach", "2026-12-25T08:00:00", "o lekach");
        check("o lekach jutro o 8 rano", "2026-12-25T08:00:00", "o lekach");
        check(
            "pojutrze o 8:15 o lekarzu",
            "2026-12-26T08:15:00",
            "o lekarzu",
        );
        check(
            "dziś o 8 wieczorem o lekach",
            "2026-12-24T20:00:00",
            "o lekach",
        );
        check("at 5 pm to call mom", "2026-12-24T17:00:00", "call mom");
        check(
            "tomorrow at 8 about the pills",
            "2026-12-25T08:00:00",
            "about the pills",
        );
    }

    #[test]
    fn a_passed_hour_means_tomorrow_unless_today_was_said() {
        check("o 8 o lekach", "2026-12-25T08:00:00", "o lekach");
        check("o ósmej o lekach", "2026-12-25T08:00:00", "o lekach");
        assert_eq!(parse("dziś o 8 o lekach"), None);
        assert_eq!(parse("dziś o ósmej o lekach"), None);
    }

    #[test]
    fn alarms_have_no_text() {
        check("na 7", "2026-12-25T07:00:00", "");
        check("obudź mnie o 6:45", "2026-12-25T06:45:00", "");
        check("wake me up at 7", "2026-12-25T07:00:00", "");
    }

    #[test]
    fn no_recognisable_time() {
        // "o siódmej o lekach" was here in Kotlin; words are understood now.
        for text in [
            "",
            "o herbacie",
            "jutro o lekach",
            "o 25",
            "o 12:75",
            "o 12:7",
            "o 2026 roku",
            "o 17:30:15",
        ] {
            assert_eq!(parse(text), None, "{text}");
        }
    }

    // -- Words -----------------------------------------------------------------

    #[test]
    fn polish_hours_in_words() {
        check("o siódmej o lekach", "2026-12-25T07:00:00", "o lekach");
        check("o lekach o ósmej", "2026-12-25T08:00:00", "o lekach");
        check(
            "jutro o siódmej trzydzieści o lekach",
            "2026-12-25T07:30:00",
            "o lekach",
        );
        check(
            "pojutrze o dwunastej, żeby zadzwonić",
            "2026-12-26T12:00:00",
            "zadzwonić",
        );
        check("O Siódmej wziąć leki.", "2026-12-25T07:00:00", "wziąć leki");
        check("o siódmej leki", "2026-12-25T07:00:00", "leki");
        check("obudź mnie jutro o szóstej", "2026-12-25T06:00:00", "");
        check_clock("o siódmej", "07:00");
        check_clock("o siodmej trzydziesci", "07:30");
        check_clock("o siódmej zero pięć", "07:05");
        check_clock("o ósmej zero zero", "08:00");
        check_clock("o siódmej 45", "07:45");
        check_clock("na szóstą", "06:00");
        check_clock("na szóstą trzydzieści", "06:30");
        check_clock("na godzinę szóstą", "06:00");
        check_clock("o godzinie drugiej", "02:00");
        check_clock("o trzeciej", "03:00");
        check_clock("o dwudziestej", "20:00");
        check_clock("o dwudziestej pierwszej", "21:00");
        check_clock("o dwudziestej drugiej czterdzieści pięć", "22:45");
        check_clock("na dwudziestą trzecią", "23:00");
    }

    #[test]
    fn polish_parts_of_an_hour() {
        check_clock("o wpół do ósmej", "07:30");
        check_clock("wpół do ósmej", "07:30");
        check_clock("o wpół do 8", "07:30");
        check_clock("kwadrans po siódmej", "07:15");
        check_clock("o dziesięć po siódmej", "07:10");
        check_clock("kwadrans przed ósmą", "07:45");
        check_clock("za kwadrans ósma", "07:45");
        check_clock("za pięć minut ósma", "07:55");
        check_clock("za kwadrans ósma wieczorem", "19:45");
        check_clock("za kwadrans pierwsza po południu", "12:45");
        check_clock("wpół do pierwszej", "00:30");
        check(
            "za kwadrans ósma wziąć leki",
            "2026-12-25T07:45:00",
            "wziąć leki",
        );
        check(
            "za 10 minut druga dawka",
            "2026-12-24T14:15:20",
            "druga dawka",
        );
        check(
            "jutro za kwadrans ósma o lekach",
            "2026-12-25T07:45:00",
            "o lekach",
        );
    }

    #[test]
    fn noon_and_midnight() {
        check_clock("w południe", "12:00");
        check_clock("o północy", "00:00");
        check_clock("at noon", "12:00");
        check_clock("at midnight", "00:00");
        check("dziś o północy", "2026-12-25T00:00:00", "");
        check(
            "jutro w południe o obiedzie",
            "2026-12-25T12:00:00",
            "o obiedzie",
        );
    }

    #[test]
    fn half_of_the_day_in_words() {
        check_clock("o siódmej rano", "07:00");
        check_clock("o siódmej wieczorem", "19:00");
        check_clock("o siódmej trzydzieści wieczorem", "19:30");
        check_clock("o trzeciej po południu", "15:00");
        check_clock("at seven pm", "19:00");
        check_clock("at seven in the evening", "19:00");
        check("at 5 p.m. to call mom", "2026-12-24T17:00:00", "call mom");
        check(
            "at twelve a.m. about the tea",
            "2026-12-25T00:00:00",
            "about the tea",
        );
    }

    #[test]
    fn english_hours_in_words() {
        check_clock("at seven", "07:00");
        check_clock("at seven o'clock", "07:00");
        check_clock("at seven thirty", "07:30");
        check_clock("at seven oh five", "07:05");
        check_clock("at half past seven", "07:30");
        check_clock("quarter past seven", "07:15");
        check_clock("at a quarter past seven", "07:15");
        check_clock("quarter to eight", "07:45");
        check_clock("at ten to eight", "07:50");
        check_clock("for seven", "07:00");
        check(
            "to take my pills at eight",
            "2026-12-25T08:00:00",
            "take my pills",
        );
        check(
            "at seven thirty-five call mom",
            "2026-12-25T07:35:00",
            "call mom",
        );
        check(
            "the day after tomorrow at seven about the pills",
            "2026-12-26T07:00:00",
            "about the pills",
        );
    }

    #[test]
    fn relative_times_in_words() {
        check(
            "przypomnij mi za dziesięć minut o herbacie",
            "2026-12-24T14:15:20",
            "o herbacie",
        );
        check("za dwie godziny", "2026-12-24T16:05:20", "");
        check("za godzinę", "2026-12-24T15:05:20", "");
        check("za minutę", "2026-12-24T14:06:20", "");
        check("za dwadzieścia pięć minut", "2026-12-24T14:30:20", "");
        check("za sto dwadzieścia minut", "2026-12-24T16:05:20", "");
        check(
            "za dwie godziny i piętnaście minut o praniu",
            "2026-12-24T16:20:20",
            "o praniu",
        );
        check(
            "za godzinę i kwadrans o praniu",
            "2026-12-24T15:20:20",
            "o praniu",
        );
        check(
            "za dwie i pół godziny o praniu",
            "2026-12-24T16:35:20",
            "o praniu",
        );
        check(
            "za trzy dni o urodzinach",
            "2026-12-27T14:05:20",
            "o urodzinach",
        );
        check(
            "in ten minutes about the tea",
            "2026-12-24T14:15:20",
            "about the tea",
        );
        check("in two hours", "2026-12-24T16:05:20", "");
        check("in an hour", "2026-12-24T15:05:20", "");
        check("in half an hour", "2026-12-24T14:35:20", "");
        check("in an hour and a half", "2026-12-24T15:35:20", "");
    }

    #[test]
    fn an_ordinal_that_is_not_an_hour() {
        for text in [
            "o pierwszej pomocy",
            "jutro o trzeciej dawce",
            "na drugą stronę",
            "o dwudziestej piątej",
            "about dinner for two people",
            "at one point",
        ] {
            assert_eq!(parse(text), None, "{text}");
        }
        check(
            "o trzeciej dawce o siedemnastej",
            "2026-12-24T17:00:00",
            "o trzeciej dawce",
        );
        check(
            "o trzeciej dawce o 17",
            "2026-12-24T17:00:00",
            "o trzeciej dawce",
        );
        check(
            "o ósmej dziesięć tabletek",
            "2026-12-25T08:00:00",
            "dziesięć tabletek",
        );
        check(
            "o ósmej dwie tabletki",
            "2026-12-25T08:00:00",
            "dwie tabletki",
        );
    }

    // -- The clock -------------------------------------------------------------

    #[test]
    fn elapsed_time_is_told_from_wall_clock_time() {
        let delay = |text: &str| parse(text).unwrap().delay_s;
        assert_eq!(delay("za dwie godziny i 15 minut"), Some(8_100));
        assert_eq!(delay("in 30 seconds"), Some(30));
        // The same hour three days later, also across a clock change.
        assert_eq!(delay("za 3 dni"), None);
        assert_eq!(delay("o siódmej"), None);
    }

    #[test]
    fn days_roll_over_months_and_leap_years() {
        let due = |now: &str, text: &str| {
            parse_reminder(text, now.parse().unwrap())
                .unwrap()
                .due
                .to_string()
        };
        assert_eq!(
            due("2026-12-31T23:59:30", "za minutę"),
            "2027-01-01T00:00:30"
        );
        assert_eq!(
            due("2028-02-28T20:00", "jutro o ósmej"),
            "2028-02-29T08:00:00"
        );
        assert_eq!(
            due("2027-02-28T20:00:00.123", "jutro o 8"),
            "2027-03-01T08:00:00"
        );
    }

    #[test]
    fn a_malformed_now_is_refused() {
        for text in [
            "",
            "2026-12-24",
            "2026-02-30T10:00:00",
            "2026-12-24T24:00:00",
            "2026-12-24T14:05:20+01:00",
        ] {
            assert!(text.parse::<LocalDateTime>().is_err(), "{text}");
        }
    }
}
