//! Spoken reminder times, Polish first, English as the counterpart.
//!
//! [`parse_reminder`] splits "za dziesięć minut o herbacie" or "tomorrow at half
//! past seven about the pills" into a due time and the remaining words. It knows
//! digits and words, never reads a clock and holds no time zones: the caller passes
//! its local time and resolves the answer in its own zone.
//!
//! An hour without "rano"/"wieczorem"/"am"/"pm" is taken on the 24-hour clock at its
//! next occurrence: at 14:05 both "o 8" and "o ósmej" mean 8:00 tomorrow. A calendar
//! date without a year is its next occurrence, too, and so is "pierwszego" without a
//! month. A date, "jutro" or a weekday without an hour is not a time, and neither is 30
//! February; with a part of the day it is: "jutro rano" is 8:00 ([`DayPart`]).
//!
//! [`parse_reminder_day`] finds such a day without an hour, for "skasuj przypomnienia na
//! jutro", and its part, for "na jutro rano" ([`DayPart`]).
//!
//! [`reminder_keys`] turns the words of a subject into stems, so that "o herbacie"
//! finds "kupić herbatę".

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

    /// `YYYY-MM-DD`
    fn date(self) -> String {
        self.to_string()[..10].to_string()
    }

    fn year(self) -> i64 {
        civil_from_days(self.seconds.div_euclid(DAY_S)).0
    }

    /// Monday is 0.
    fn weekday(self) -> i64 {
        (self.seconds.div_euclid(DAY_S) + 3).rem_euclid(7)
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

/// A day named without an hour, as in "skasuj przypomnienie na 31 grudnia".
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct ReminderDay {
    /// `YYYY-MM-DD`, today or later.
    pub day: String,
    /// Set for "jutro rano": only this much of the day is meant.
    #[serde(flatten)]
    pub window: Option<DayWindow>,
    /// The words that name neither the day nor its part.
    pub text: String,
}

/// A part of a certain day, from `from` until just before `to`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct DayWindow {
    /// Its name; the times are the ones to compare with.
    pub part: DayPart,
    /// The first moment.
    pub from: LocalDateTime,
    /// The moment after the last one; for a night on the next day.
    pub to: LocalDateTime,
}

/// A part of the day without an hour. The parts overlap, because people's words do: 22:30
/// is both "wieczorem" and "w nocy", 12:30 both "w południe" and "po południu".
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DayPart {
    /// "rano", "przed południem"
    Morning,
    /// "w południe"
    Noon,
    /// "po południu"
    Afternoon,
    /// "wieczorem"
    Evening,
    /// "w nocy"; it ends the next morning.
    Night,
    /// "tonight" is the evening too: "tonight at eight" is 20:00.
    Tonight,
}

impl Serialize for DayPart {
    fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.serialize_str(self.name())
    }
}

impl DayPart {
    /// As in JSON: "morning".
    pub fn name(self) -> &'static str {
        match self {
            DayPart::Morning => "morning",
            DayPart::Noon => "noon",
            DayPart::Afternoon => "afternoon",
            DayPart::Evening => "evening",
            DayPart::Night => "night",
            DayPart::Tonight => "tonight",
        }
    }

    /// Hours from the midnight that starts the day; the second one is not included. This
    /// table is the only place that knows them.
    fn hours(self) -> (i64, i64) {
        match self {
            DayPart::Morning => (5, 12),
            DayPart::Noon => (11, 14),
            DayPart::Afternoon => (12, 18),
            DayPart::Evening => (18, 23),
            DayPart::Night => (22, 24 + 5),
            DayPart::Tonight => (18, 24 + 5),
        }
    }

    /// The hour of a reminder set for this part of the day without one, inside
    /// [`hours`](Self::hours), so that the same words find it again.
    fn default_hour(self) -> i64 {
        match self {
            DayPart::Morning => 8,
            DayPart::Noon => 12,
            DayPart::Afternoon => 15,
            DayPart::Evening => 19,
            DayPart::Night => 22,
            DayPart::Tonight => 20,
        }
    }

    /// This part of the day that starts at the midnight `day`.
    fn on(self, day: LocalDateTime) -> DayWindow {
        let (from, to) = self.hours();
        DayWindow {
            part: self,
            from: day.at(0, from * 60),
            to: day.at(0, to * 60),
        }
    }
}

/// The day of an utterance that names no hour, and the part of it if one was named; None
/// when it names an hour, even one that has passed, or no day. For the same words
/// [`parse_reminder`] gives the usual hour of the part, the present hour for "za 3 dni" and
/// "za tydzień", and else no time.
///
/// A part alone is today's while any of it is left, else tomorrow's, as "wieczorem o 8" is
/// the next 20:00. "Dziś rano" stays today, and "w czwartek rano", said on a Thursday
/// afternoon, is in a week. Before five "dziś w nocy" is the night that is ending. "W
/// południe" alone is an hour, 12:00.
pub fn parse_reminder_day(utterance: &str, now: LocalDateTime) -> Option<ReminderDay> {
    let words = Words::new(utterance);
    let body = words.lead();
    let hour = |i: usize| words.clock(i).filter(|_| words.noon(i).is_none());
    if words.find(body, hour).is_some() {
        return None;
    }
    let NamedDay { date, part, spans } = words.named_day(body)?;
    let date = date.unwrap_or_else(|| {
        let passed = part.is_some_and(|part| part.on(now.at(0, 0)).to <= now);
        Date::Ahead(i64::from(passed))
    });

    let ahead = |days: i64| now.at(days, 0);
    // A day that comes round again is not over until its named part is.
    let left = |day: &LocalDateTime| part.map_or(day.at(1, 0), |part| part.on(*day).to) > now;
    let day = match date {
        Date::Ahead(days) => ahead(days),
        Date::InWeeks { weeks, weekday } => ahead(weeks * 7 - now.weekday() + weekday),
        Date::Weekday(weekday) => {
            let days = (weekday - now.weekday()).rem_euclid(7);
            Some(ahead(days))
                .filter(left)
                .unwrap_or_else(|| ahead(days + 7))
        }
        Date::Calendar { year, month, day } => {
            dates(now, year, month, day).find(|date| *date >= ahead(0) && left(date))?
        }
    };
    let window = part.map(|part| {
        let last_night = part.on(ahead(-1));
        if matches!(date, Date::Ahead(0)) && last_night.to > now {
            last_night
        } else {
            part.on(day)
        }
    });
    Some(ReminderDay {
        day: day.date(),
        window,
        text: words.subject(body, &spans),
    })
}

/// None when no time is recognised, when "today" was said and it has passed, when the
/// date does not exist, or for "next week" without a day.
///
/// A part of the day without an hour is its usual one: "jutro rano" is 8:00. "Wieczorem"
/// alone is the next 19:00, and "w nocy", also at one at night, the next 22:00.
pub fn parse_reminder(utterance: &str, now: LocalDateTime) -> Option<ReminderRequest> {
    let words = Words::new(utterance);
    let body = words.lead();

    let relative = words.find(body, |i| words.relative(i));
    if let Some((from, (to, Relative::Seconds(s)))) = relative {
        return Some(ReminderRequest {
            due: now.plus_seconds(s),
            delay_s: Some(s),
            text: words.subject(body, &[(from, to)]),
        });
    }

    let clock = words.find(body, |i| words.clock(i));
    if clock.is_none() {
        let named = words.named_day(body);
        if let Some((named, part)) = named.and_then(|n| n.part.map(|part| (n, part))) {
            if words.stray_hour(body, &named.spans) {
                return None;
            }
            return Some(ReminderRequest {
                due: next_due(now, named.date, part.default_hour() * 60, false)?,
                delay_s: None,
                text: words.subject(body, &named.spans),
            });
        }
    }
    let mut spans = Vec::new();
    let day = match relative {
        Some((from, (to, Relative::Weeks(weeks)))) => {
            let clock_span = clock.as_ref().map(|(from, (to, _))| (*from, *to));
            let day = words.weeks_ahead(body, (from, to), weeks, clock_span, &mut spans);
            if clock.is_none() {
                // "za tydzień" alone is this hour; "za tydzień w piątek" has none.
                return spans.is_empty().then(|| ReminderRequest {
                    due: now.plus_seconds(weeks * 7 * DAY_S),
                    delay_s: None,
                    text: words.subject(body, &[(from, to)]),
                });
            }
            Some(day)
        }
        Some((from, (to, Relative::Days { days, minutes }))) => {
            // "za 3 dni" alone is this hour; "za 3 dni o 8" names another one.
            if clock.is_none() || minutes > 0 {
                return Some(ReminderRequest {
                    due: now.plus_seconds(days * DAY_S + minutes * 60),
                    delay_s: None,
                    text: words.subject(body, &[(from, to)]),
                });
            }
            let (to, half) = words.day_part(to);
            let date = Date::Ahead(days);
            Some((from, (to, Day { date, half })))
        }
        _ => {
            let (from, (to, _)) = clock.as_ref()?;
            let clock = (*from, *to);
            let mut day = words.day_for(body, clock);
            if let Some(week) = words.next_week_beside(body, clock, day.as_ref()) {
                let weekday = match day.as_ref()?.1 .1.date {
                    Date::Weekday(weekday) => weekday,
                    _ => return None,
                };
                if let Some((_, (_, day))) = &mut day {
                    day.date = Date::InWeeks { weeks: 1, weekday };
                }
                spans.push(week);
            }
            day
        }
    };
    let (from, (to, clock)) = clock?;
    spans.push((from, to));

    // "o 8 wieczorem", "jutro wieczorem … o 8", "wieczorem o 8", "wieczorem jutro o 8"
    let mut half = clock.half.or(day.as_ref().and_then(|(_, (_, d))| d.half));
    if half.is_none() {
        let starts = [Some(from), day.as_ref().map(|(from, _)| *from)];
        if let Some((start, end, found)) = starts
            .into_iter()
            .flatten()
            .find_map(|end| words.half_before(body, end))
        {
            half = Some(found);
            spans.push((start, end));
        }
    }
    spans.extend(day.as_ref().map(|(from, (to, _))| (*from, *to)));

    let minute = clock.minute_of_day(half);
    let night = half == Some(Half::Night);
    Some(ReminderRequest {
        due: next_due(now, day.map(|(_, (_, d))| d.date), minute, night)?,
        delay_s: None,
        text: words.subject(body, &spans),
    })
}

/// `minute` of the day on `date`, or its next occurrence without one. None when that was
/// today and has passed, or when there is no such date. `night` is for an hour "at night".
fn next_due(
    now: LocalDateTime,
    date: Option<Date>,
    minute: i64,
    night: bool,
) -> Option<LocalDateTime> {
    let today = now.at(0, minute);
    Some(match date {
        None if today > now => today,
        None => now.at(1, minute),
        Some(Date::Ahead(0)) if today > now => today,
        // Midnight or 2 at night "today" is the one that is coming.
        Some(Date::Ahead(0)) if night => now.at(1, minute),
        Some(Date::Ahead(0)) => return None, // "today at 8", said at noon
        Some(Date::Ahead(days)) => now.at(days, minute),
        Some(Date::InWeeks { weeks, weekday }) => {
            now.at(weeks * 7 - now.weekday() + weekday, minute)
        }
        Some(Date::Weekday(weekday)) => match (weekday - now.weekday()).rem_euclid(7) {
            0 if today > now => today,
            0 if night => now.at(1, minute),
            0 => now.at(7, minute),
            days => now.at(days, minute),
        },
        Some(Date::Calendar { year, month, day }) => dates(now, year, month, day)
            .map(|date| date.at(0, minute))
            .find_map(|due| match due {
                _ if due > now => Some(due),
                _ if night && due == today => Some(now.at(1, minute)),
                _ => None,
            })?,
    })
}

/// The days meant by a date, in order and from the start of this year on; those that do
/// not exist are left out.
fn dates(
    now: LocalDateTime,
    year: Option<i64>,
    month: Option<u32>,
    day: u32,
) -> impl Iterator<Item = LocalDateTime> {
    // 29 February may be eight years away.
    let years = year.map_or(now.year()..=now.year() + 8, |y| y..=y);
    let months = month.map_or(1..=12, |m| m..=m);
    years
        .flat_map(move |y| months.clone().map(move |m| (y, m)))
        .filter_map(move |(y, m)| LocalDateTime::new(y, m, day, 0, 0, 0))
}

/// The words of a reminder's subject that say something, as stems: "o zielonej
/// herbacie" → "zielon", "herbac". Two subjects are about the same thing when they
/// share a key; the more they share, the better they fit.
pub fn reminder_keys(subject: &str) -> Vec<String> {
    const EMPTY: [&str; 37] = [
        "o", "na", "w", "we", "z", "ze", "za", "do", "od", "i", "u", "to", "ten", "te", "tym",
        "zeby", "mi", "mam", "mnie", "moj", "moje", "sie", "prosze", "a", "an", "the", "about",
        "for", "at", "in", "on", "of", "and", "my", "me", "that", "please",
    ];
    let mut keys: Vec<String> = Vec::new();
    for word in Words::new(subject).list {
        let word = word.plain.split('\'').next().unwrap_or_default();
        if EMPTY.contains(&word) {
            continue;
        }
        let key = stem(word);
        if !keys.contains(&key) {
            keys.push(key);
        }
    }
    keys
}

/// `word` (lower case, no diacritics) without its ending. A longer stem may also change
/// its last consonant: herbat-a, herbac-ie; aptek-a, aptec-e.
fn stem(word: &str) -> String {
    // The longer ones first.
    const ENDINGS: [&str; 23] = [
        "iami", "iach", "iom", "ami", "ach", "iem", "iej", "owi", "om", "em", "ie", "ia", "iu",
        "io", "ej", "ow", "a", "e", "i", "o", "u", "y", "s",
    ];
    let mut stem: String = ENDINGS
        .iter()
        .filter_map(|ending| word.strip_suffix(ending))
        .find(|stem| stem.chars().count() >= 3)
        .unwrap_or(word)
        .to_string();
    if stem.chars().count() >= 4 && stem.ends_with(['t', 'k']) {
        stem.pop();
        stem.push('c');
    }
    stem
}

enum Relative {
    Seconds(i64),
    Days { days: i64, minutes: i64 },
    Weeks(i64),
}

#[derive(Debug, Clone, Copy, PartialEq)]
enum Half {
    Morning,
    /// Afternoon and evening.
    Afternoon,
    /// 11 at night is 23:00, 2 at night is 2:00.
    Night,
}

struct Clock {
    /// As said: 8 in "o 8 wieczorem".
    hour: i64,
    /// Minutes past the hour; negative in "za kwadrans ósma".
    offset: i64,
    half: Option<Half>,
}

impl Clock {
    fn minute_of_day(&self, half: Option<Half>) -> i64 {
        let hour = match (half, self.hour) {
            (Some(Half::Morning | Half::Night), 12) => 0,
            (Some(Half::Afternoon), h) if h < 12 => h + 12,
            (Some(Half::Night), h) if (6..12).contains(&h) => h + 12,
            (_, h) => h,
        };
        (hour * 60 + self.offset).rem_euclid(24 * 60)
    }
}

enum Date {
    /// Days from today.
    Ahead(i64),
    /// The coming one, today included; Monday is 0.
    Weekday(i64),
    /// "w przyszły piątek", "za tydzień w piątek": of the calendar week that starts so
    /// many Mondays from now.
    InWeeks { weeks: i64, weekday: i64 },
    /// "31 grudnia"; it may not exist. "pierwszego" is that day of any month.
    Calendar {
        year: Option<i64>,
        month: Option<u32>,
        day: u32,
    },
}

struct Day {
    date: Date,
    /// "jutro wieczorem"
    half: Option<Half>,
}

/// A day, a part of the day or both, without an hour.
struct NamedDay {
    /// None for a part alone, "wieczorem".
    date: Option<Date>,
    part: Option<DayPart>,
    /// The words that say it.
    spans: Vec<(usize, usize)>,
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
        } else if self.is(unit, &["tydzien", "tygodnie", "tygodni", "week", "weeks"]) {
            if extra == 0 {
                return Some((end, Relative::Weeks(n)));
            }
            Relative::Days {
                days: n * 7,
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

    fn noon(&self, i: usize) -> Option<usize> {
        self.any_sequence(i, &[&["w", "poludnie"], &["at", "noon"], &["for", "noon"]])
    }

    fn noon_or_midnight(&self, i: usize) -> Option<(usize, Clock)> {
        if let Some(end) = self.noon(i) {
            return Some((
                end,
                Clock {
                    hour: 12,
                    offset: 0,
                    half: Some(Half::Afternoon),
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
                hour: 12,
                offset: 0,
                half: Some(Half::Night),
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
        if self.calendar(i_hour).is_some() {
            return None; // "na 5 stycznia"
        }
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

    /// Finish a clock time with "rano", "wieczorem", "w nocy", "am", "in the evening".
    fn with_half_of_day(&self, i: usize, hour: i64, offset: i64) -> Option<(usize, Clock)> {
        let morning = self.sequence(i, &["am"]).or_else(|| self.dotted(i, "a"));
        let afternoon = self.sequence(i, &["pm"]).or_else(|| self.dotted(i, "p"));
        let (end, half) = match (morning, afternoon) {
            (Some(end), _) => (end, Some(Half::Morning)),
            (_, Some(end)) => (end, Some(Half::Afternoon)),
            _ => self
                .half_of_day(i)
                .map_or((i, None), |(end, half)| (end, Some(half))),
        };
        (hour <= 23 && offset < 60).then_some((end, Clock { hour, offset, half }))
    }

    /// "rano", "po południu", "in the evening", "w nocy".
    fn half_of_day(&self, i: usize) -> Option<(usize, Half)> {
        const PARTS: [(&[&str], Half); 8] = [
            (&["rano"], Half::Morning),
            (&["in", "the", "morning"], Half::Morning),
            (&["wieczorem"], Half::Afternoon),
            (&["po", "poludniu"], Half::Afternoon),
            (&["in", "the", "evening"], Half::Afternoon),
            (&["in", "the", "afternoon"], Half::Afternoon),
            (&["w", "nocy"], Half::Night),
            (&["at", "night"], Half::Night),
        ];
        PARTS
            .iter()
            .find_map(|(words, half)| Some((self.sequence(i, words)?, *half)))
    }

    /// The part of the day that ends right before the word `end`, and where it stands.
    fn half_before(&self, body: usize, end: usize) -> Option<(usize, usize, Half)> {
        (body..end)
            .rev()
            .take(3)
            .find_map(|i| match self.half_of_day(i) {
                Some((e, half)) if e == end => Some((i, end, half)),
                _ => None,
            })
    }

    /// The part of the day after a day: "jutro | wieczorem", "tomorrow | morning".
    fn day_part(&self, i: usize) -> (usize, Option<Half>) {
        let bare = match self.at(i) {
            "morning" => Some(Half::Morning),
            "afternoon" | "evening" => Some(Half::Afternoon),
            "night" => Some(Half::Night),
            _ => None,
        };
        if bare.is_some() {
            return (i + 1, bare);
        }
        self.half_of_day(i)
            .map_or((i, None), |(end, half)| (end, Some(half)))
    }

    /// The day and the part of it in an utterance without an hour.
    fn named_day(&self, body: usize) -> Option<NamedDay> {
        let mut spans = Vec::new();
        let end = self.list.len();
        let named = match self.find(body, |i| self.relative(i)) {
            Some((from, (to, Relative::Weeks(weeks)))) => {
                Some(self.weeks_ahead(body, (from, to), weeks, None, &mut spans))
            }
            Some((from, (to, Relative::Days { days, minutes: 0 }))) => {
                let date = Date::Ahead(days);
                Some((from, (to, Day { date, half: None })))
            }
            Some(_) => return None, // "za 10 minut"
            // As if the hour stood at the end.
            None => self.day_for(body, (end, end)),
        };
        if let Some((from, (to, day))) = named {
            spans.push((from, to));
            // "jutro wieczorem" is one span, "jutro | w południe" two.
            let inside = (from..to).find_map(|i| self.part_after_day(i));
            let part = match inside {
                Some((_, part)) => Some(part),
                None => self.part_beside(body, (from, to)).map(|(from, to, part)| {
                    spans.push((from, to));
                    part
                }),
            };
            let date = Some(day.date);
            return Some(NamedDay { date, part, spans });
        }
        // "w przyszłym tygodniu rano" is no day.
        if self.find(body, |i| self.next_week(i)).is_some() {
            return None;
        }
        let (from, to, part) = self.part_at_edge(body)?;
        spans.push((from, to));
        // "piątek rano"
        let weekday = from.checked_sub(1).filter(|i| *i >= body);
        let date = weekday.and_then(|i| {
            let date = Date::Weekday(self.weekday_name(i)?);
            spans.push((i, from));
            Some(date)
        });
        // "w południe" alone is an hour, and "na południe" may be the south.
        (date.is_some() || part != DayPart::Noon).then_some(NamedDay {
            date,
            part: Some(part),
            spans,
        })
    }

    /// Whether an hour that [`clock`](Self::clock) does not take stands outside `spans`, the
    /// words of a day and its part: "jutro 7 rano", "jutro rano siódma", "jutro rano o 25".
    /// Not "jutro rano 2 tabletki".
    fn stray_hour(&self, body: usize, spans: &[(usize, usize)]) -> bool {
        let digit = |i: usize| self.at(i).starts_with(|c: char| c.is_ascii_digit());
        let hour = |i: usize| {
            let end = self
                .digits(i)
                .map(|(end, ..)| end)
                .or_else(|| self.polish_hour(i, Case::Nominative).map(|(end, _)| end))
                .or_else(|| self.number(i).map(|(end, _)| end))?;
            Some(self.minutes(end).map_or(end, |(end, _)| end))
        };
        let ends = |i: usize| {
            !self.gap(i).trim().is_empty()
                || ["", "o", "ze", "zeby", "about", "to", "that"].contains(&self.at(i))
        };
        (body..self.list.len())
            .filter(|i| !spans.iter().any(|(from, to)| (*from..*to).contains(i)))
            .any(|i| {
                self.at(i).contains(':')
                    || (digit(i) && i > body && self.is(i - 1, &["o", "at"]))
                    || hour(i).is_some_and(|end| {
                        spans
                            .iter()
                            .any(|(from, to)| end == *from || (i == *to && ends(end)))
                    })
            })
    }

    /// A part of the day without an hour.
    fn part(&self, i: usize) -> Option<(usize, DayPart)> {
        const PARTS: [(&[&str], DayPart); 24] = [
            (&["rano"], DayPart::Morning),
            (&["na", "rano"], DayPart::Morning),
            (&["z", "rana"], DayPart::Morning),
            (&["przed", "poludniem"], DayPart::Morning),
            (&["in", "the", "morning"], DayPart::Morning),
            (&["for", "the", "morning"], DayPart::Morning),
            (&["na", "poludnie"], DayPart::Noon),
            (&["po", "poludniu"], DayPart::Afternoon),
            (&["na", "popoludnie"], DayPart::Afternoon),
            (&["popoludniu"], DayPart::Afternoon),
            (&["in", "the", "afternoon"], DayPart::Afternoon),
            (&["for", "the", "afternoon"], DayPart::Afternoon),
            (&["this", "afternoon"], DayPart::Afternoon),
            (&["wieczorem"], DayPart::Evening),
            (&["na", "wieczor"], DayPart::Evening),
            (&["in", "the", "evening"], DayPart::Evening),
            (&["for", "the", "evening"], DayPart::Evening),
            (&["w", "nocy"], DayPart::Night),
            (&["na", "noc"], DayPart::Night),
            (&["at", "night"], DayPart::Night),
            (&["in", "the", "night"], DayPart::Night),
            (&["during", "the", "night"], DayPart::Night),
            (&["for", "the", "night"], DayPart::Night),
            (&["tonight"], DayPart::Tonight),
        ];
        let noon = self.noon(i).map(|end| (end, DayPart::Noon));
        noon.or_else(|| {
            PARTS
                .iter()
                .find_map(|(words, part)| Some((self.sequence(i, words)?, *part)))
        })
    }

    /// [`part`](Self::part), and after a day also "morning" alone: "tomorrow | morning".
    fn part_after_day(&self, i: usize) -> Option<(usize, DayPart)> {
        let bare = match self.at(i) {
            "morning" => DayPart::Morning,
            "noon" => DayPart::Noon,
            "afternoon" => DayPart::Afternoon,
            "evening" => DayPart::Evening,
            "night" => DayPart::Night,
            _ => return self.part(i),
        };
        Some((i + 1, bare))
    }

    /// The part of the day right after `day`, right before it, or at an edge. Noon, an hour
    /// to [`parse_reminder`], may stand anywhere, as an hour does.
    fn part_beside(&self, body: usize, day: (usize, usize)) -> Option<(usize, usize, DayPart)> {
        let after = self.part_after_day(day.1);
        after
            .map(|(end, part)| (day.1, end, part))
            .or_else(|| self.part_before(body, day.0))
            .or_else(|| self.part_at_edge(body))
            .or_else(|| {
                let (from, to) = self.find(body, |i| self.noon(i))?;
                Some((from, to, DayPart::Noon))
            })
    }

    /// The part of the day at the end or the start: "o lekach | wieczorem". In between it
    /// belongs to the subject, as in "żeby wieczorem zadzwonić".
    fn part_at_edge(&self, body: usize) -> Option<(usize, usize, DayPart)> {
        self.part_before(body, self.list.len())
            .or_else(|| self.part(body).map(|(end, part)| (body, end, part)))
    }

    /// The part of the day that ends right before the word `end`; in "Friday morning" too.
    fn part_before(&self, body: usize, end: usize) -> Option<(usize, usize, DayPart)> {
        (body.max(end.saturating_sub(3))..end).find_map(|i| {
            let weekday = i > body && self.weekday_name(i - 1).is_some();
            let (e, part) = if weekday {
                self.part_after_day(i)?
            } else {
                self.part(i)?
            };
            (e == end).then_some((i, end, part))
        })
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
        if self.calendar(i).is_some() {
            return None; // "o ósmej 31 grudnia"
        }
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

    /// The day that goes with the hour at `clock`: the first one, but "o bilecie na 31
    /// grudnia jutro o 8" is tomorrow, and the date a part of the subject.
    fn day_for(&self, body: usize, clock: (usize, usize)) -> Option<(usize, (usize, Day))> {
        let first = self.find(body, |i| self.day(i))?;
        let beside = |from: usize, to: usize| to == clock.0 || from == clock.1;
        let (from, (to, day)) = &first;
        if !matches!(day.date, Date::Calendar { .. }) || *from == body || beside(*from, *to) {
            return Some(first);
        }
        let other = self.find(*to, |i| {
            self.day(i)
                .filter(|(end, day)| beside(i, *end) && !matches!(day.date, Date::Calendar { .. }))
        });
        other.or(Some(first))
    }

    /// "za tydzień", or the day named beside it; then `week` becomes a span of its own.
    fn weeks_ahead(
        &self,
        body: usize,
        week: (usize, usize),
        weeks: i64,
        clock: Option<(usize, usize)>,
        spans: &mut Vec<(usize, usize)>,
    ) -> (usize, (usize, Day)) {
        let Some((from, (to, mut day))) = self.day_of_week_ahead(body, week, clock) else {
            let (to, half) = self.day_part(week.1);
            let date = Date::Ahead(weeks * 7);
            return (week.0, (to, Day { date, half }));
        };
        spans.push(week);
        if let Date::Weekday(weekday) | Date::InWeeks { weekday, .. } = day.date {
            day.date = Date::InWeeks { weeks, weekday };
        }
        (from, (to, day))
    }

    /// The day named beside "za tydzień": "za tydzień w piątek", "za tydzień o 9 w
    /// piątek", "w piątek za tydzień".
    fn day_of_week_ahead(
        &self,
        body: usize,
        week: (usize, usize),
        clock: Option<(usize, usize)>,
    ) -> Option<(usize, (usize, Day))> {
        let named = |i: usize| {
            self.day(i)
                .filter(|(_, day)| !matches!(day.date, Date::Ahead(_)))
        };
        let after_clock = clock.filter(|(from, _)| *from == week.1);
        [Some(week.1), after_clock.map(|(_, to)| to)]
            .into_iter()
            .flatten()
            .find_map(|i| Some((i, named(i)?)))
            .or_else(|| {
                self.find(body, |i| named(i).filter(|(end, _)| *end == week.0))
                    .filter(|(from, _)| *from < week.0)
            })
    }

    /// "w przyszłym tygodniu", "na przyszły tydzień", "next week"; after a day also
    /// "przyszłego tygodnia".
    fn next_week(&self, i: usize) -> Option<usize> {
        let i = i + usize::from(self.is(i, &["w", "na", "for"]));
        self.any_sequence(
            i,
            &[
                &["przyszlym", "tygodniu"],
                &["nastepnym", "tygodniu"],
                &["przyszly", "tydzien"],
                &["nastepny", "tydzien"],
                &["przyszlego", "tygodnia"],
                &["nastepnego", "tygodnia"],
                &["next", "week"],
            ],
        )
    }

    /// "next week" apart from the weekday but still about the time: across the hour ("w
    /// piątek o 9 w przyszłym tygodniu"), at the start ("w przyszłym tygodniu o lekach w
    /// piątek o 9"), or beside an hour without a day. Next to the weekday it belongs to
    /// [`day`](Self::day).
    fn next_week_beside(
        &self,
        body: usize,
        clock: (usize, usize),
        day: Option<&(usize, (usize, Day))>,
    ) -> Option<(usize, usize)> {
        let (from, to) = match day {
            None => clock,
            Some((from, (to, day))) if matches!(day.date, Date::Weekday(_)) => {
                match (*to == clock.0, *from == clock.1) {
                    (true, _) => (*from, clock.1),
                    (_, true) => (clock.0, *to),
                    _ => (*from, *to),
                }
            }
            _ => return None,
        };
        let at = |i: usize| self.next_week(i).map(|end| (i, end));
        at(body)
            .or_else(|| at(to))
            .or_else(|| (body..from).find_map(|i| at(i).filter(|(_, end)| *end == from)))
    }

    /// "jutro", "na pojutrze", "w piątek", "31 grudnia", "tomorrow morning", "tonight",
    /// "w przyszłym tygodniu w piątek", "Friday next week".
    fn day(&self, i: usize) -> Option<(usize, Day)> {
        let week = self.next_week(i);
        let (end, mut day) = self.plain_day(week.unwrap_or(i))?;
        let week_after = self.next_week(end);
        if week.is_none() && week_after.is_none() {
            return Some((end, day));
        }
        match day.date {
            Date::Weekday(weekday) => day.date = Date::InWeeks { weeks: 1, weekday },
            // "jutro w przyszłym tygodniu": not one day.
            Date::Ahead(_) => return week.is_none().then_some((end, day)),
            _ => {}
        }
        let (end, half) = week_after.map_or((end, None), |end| self.day_part(end));
        day.half = day.half.or(half);
        Some((end, day))
    }

    /// A day without "next week". A date next to the name of its day decides: "w
    /// czwartek 31 grudnia".
    fn plain_day(&self, i: usize) -> Option<(usize, Day)> {
        if let Some((end, date)) = self.calendar(i) {
            let weekday = self
                .weekday(end)
                .filter(|_| self.is(end, &["w", "we", "on"]));
            let (end, half) = self.day_part(weekday.map_or(end, |(end, _)| end));
            return Some((end, Day { date, half }));
        }
        let named = i + usize::from(self.is(i, &["na", "for"]));
        if self.at(named) == "tonight" {
            let day = Day {
                date: Date::Ahead(0),
                half: Some(Half::Night),
            };
            return Some((named + 1, day));
        }
        let (end, date) = match self.at(named) {
            "pojutrze" => (named + 1, Date::Ahead(2)),
            "jutro" | "tomorrow" => (named + 1, Date::Ahead(1)),
            "dzisiaj" | "dzis" | "today" => (named + 1, Date::Ahead(0)),
            "this" if self.is(named + 1, &["morning", "afternoon", "evening"]) => {
                (named + 1, Date::Ahead(0))
            }
            _ => match self.sequence(named, &["the", "day", "after", "tomorrow"]) {
                Some(end) => (end, Date::Ahead(2)),
                None => self.weekday(i)?,
            },
        };
        let (end, date) = self.calendar(end).unwrap_or((end, date));
        let (end, half) = self.day_part(end);
        Some((end, Day { date, half }))
    }

    /// "w piątek", "we wtorek", "w przyszłą środę", "on Friday". Without a preposition
    /// only before the hour or a date: "Friday at 9", "Friday, January 1st".
    fn weekday(&self, i: usize) -> Option<(usize, Date)> {
        let which = i + usize::from(self.is(i, &["w", "we", "na", "on", "for"]));
        let next = self.is(
            which,
            &["przyszly", "przyszla", "nastepny", "nastepna", "next"],
        );
        let this = self.is(which, &["najblizszy", "najblizsza", "ten", "te", "this"]);
        let name = which + usize::from(next || this);
        let weekday = self.weekday_name(name)?;
        let time_follows = self.is(self.day_part(name + 1).0, &["o", "at"])
            || self.next_week(name + 1).is_some()
            || self.calendar(name + 1).is_some();
        (name > i || time_follows).then_some((
            name + 1,
            if next {
                Date::InWeeks { weeks: 1, weekday }
            } else {
                Date::Weekday(weekday)
            },
        ))
    }

    /// Monday is 0.
    fn weekday_name(&self, i: usize) -> Option<i64> {
        const NAMES: [(&str, &str); 7] = [
            ("poniedzialek", "monday"),
            ("wtorek", "tuesday"),
            ("srode", "wednesday"),
            ("czwartek", "thursday"),
            ("piatek", "friday"),
            ("sobote", "saturday"),
            ("niedziele", "sunday"),
        ];
        let weekday = NAMES.iter().position(|(pl, en)| self.is(i, &[pl, en]))?;
        Some(weekday as i64)
    }

    // -- Calendar dates ------------------------------------------------------

    /// "31 grudnia", "dnia trzeciego lutego 2027 roku", "3.02", "on the 3rd of
    /// February", "January fifth", "pierwszego". Also a date that does not exist, so that
    /// "30 lutego o 9" is refused and not read as 9:00.
    fn calendar(&self, i: usize) -> Option<(usize, Date)> {
        if !self.date_may_start(i) {
            return None;
        }
        let start = self
            .any_sequence(
                i,
                &[
                    &["na", "dzien"],
                    &["w", "dniu"],
                    &["dnia"],
                    &["na"],
                    &["on", "the"],
                    &["for", "the"],
                    &["on"],
                    &["for"],
                    &["the"],
                ],
            )
            .unwrap_or(i);
        let (end, day, month) = self
            .day_then_month(start)
            .or_else(|| self.month_then_day(start))
            .or_else(|| self.numeric_date(start))
            .map(|(end, day, month)| (end, day, Some(month)))
            .or_else(|| {
                let (end, day) = self.day_alone(start)?;
                Some((end, day, None))
            })?;
        let (end, year) = self
            .calendar_year(end)
            .map_or((end, None), |(end, year)| (end, Some(year)));
        Some((end, Date::Calendar { year, month, day }))
    }

    /// False inside a date, and for one that belongs to the subject: "zapłacić do 31
    /// grudnia", "faktura z 5 stycznia", "na ulicy 3 Maja".
    fn date_may_start(&self, i: usize) -> bool {
        const INSIDE: [&str; 10] = [
            "dnia",
            "dzien",
            "dniu",
            "the",
            "dwudziestego",
            "trzydziestego",
            "dwudziesty",
            "trzydziesty",
            "twenty",
            "thirty",
        ];
        const OTHER_USE: [&str; 21] = [
            "do", "od", "po", "przed", "z", "ulica", "ulicy", "ulice", "ul", "plac", "placu",
            "aleja", "alei", "al", "until", "till", "by", "before", "after", "since", "from",
        ];
        let mut before = i;
        while before > 0 && self.is(before - 1, &INSIDE) {
            before -= 1;
        }
        before == 0 || !self.is(before - 1, &OTHER_USE)
    }

    fn day_then_month(&self, i: usize) -> Option<(usize, u32, u32)> {
        let (end, day) = self.day_of_month(i)?;
        let end = end + usize::from(self.at(end) == "of");
        Some((end + 1, day, self.month(end, true)?))
    }

    /// "pierwszego", "dwudziestego piątego", "15-go", "on the 1st": the day of a month that
    /// is not named. Not "the first floor", "drugiego dziecka", "Jana Pawła Drugiego".
    fn day_alone(&self, i: usize) -> Option<(usize, u32)> {
        const FREE: [&str; 22] = [
            "",
            "o",
            "na",
            "za",
            "w",
            "we",
            "ze",
            "zeby",
            "rano",
            "wieczorem",
            "po",
            "mam",
            "prosze",
            "kwadrans",
            "wpol",
            "at",
            "on",
            "in",
            "for",
            "to",
            "about",
            "that",
        ];
        const NAMES: [&str; 4] = ["pawla", "jana", "zygmunta", "augusta"];
        let (end, day) = self.day_of_month(i)?;
        let last = self.at(end - 1);
        let before = |n: usize| i.checked_sub(n).map_or("", |i| self.at(i));
        let ordinal = if last.ends_with("go") {
            !NAMES.contains(&before(1))
        } else {
            // Not "call the second in line" or "by December the 31st".
            before(1) == "the"
                && (["", "on", "for", "me", "up"].contains(&before(2))
                    || before(2).ends_with("day"))
                && !last.ends_with(|c: char| c.is_ascii_digit())
        };
        let next = self.at(end);
        let free = FREE.contains(&next)
            || !self.gap(end).trim().is_empty()
            || (next.len() > 3 && next.ends_with('c')) // "pierwszego zapłacić czynsz"
            || self.next_week(end).is_some();
        (ordinal && free).then_some((end, day))
    }

    fn month_then_day(&self, i: usize) -> Option<(usize, u32, u32)> {
        let month = self.month(i, false)?;
        let (end, day) = self.day_of_month(i + 1 + usize::from(self.at(i + 1) == "the"))?;
        Some((end, day, month))
    }

    /// `polish` also takes "grudnia" and, as people say it, "grudzień".
    fn month(&self, i: usize, polish: bool) -> Option<u32> {
        const MONTHS: [(&str, &str); 12] = [
            ("stycznia", "january"),
            ("lutego", "february"),
            ("marca", "march"),
            ("kwietnia", "april"),
            ("maja", "may"),
            ("czerwca", "june"),
            ("lipca", "july"),
            ("sierpnia", "august"),
            ("wrzesnia", "september"),
            ("pazdziernika", "october"),
            ("listopada", "november"),
            ("grudnia", "december"),
        ];
        const NOMINATIVE: [&str; 12] = [
            "styczen",
            "luty",
            "marzec",
            "kwiecien",
            "maj",
            "czerwiec",
            "lipiec",
            "sierpien",
            "wrzesien",
            "pazdziernik",
            "listopad",
            "grudzien",
        ];
        let word = self.at(i);
        (1..)
            .zip(MONTHS.iter().zip(NOMINATIVE))
            .find(|(_, ((pl, en), name))| word == *en || (polish && (word == *pl || word == *name)))
            .map(|(n, _)| n)
    }

    /// "31", "31st", "trzydziestego pierwszego", "thirty-first".
    fn day_of_month(&self, i: usize) -> Option<(usize, u32)> {
        let word = self.at(i);
        if (1..=2).contains(&word.len()) && word.bytes().all(|b| b.is_ascii_digit()) {
            let suffix = self.is(i + 1, &["st", "nd", "rd", "th", "go", "ego"]);
            return Some((i + 1 + usize::from(suffix), word.parse().ok()?));
        }
        let joined = |ordinal: &dyn Fn(usize) -> Option<u32>, tens: Option<u32>| {
            let units = ordinal(i + 1).filter(|n| (1..10).contains(n));
            match (tens, units) {
                (Some(tens), Some(units)) => Some((i + 2, tens + units)),
                _ => Some((i + 1, ordinal(i)?)),
            }
        };
        let polish = |i: usize| self.polish_ordinal(i);
        let english = |i: usize| self.english_ordinal(i);
        let polish_tens = polish(i).filter(|n| [20, 30].contains(n));
        let english_tens = match word {
            "twenty" => Some(20),
            "thirty" => Some(30),
            _ => None,
        };
        joined(&polish, polish_tens).or_else(|| joined(&english, english_tens))
    }

    /// "pierwszego", "pierwszy" … "dwudziestego", "trzydziestego".
    fn polish_ordinal(&self, i: usize) -> Option<u32> {
        let word = self.at(i);
        let stem = word
            .strip_suffix("ego")
            .or_else(|| word.strip_suffix('y'))
            .unwrap_or(word);
        match stem {
            "drugi" => Some(2),
            "trzydziest" => Some(30),
            // A bare stem is no word, save for "trzeci".
            _ if stem == word && word != "trzeci" => None,
            _ => (0..)
                .zip(ORDINAL_STEMS)
                .find(|(_, s)| *s == stem)
                .map(|(n, _)| n),
        }
    }

    fn english_ordinal(&self, i: usize) -> Option<u32> {
        const ORDINALS: [&str; 20] = [
            "first",
            "second",
            "third",
            "fourth",
            "fifth",
            "sixth",
            "seventh",
            "eighth",
            "ninth",
            "tenth",
            "eleventh",
            "twelfth",
            "thirteenth",
            "fourteenth",
            "fifteenth",
            "sixteenth",
            "seventeenth",
            "eighteenth",
            "nineteenth",
            "twentieth",
        ];
        let word = self.at(i);
        if word == "thirtieth" {
            return Some(30);
        }
        (1..)
            .zip(ORDINALS)
            .find(|(_, o)| *o == word)
            .map(|(n, _)| n)
    }

    /// "3.02 o 8", "dnia 3.02". After "o" it is an hour, after "na" only when no other
    /// hour follows; before another word it is an amount ("2.05 kg").
    fn numeric_date(&self, i: usize) -> Option<(usize, u32, u32)> {
        let (day, month) = self.at(i).split_once('.')?;
        if day.len() > 2 || month.len() > 2 {
            return None;
        }
        let (day, month) = (day.parse().ok()?, month.parse().ok()?);
        let end = i + 1;
        let before = i.checked_sub(1).map_or("", |i| self.at(i));
        if !["dnia", "dzien", "dniu"].contains(&before) {
            if !(1..=31).contains(&day) || !(1..=12).contains(&month) {
                return None;
            }
            let after = self.calendar_year(end).map_or(end, |(end, _)| end);
            let date = match before {
                "o" | "at" | "za" | "okolo" | "kolo" | "godzina" | "godzine" | "godzinie" => false,
                "na" | "for" => self.hour_follows(self.day_part(after).0),
                _ => {
                    after > end
                        || self.is(after, &["", "o", "na", "ze", "zeby", "at"])
                        || self.half_of_day(after).is_some()
                }
            };
            if !date {
                return None;
            }
        }
        Some((end, day, month))
    }

    /// "2027", "2027 roku"; right after "3.02." also "27".
    fn calendar_year(&self, i: usize) -> Option<(usize, i64)> {
        let word = self.at(i);
        if !word.bytes().all(|b| b.is_ascii_digit()) {
            return None;
        }
        let year = match word.len() {
            4 => word.parse().ok().filter(|y| (2000..2100).contains(y))?,
            2 if self.gap(i) == "." && self.at(i - 1).contains('.') => {
                2000 + word.parse::<i64>().ok()?
            }
            _ => return None,
        };
        Some((i + 1 + usize::from(self.is(i + 1, &["roku", "r"])), year))
    }

    fn hour_follows(&self, i: usize) -> bool {
        let hour = i + 1 + usize::from(self.is(i + 1, &["godzine", "godzinie"]));
        self.noon_or_midnight(i).is_some()
            || self.around_the_hour(i).is_some()
            || (self.is(i, &["o", "na", "at"])
                && (self.digits(hour).is_some()
                    || self.number(hour).is_some()
                    || self.polish_hour(hour, Case::Locative).is_some()
                    || self.polish_hour(hour, Case::Nominative).is_some()))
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
        let ordinal = |i: usize| {
            let stem = match case {
                Case::Locative => self.at(i).strip_suffix("ej")?,
                Case::Nominative => self.at(i).strip_suffix('a')?,
            };
            let stem = if stem == "drugi" { "drug" } else { stem };
            ORDINAL_STEMS
                .iter()
                .position(|s| *s == stem)
                .map(|n| n as i64)
        };
        match (ordinal(i)?, ordinal(i + 1)) {
            // Up to 29, so that "dwudziestej piątej" is refused and not read as 20:00.
            (20, Some(units)) if (1..10).contains(&units) => Some((i + 2, 20 + units)),
            (hour, _) => Some((i + 1, hour)),
        }
    }
}

/// "zerowa", "pierwsza" … "dwudziesta" without their endings.
const ORDINAL_STEMS: [&str; 21] = [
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

    #[test]
    fn half_of_the_day_apart_from_the_hour() {
        check(
            "jutro wieczorem o 8 o lekach",
            "2026-12-25T20:00:00",
            "o lekach",
        );
        check(
            "jutro wieczorem o lekach o ósmej",
            "2026-12-25T20:00:00",
            "o lekach",
        );
        check(
            "o 8 jutro wieczorem o lekach",
            "2026-12-25T20:00:00",
            "o lekach",
        );
        check("wieczorem o ósmej", "2026-12-24T20:00:00", "");
        check("wieczorem jutro o 8", "2026-12-25T20:00:00", "");
        check("jutro po południu o trzeciej", "2026-12-25T15:00:00", "");
        check("jutro rano o 8", "2026-12-25T08:00:00", "");
        check("dziś wieczorem o 8", "2026-12-24T20:00:00", "");
        check("tomorrow evening at 8", "2026-12-25T20:00:00", "");
        check("tomorrow in the evening at 8", "2026-12-25T20:00:00", "");
        check("this evening at 8", "2026-12-24T20:00:00", "");
        check(
            "tonight at eight about the tea",
            "2026-12-24T20:00:00",
            "about the tea",
        );
        check("na jutro na 7", "2026-12-25T07:00:00", "");
        check("for tomorrow at 7", "2026-12-25T07:00:00", "");
        // What stands apart from the time belongs to the subject.
        check(
            "o 8 żeby wieczorem zadzwonić",
            "2026-12-25T08:00:00",
            "wieczorem zadzwonić",
        );
        assert_eq!(parse("dziś rano o 8"), None);
    }

    #[test]
    fn hours_of_the_night() {
        check_clock("o 11 w nocy", "23:00");
        check_clock("o jedenastej w nocy", "23:00");
        check_clock("o 2 w nocy", "02:00");
        check_clock("o 12 w nocy", "00:00");
        check_clock("wpół do dwunastej w nocy", "23:30");
        check_clock("kwadrans po dwunastej w nocy", "00:15");
        check_clock("w nocy o 11", "23:00");
        check_clock("at 11 at night", "23:00");
        check_clock("at two at night", "02:00");
        check("dziś w nocy o 2", "2026-12-25T02:00:00", "");
        check("tonight at 11", "2026-12-24T23:00:00", "");
        check("jutro o 11 w nocy", "2026-12-25T23:00:00", "");
    }

    #[test]
    fn days_ahead_keep_the_hour() {
        check("za 3 dni o 8", "2026-12-27T08:00:00", "");
        check(
            "za trzy dni o ósmej o lekach",
            "2026-12-27T08:00:00",
            "o lekach",
        );
        check(
            "za 3 dni o urodzinach o 8 wieczorem",
            "2026-12-27T20:00:00",
            "o urodzinach",
        );
        check("za 3 dni wieczorem o 8", "2026-12-27T20:00:00", "");
        check("o 8 za 3 dni", "2026-12-27T08:00:00", "");
        check(
            "in 3 days at 8 about the pills",
            "2026-12-27T08:00:00",
            "about the pills",
        );
        // Not an hour, so the present one stays.
        check(
            "za 3 dni o pierwszej pomocy",
            "2026-12-27T14:05:20",
            "o pierwszej pomocy",
        );
    }

    #[test]
    fn weeks_ahead_keep_the_hour() {
        check("za tydzień o 8", "2026-12-31T08:00:00", "");
        check(
            "za tydzień o lekach o ósmej wieczorem",
            "2026-12-31T20:00:00",
            "o lekach",
        );
        check("za 2 tygodnie o lekach", "2027-01-07T14:05:20", "o lekach");
        check("za dwa tygodnie o 9", "2027-01-07T09:00:00", "");
        check("za jeden tydzień rano o 9", "2026-12-31T09:00:00", "");
        check("o 9 za pięć tygodni", "2027-01-28T09:00:00", "");
        check("in a week at 8", "2026-12-31T08:00:00", "");
        check(
            "in two weeks about the pills",
            "2027-01-07T14:05:20",
            "about the pills",
        );
        check(
            "in 2 weeks at eight pm to call mom",
            "2027-01-07T20:00:00",
            "call mom",
        );
        // The same hour of the day, also across a clock change.
        assert_eq!(parse("za tydzień").unwrap().delay_s, None);
    }

    /// The 24th is a Thursday.
    #[test]
    fn names_of_the_week() {
        check("w piątek o 9 o lekach", "2026-12-25T09:00:00", "o lekach");
        check(
            "o spotkaniu we wtorek o dziewiątej",
            "2026-12-29T09:00:00",
            "o spotkaniu",
        );
        check("o 9 w środę", "2026-12-30T09:00:00", "");
        check("w sobotę rano o 9", "2026-12-26T09:00:00", "");
        check("w niedzielę wieczorem o 8", "2026-12-27T20:00:00", "");
        check("na poniedziałek na szóstą", "2026-12-28T06:00:00", "");
        check(
            "on Friday at 9 about the pills",
            "2026-12-25T09:00:00",
            "about the pills",
        );
        check(
            "Monday morning at nine to call mom",
            "2026-12-28T09:00:00",
            "call mom",
        );
        // Today: still ahead, or in a week.
        check("w czwartek o 17", "2026-12-24T17:00:00", "");
        check("w czwartek o 9", "2026-12-31T09:00:00", "");
        check("w czwartek o północy", "2026-12-25T00:00:00", "");
        // The coming one, or that of the next calendar week.
        check("w najbliższą sobotę o 9", "2026-12-26T09:00:00", "");
        check("w przyszły piątek o 9", "2027-01-01T09:00:00", "");
        check("next Monday at 9", "2026-12-28T09:00:00", "");
        assert_eq!(parse("w piątek o lekach"), None);
        check("w następną środę o 9", "2026-12-30T09:00:00", "");
        check("w nastepny piatek o 9", "2027-01-01T09:00:00", "");
        check(
            "next Friday at 9 to call mom",
            "2027-01-01T09:00:00",
            "call mom",
        );
        assert_eq!(parse("w przyszły piątek"), None);
        assert_eq!(parse("next Friday"), None);
        // Tomorrow; the Friday is a part of the subject.
        check(
            "jutro o 8 o spotkaniu w piątek",
            "2026-12-25T08:00:00",
            "o spotkaniu w piątek",
        );
    }

    /// The next calendar week starts on Monday the 28th.
    #[test]
    fn a_day_of_a_week_ahead() {
        for text in [
            "za tydzień w piątek o 9",
            "za tydzień w piątek o dziewiątej",
            "za tydzien w piatek o 9 rano",
            "za tydzień o 9 w piątek",
            "o 9 za tydzień w piątek",
            "w piątek za tydzień o 9",
            "in a week on Friday at 9",
            "in a week, Friday at nine",
            "in a week at 9 on Friday",
        ] {
            check(text, "2027-01-01T09:00:00", "");
        }
        check(
            "za tydzień w poniedziałek o 9 o lekach",
            "2026-12-28T09:00:00",
            "o lekach",
        );
        check(
            "za tydzień w niedzielę wieczorem o 8",
            "2027-01-03T20:00:00",
            "",
        );
        check("za dwa tygodnie w środę o 9", "2027-01-06T09:00:00", "");
        check(
            "in two weeks on Monday at 9 about the pills",
            "2027-01-04T09:00:00",
            "about the pills",
        );
        // Like "w piątek" without an hour.
        assert_eq!(parse("za tydzień w piątek o lekach"), None);
        assert_eq!(parse("in a week on Friday"), None);
        // Not beside each other: the Friday is a part of the subject.
        check(
            "za tydzień o 9 o spotkaniu w piątek",
            "2026-12-31T09:00:00",
            "o spotkaniu w piątek",
        );
        // On a Sunday the next week starts tomorrow, on a Monday in seven days.
        let due = |now: &str, text: &str| {
            let r = parse_reminder(text, now.parse().unwrap()).unwrap();
            r.due.to_string()
        };
        for (now, expected) in [
            ("2026-12-27T14:05:20", "2027-01-01T09:00:00"),
            ("2026-12-28T14:05:20", "2027-01-08T09:00:00"),
        ] {
            for text in ["za tydzień w piątek o 9", "next Friday at 9"] {
                assert_eq!(due(now, text), expected, "{now} {text}");
            }
            assert_eq!(due(now, "w piątek o 9"), "2027-01-01T09:00:00");
        }
    }

    /// The next calendar week starts on Monday the 28th.
    #[test]
    fn a_weekday_of_next_week() {
        for text in [
            "w przyszłym tygodniu w piątek o 9",
            "w przyszlym tygodniu w piatek o dziewiatej",
            "w następnym tygodniu w piątek rano o 9",
            "w przyszłym tygodniu o 9 w piątek",
            "o 9 w przyszłym tygodniu w piątek",
            "w piątek w przyszłym tygodniu o 9",
            "w piątek przyszłego tygodnia o 9",
            "w piątek o 9 w przyszłym tygodniu",
            "na przyszły tydzień na piątek na 9",
            "next week on Friday at 9",
            "next week Friday at nine",
            "on Friday next week at 9",
            "Friday next week at 9",
            "at 9 on Friday next week",
            "on Friday at 9 next week",
        ] {
            check(text, "2027-01-01T09:00:00", "");
        }
        check(
            "w następnym tygodniu we wtorek o 9 o lekach",
            "2026-12-29T09:00:00",
            "o lekach",
        );
        check(
            "w przyszłym tygodniu o lekach w piątek o 9",
            "2027-01-01T09:00:00",
            "o lekach",
        );
        check(
            "next week on Monday in the evening at 8 to call mom",
            "2026-12-28T20:00:00",
            "call mom",
        );
        // The date says more.
        check(
            "w przyszłym tygodniu 31 grudnia o 9",
            "2026-12-31T09:00:00",
            "",
        );
        // Any day of it: she asks.
        for text in [
            "w przyszłym tygodniu o 9",
            "o 9 w przyszłym tygodniu o lekach",
            "w przyszłym tygodniu o lekach o 9",
            "w przyszłym tygodniu",
            "w przyszłym tygodniu w piątek",
            "next week at 9",
            "next week on Friday",
        ] {
            assert_eq!(parse(text), None, "{text}");
        }
        // A part of the subject.
        for (text, subject) in [
            (
                "jutro o 8 o spotkaniu w przyszłym tygodniu",
                "o spotkaniu w przyszłym tygodniu",
            ),
            (
                "jutro o 8 o spotkaniu w piątek w przyszłym tygodniu",
                "o spotkaniu w piątek w przyszłym tygodniu",
            ),
            (
                "o 8 o spotkaniu w przyszłym tygodniu",
                "o spotkaniu w przyszłym tygodniu",
            ),
            ("tomorrow at 8 to plan next week", "plan next week"),
        ] {
            check(text, "2026-12-25T08:00:00", subject);
        }
        check(
            "za 10 minut o spotkaniu w przyszłym tygodniu",
            "2026-12-24T14:15:20",
            "o spotkaniu w przyszłym tygodniu",
        );
    }

    // -- Calendar dates --------------------------------------------------------

    #[test]
    fn polish_dates() {
        for text in [
            "31 grudnia o 9",
            "31 Grudnia o dziewiątej",
            "trzydziestego pierwszego grudnia o dziewiątej",
            "na 31 grudnia na dziewiątą",
            "na dzień 31 grudnia na 9",
            "w dniu 31 grudnia o 9",
            "o 9 31 grudnia",
            "o dziewiątej 31 grudnia",
            "o dziewiątej trzydziestego pierwszego grudnia",
            "31 grudnia 2026 o 9",
            "31 grudnia 2026 roku o 9",
            "31.12 o 9",
            "31.12.2026 o 9",
            "31.12.26 o 9",
            "na 31.12 na 9",
            "w czwartek 31 grudnia o 9",
            "31 grudnia w czwartek o 9",
            "za tydzień 31 grudnia o 9",
        ] {
            check(text, "2026-12-31T09:00:00", "");
        }
        check(
            "31 grudnia o dziewiątej o lekach",
            "2026-12-31T09:00:00",
            "o lekach",
        );
        check(
            "o lekach trzydziestego pierwszego grudnia o dziewiątej",
            "2026-12-31T09:00:00",
            "o lekach",
        );
        check(
            "dnia 3 lutego o 18:30 o lekarzu",
            "2027-02-03T18:30:00",
            "o lekarzu",
        );
        check("3.02 o 8", "2027-02-03T08:00:00", "");
        check("3.02 o lekach o ósmej", "2027-02-03T08:00:00", "o lekach");
        check("dnia 3.2 o 8", "2027-02-03T08:00:00", "");
        check("pierwszego stycznia na ósmą", "2027-01-01T08:00:00", "");
        check("na pierwszego stycznia na ósmą", "2027-01-01T08:00:00", "");
        check("5 stycznia rano o 8", "2027-01-05T08:00:00", "");
        check("5 stycznia wieczorem o 8", "2027-01-05T20:00:00", "");
        check("o 8 wieczorem 5 stycznia", "2027-01-05T20:00:00", "");
        check(
            "dwudziestego piątego września o wpół do ósmej o urodzinach",
            "2027-09-25T07:30:00",
            "o urodzinach",
        );
        check("5 stycznia w południe", "2027-01-05T12:00:00", "");
        check("5 stycznia 2028 roku o 8", "2028-01-05T08:00:00", "");
    }

    #[test]
    fn english_dates() {
        for text in [
            "on December 31st at 9",
            "December 31 at nine",
            "on December the 31st at 9",
            "on the 31st of December at 9",
            "on the thirty-first of December at 9",
            "31 December at 9",
            "for December 31st at 9",
            "at 9 on December 31st",
            "at nine on the thirty first of December",
            "on Thursday, December 31st, at 9",
            "Thursday the 31st of December at 9",
            "on December 31st, 2026 at 9",
        ] {
            check(text, "2026-12-31T09:00:00", "");
        }
        check(
            "on the 3rd of February at 6 pm about the pills",
            "2027-02-03T18:00:00",
            "about the pills",
        );
        check("January fifth at nine", "2027-01-05T09:00:00", "");
        check(
            "to call mom on January twenty-second in the evening at eight",
            "2027-01-22T20:00:00",
            "call mom",
        );
        check("on May 1st at 9", "2027-05-01T09:00:00", "");
    }

    #[test]
    fn every_day_and_month_in_polish_words() {
        const DAYS: &str = "pierwszego drugiego trzeciego czwartego piątego szóstego \
            siódmego ósmego dziewiątego dziesiątego jedenastego dwunastego trzynastego \
            czternastego piętnastego szesnastego siedemnastego osiemnastego \
            dziewiętnastego dwudziestego";
        const MONTHS: &str = "stycznia lutego marca kwietnia maja czerwca lipca sierpnia \
            września października listopada grudnia";
        let ones: Vec<&str> = DAYS.split_whitespace().collect();
        let mut days: Vec<String> = ones.iter().map(ToString::to_string).collect();
        days.extend(ones[..9].iter().map(|d| format!("dwudziestego {d}")));
        days.push("trzydziestego".into());
        days.push("trzydziestego pierwszego".into());
        assert_eq!(days.len(), 31);
        let now = "2026-12-31T23:00:00".parse().unwrap();
        let due = |text: &str| parse_reminder(text, now).map(|r| (r.due.to_string(), r.text));
        for (i, day) in days.iter().enumerate() {
            let expected = Some((format!("2027-01-{:02}T09:00:00", i + 1), String::new()));
            let text = format!("{day} stycznia o dziewiątej");
            assert_eq!(due(&text), expected, "{text}");
            let plain: String = text.chars().map(without_diacritic).collect();
            assert_eq!(due(&plain), expected, "{plain}");
        }
        for (i, month) in MONTHS.split_whitespace().enumerate() {
            let expected = Some((format!("2027-{:02}-05T09:00:00", i + 1), String::new()));
            for month in [
                month.to_string(),
                month.chars().map(without_diacritic).collect(),
            ] {
                assert_eq!(due(&format!("5 {month} o 9")), expected, "{month}");
            }
        }
    }

    #[test]
    fn a_date_is_its_next_occurrence() {
        check("24 grudnia o 17", "2026-12-24T17:00:00", "");
        check("24 grudnia o 9", "2027-12-24T09:00:00", "");
        check("December 24th at 9", "2027-12-24T09:00:00", "");
        check("23 grudnia o 17", "2027-12-23T17:00:00", "");
        // The night that is coming, as in "dziś w nocy o 2".
        check("24 grudnia o północy", "2026-12-25T00:00:00", "");
        check("29 lutego o 9", "2028-02-29T09:00:00", "");
        check("on February 29th at 9", "2028-02-29T09:00:00", "");
        // Across a century that is no leap year.
        let late = "2096-03-01T10:00:00".parse().unwrap();
        assert_eq!(
            parse_reminder("29 lutego o 9", late)
                .unwrap()
                .due
                .to_string(),
            "2104-02-29T09:00:00"
        );
        assert_eq!(parse("31 grudnia o 9").unwrap().delay_s, None);
    }

    #[test]
    fn a_date_that_cannot_be_is_no_time() {
        for text in [
            "30 lutego o 9",
            "trzydziestego lutego o dziewiątej",
            "31.02 o 9",
            "31 kwietnia o 9",
            "32 grudnia o 9",
            "trzydziestego drugiego grudnia o 9",
            "0 stycznia o 9",
            "dnia 3.13 o 9",
            "29 lutego 2027 o 9",
            "on February 30th at 9",
            "on the thirty-second of December at 9",
            // Past.
            "5 stycznia 2026 o 9",
            // Without an hour, like "jutro".
            "31 grudnia",
            "pierwszego stycznia o lekach",
            "na 5 stycznia",
            "on January 5th",
            "for 5 January",
        ] {
            assert_eq!(parse(text), None, "{text}");
        }
    }

    #[test]
    fn a_date_that_belongs_to_the_subject() {
        for (text, subject) in [
            ("jutro o 8 o spotkaniu 31 grudnia", "o spotkaniu 31 grudnia"),
            (
                "o bilecie na 31 grudnia jutro o 8",
                "o bilecie na 31 grudnia",
            ),
            ("o 8 zapłacić do 31 grudnia", "zapłacić do 31 grudnia"),
            (
                "o 8 zapłacić do dnia trzydziestego pierwszego grudnia",
                "zapłacić do dnia trzydziestego pierwszego grudnia",
            ),
            (
                "o spotkaniu na ulicy 3 Maja o 8",
                "o spotkaniu na ulicy 3 Maja",
            ),
            (
                "at 8 to pay before the 31st of December",
                "pay before the 31st of December",
            ),
            ("o 8 kupić 2.05 kg mąki", "kupić 2.05 kg mąki"),
        ] {
            check(text, "2026-12-25T08:00:00", subject);
        }
        // An hour, not the 8th of October.
        check("na 8.10 o lekach", "2026-12-25T08:10:00", "o lekach");
        check("o 8.10", "2026-12-25T08:10:00", "");
        check(
            "o godzinie 8.10 o lekach",
            "2026-12-25T08:10:00",
            "o lekach",
        );
    }

    #[test]
    fn a_month_in_the_nominative() {
        for text in [
            "31 grudzień o 9",
            "31 grudzien o 9",
            "trzydziesty pierwszy grudzień o dziewiątej",
            "na 31 grudzień na dziewiątą",
            "o dziewiątej 31 grudzień",
        ] {
            check(text, "2026-12-31T09:00:00", "");
        }
        const MONTHS: &str = "styczeń luty marzec kwiecień maj czerwiec lipiec sierpień \
            wrzesień październik listopad grudzień";
        for (i, month) in MONTHS.split_whitespace().enumerate() {
            let due = parse(&format!("5 {month} o 9")).map(|r| r.due.to_string());
            let expected = format!("2027-{:02}-05T09:00:00", i + 1);
            assert_eq!(due, Some(expected), "{month}");
        }
        check(
            "o 8 zapłacić do 31 grudzień",
            "2026-12-25T08:00:00",
            "zapłacić do 31 grudzień",
        );
        assert_eq!(parse("30 luty o 9"), None);
    }

    #[test]
    fn a_day_without_its_month() {
        for text in [
            "pierwszego o 9",
            "na pierwszego na dziewiątą",
            "dnia pierwszego o 9",
            "o 9 pierwszego",
            "o dziewiątej pierwszego",
            "1-go o 9",
            "w piątek pierwszego o 9",
            "pierwszego w piątek o 9",
            "on the 1st at 9",
            "on the first at nine",
            "the 1st at 9",
            "at 9 on the 1st",
            "for the 1st at 9",
            "on Friday the 1st at 9",
        ] {
            check(text, "2027-01-01T09:00:00", "");
        }
        check("pierwszego o lekach o 9", "2027-01-01T09:00:00", "o lekach");
        check(
            "pierwszego zapłacić czynsz o 9",
            "2027-01-01T09:00:00",
            "zapłacić czynsz",
        );
        check(
            "on the 1st at 9 to pay the rent",
            "2027-01-01T09:00:00",
            "pay the rent",
        );
        check("dwudziestego piątego o 9", "2026-12-25T09:00:00", "");
        check(
            "dwudziestego piatego wieczorem o 8",
            "2026-12-25T20:00:00",
            "",
        );
        // Today, while the hour is ahead.
        check("dwudziestego czwartego o 17", "2026-12-24T17:00:00", "");
        check("dwudziestego czwartego o 9", "2027-01-24T09:00:00", "");
        // The next month that has such a day.
        let late = "2027-01-31T14:00:00".parse().unwrap();
        for text in ["trzydziestego pierwszego o 9", "on the 31st at 9"] {
            let due = parse_reminder(text, late).unwrap().due.to_string();
            assert_eq!(due, "2027-03-31T09:00:00", "{text}");
        }
        for text in ["trzydziestego drugiego o 9", "pierwszego", "on the 1st"] {
            assert_eq!(parse(text), None, "{text}");
        }
    }

    #[test]
    fn a_number_that_is_not_a_day() {
        for (text, subject) in [
            ("o 8 5", "5"),
            ("5 o 8", "5"),
            ("o 8 5 tabletek", "5 tabletek"),
            ("o 8 zapłacić do pierwszego", "zapłacić do pierwszego"),
            (
                "o 8 zapłacić czynsz przed pierwszym",
                "zapłacić czynsz przed pierwszym",
            ),
            (
                "o wizycie drugiego dziecka o 8",
                "o wizycie drugiego dziecka",
            ),
            (
                "o spotkaniu na Jana Pawła Drugiego o 8",
                "o spotkaniu na Jana Pawła Drugiego",
            ),
            (
                "o spotkaniu na ulicy pierwszego maja o 8",
                "o spotkaniu na ulicy pierwszego maja",
            ),
            ("at 8 to pay by the 31st", "pay by the 31st"),
            (
                "at 8 to pay by December the 31st",
                "pay by December the 31st",
            ),
            (
                "at 8 to clean on the first floor",
                "clean on the first floor",
            ),
            ("to call the second in line at 8", "call the second in line"),
            // Named beside the hour, tomorrow wins.
            ("o wizycie pierwszego jutro o 8", "o wizycie pierwszego"),
        ] {
            check(text, "2026-12-25T08:00:00", subject);
        }
    }

    // -- A day without an hour ---------------------------------------------------

    #[test]
    fn a_day_without_an_hour() {
        for (text, day, rest) in [
            ("na 31 grudnia", "2026-12-31", ""),
            ("na 31 grudzień", "2026-12-31", ""),
            ("na trzydziestego pierwszego", "2026-12-31", ""),
            ("na jutro", "2026-12-25", ""),
            ("na dziś", "2026-12-24", ""),
            ("na pojutrze o lekach", "2026-12-26", "o lekach"),
            ("o lekach na jutro", "2026-12-25", "o lekach"),
            ("na piątek", "2026-12-25", ""),
            ("na piatek", "2026-12-25", ""),
            ("w środę o praniu", "2026-12-30", "o praniu"),
            ("w przyszły piątek", "2027-01-01", ""),
            ("za tydzień w piątek", "2027-01-01", ""),
            ("w przyszłym tygodniu w piątek", "2027-01-01", ""),
            ("na 24 grudnia", "2026-12-24", ""),
            ("na 23 grudnia", "2027-12-23", ""),
            ("29 lutego", "2028-02-29", ""),
            ("w czwartek", "2026-12-24", ""),
            ("za 3 dni", "2026-12-27", ""),
            ("za tydzień o lekach", "2026-12-31", "o lekach"),
            ("for tomorrow", "2026-12-25", ""),
            ("on Friday", "2026-12-25", ""),
            ("for December 31st", "2026-12-31", ""),
            ("on the 1st about the rent", "2027-01-01", "about the rent"),
            ("next week on Friday", "2027-01-01", ""),
            // Of two days the one at the end, as before an hour.
            (
                "o bilecie na 31 grudnia jutro",
                "2026-12-25",
                "o bilecie na 31 grudnia",
            ),
        ] {
            let got = parse_reminder_day(text, NOW.parse().unwrap());
            let expected = ReminderDay {
                day: day.into(),
                window: None,
                text: rest.into(),
            };
            assert_eq!(got, Some(expected), "{text}");
        }
        for text in [
            "",
            "o lekach",
            // An hour was named, also one that cannot be.
            "jutro o 8",
            "o 8",
            "dziś o 8",
            "30 lutego o 9",
            "za 10 minut",
            "za 3 dni i 10 minut",
            // No day.
            "30 lutego",
            "5 stycznia 2026",
            "w przyszłym tygodniu",
            "o fakturze do 31 grudnia",
            "o spotkaniu na ulicy 3 Maja",
        ] {
            let got = parse_reminder_day(text, NOW.parse().unwrap());
            assert_eq!(got, None, "{text}");
        }
    }

    /// `from`, `to` and the rest of `text`, said at `now`.
    #[track_caller]
    fn check_part(now: &str, text: &str, part: DayPart, day: &str, window: (&str, &str)) {
        let rest = if text.contains("lekach") {
            "o lekach"
        } else {
            ""
        };
        let expected = ReminderDay {
            day: day.into(),
            window: Some(DayWindow {
                part,
                from: window.0.parse().unwrap(),
                to: window.1.parse().unwrap(),
            }),
            text: rest.into(),
        };
        let got = parse_reminder_day(text, now.parse().unwrap());
        assert_eq!(got, Some(expected), "{now} {text}");
    }

    /// The 24th is a Thursday, five past two in the afternoon.
    #[test]
    fn a_part_of_a_day() {
        use DayPart::{Afternoon, Evening, Morning, Night, Noon, Tonight};
        for (part, day, from, to, texts) in [
            (
                Morning,
                "2026-12-25",
                "2026-12-25T05:00",
                "2026-12-25T12:00",
                &[
                    "na jutro rano",
                    "na jutro na rano",
                    "na jutro z rana o lekach",
                    "o lekach na jutro rano",
                    "na jutro o lekach rano",
                    "rano jutro",
                    "jutro przed południem",
                    "jutro przed poludniem",
                    "w piątek rano",
                    "piątek rano",
                    "na 25 grudnia rano",
                    "for tomorrow morning",
                    "tomorrow in the morning",
                    "in the morning on Friday",
                    "Friday morning",
                    "on December 25th in the morning",
                    // A part alone, and it has passed today.
                    "rano",
                    "na rano",
                    "o lekach rano",
                    "rano o lekach",
                    "in the morning",
                    "for the morning",
                ][..],
            ),
            (
                Noon,
                "2026-12-25",
                "2026-12-25T11:00",
                "2026-12-25T14:00",
                &[
                    "na jutro w południe",
                    "jutro o lekach w południe",
                    "tomorrow at noon",
                    "tomorrow noon",
                ],
            ),
            (
                Afternoon,
                "2026-12-24",
                "2026-12-24T12:00",
                "2026-12-24T18:00",
                &[
                    "na dziś po południu",
                    "dzisiaj po poludniu",
                    "po południu",
                    "na popołudnie",
                    "popołudniu o lekach",
                    "this afternoon",
                    "for this afternoon",
                    "in the afternoon",
                ],
            ),
            (
                Evening,
                "2026-12-24",
                "2026-12-24T18:00",
                "2026-12-24T23:00",
                &[
                    "na dziś wieczorem",
                    "wieczorem",
                    "na wieczór",
                    "o lekach wieczorem",
                    "this evening",
                    "w czwartek wieczorem",
                ],
            ),
            (
                Night,
                "2026-12-24",
                "2026-12-24T22:00",
                "2026-12-25T05:00",
                &["w nocy", "na dziś w nocy", "na noc", "at night"],
            ),
            (
                Tonight,
                "2026-12-24",
                "2026-12-24T18:00",
                "2026-12-25T05:00",
                &["tonight", "for tonight"],
            ),
            (
                Night,
                "2026-12-31",
                "2026-12-31T22:00",
                "2027-01-01T05:00",
                &["na 31 grudnia w nocy", "za tydzień w nocy", "31.12 w nocy"],
            ),
            (
                Evening,
                "2027-01-01",
                "2027-01-01T18:00",
                "2027-01-01T23:00",
                &[
                    "w przyszły piątek wieczorem",
                    "w piątek wieczorem w przyszłym tygodniu",
                    "za tydzień w piątek wieczorem",
                    "next week on Friday in the evening",
                    "na pierwszego wieczorem",
                ],
            ),
        ] {
            for text in texts {
                check_part(NOW, text, part, day, (from, to));
            }
        }
        // To list them the whole sentence is read.
        for (text, part, day) in [
            ("co mam na dziś wieczorem", Evening, "2026-12-24"),
            ("jakie mam przypomnienia na rano?", Morning, "2026-12-25"),
            (
                "what reminders do I have Friday morning",
                Morning,
                "2026-12-25",
            ),
            ("what reminders do I have tonight", Tonight, "2026-12-24"),
        ] {
            let got = parse_reminder_day(text, NOW.parse().unwrap()).unwrap();
            assert_eq!(got.window.map(|w| w.part), Some(part), "{text}");
            assert_eq!(got.day, day, "{text}");
        }
    }

    #[test]
    fn a_part_of_the_day_that_has_passed() {
        use DayPart::{Evening, Morning, Night, Noon, Tonight};
        let morning = |day: &str| (format!("{day}T05:00"), format!("{day}T12:00"));
        for (now, text, day) in [
            // Said to be today, so it is, as in "dziś rano o 8".
            (NOW, "na dziś rano", "2026-12-24"),
            (NOW, "this morning", "2026-12-24"),
            // The next one, as in "w czwartek o 9" and "24 grudnia o 9".
            (NOW, "w czwartek rano", "2026-12-31"),
            (NOW, "24 grudnia rano", "2027-12-24"),
            ("2026-12-24T11:59:59", "rano", "2026-12-24"),
            ("2026-12-24T11:59:59", "w czwartek rano", "2026-12-24"),
            ("2026-12-24T12:00:00", "rano", "2026-12-25"),
        ] {
            let (from, to) = morning(day);
            check_part(now, text, Morning, day, (&from, &to));
        }
        check_part(
            "2026-12-24T23:10:00",
            "wieczorem",
            Evening,
            "2026-12-25",
            ("2026-12-25T18:00", "2026-12-25T23:00"),
        );
        check_part(
            NOW,
            "dziś w południe",
            Noon,
            "2026-12-24",
            ("2026-12-24T11:00", "2026-12-24T14:00"),
        );
        // At one the night of yesterday goes on; at five it is over.
        for (now, from, to) in [
            ("2026-12-24T01:00:00", "2026-12-23", "2026-12-24"),
            ("2026-12-24T04:59:59", "2026-12-23", "2026-12-24"),
            ("2026-12-24T05:00:00", "2026-12-24", "2026-12-25"),
            ("2026-12-24T23:30:00", "2026-12-24", "2026-12-25"),
        ] {
            for (text, part, hour) in [
                ("w nocy", Night, 22),
                ("dziś w nocy", Night, 22),
                ("tonight", Tonight, 18),
            ] {
                let window = (format!("{from}T{hour}:00"), format!("{to}T05:00"));
                check_part(now, text, part, "2026-12-24", (&window.0, &window.1));
            }
        }
        check_part(
            "2026-12-24T01:00:00",
            "jutro w nocy",
            Night,
            "2026-12-25",
            ("2026-12-25T22:00", "2026-12-26T05:00"),
        );
    }

    #[test]
    fn a_part_of_the_day_that_is_none() {
        for text in [
            // An hour was named.
            "jutro rano o 8",
            "o 2 w nocy",
            "o północy",
            "w południe",
            "at noon",
            // No day.
            "30 lutego rano",
            "w przyszłym tygodniu rano",
            "żeby wieczorem zadzwonić",
            "to buy the evening paper",
        ] {
            let got = parse_reminder_day(text, NOW.parse().unwrap());
            assert_eq!(got, None, "{text}");
        }
        let noon = parse_reminder_day("jutro o obiedzie w południe z mamą", NOW.parse().unwrap());
        let noon = noon.unwrap();
        assert_eq!(noon.window.map(|w| w.part), Some(DayPart::Noon));
        assert_eq!(noon.text, "o obiedzie z mamą");
        // A subject that says "evening" itself.
        let day = parse_reminder_day("na jutro żeby wieczorem zadzwonić", NOW.parse().unwrap());
        let day = day.unwrap();
        assert_eq!((day.window, &*day.text), (None, "wieczorem zadzwonić"));
    }

    // -- A part of the day as the time of a reminder -----------------------------

    #[track_caller]
    fn check_at(now: &str, utterance: &str, expected: Option<(&str, &str)>) {
        let got = parse_reminder(utterance, now.parse().unwrap());
        let got = got.map(|r| (r.due.to_string(), r.text));
        let expected = expected.map(|(due, text)| (format!("{due}:00"), text.to_string()));
        assert_eq!(got, expected, "{now} {utterance}");
    }

    #[test]
    fn a_part_of_the_day_has_a_usual_hour() {
        for (text, due, subject) in [
            ("jutro rano o lekach", "2026-12-25T08:00", "o lekach"),
            ("o lekach jutro z rana", "2026-12-25T08:00", "o lekach"),
            ("jutro o lekach rano", "2026-12-25T08:00", "o lekach"),
            ("jutro przed południem", "2026-12-25T08:00", ""),
            ("obudź mnie jutro rano", "2026-12-25T08:00", ""),
            (
                "tomorrow morning to call mom",
                "2026-12-25T08:00",
                "call mom",
            ),
            (
                "jutro w południe o obiedzie",
                "2026-12-25T12:00",
                "o obiedzie",
            ),
            ("na jutro na południe", "2026-12-25T12:00", ""),
            ("tomorrow noon", "2026-12-25T12:00", ""),
            ("jutro po południu o praniu", "2026-12-25T15:00", "o praniu"),
            ("tomorrow afternoon", "2026-12-25T15:00", ""),
            ("jutro wieczorem o lekach", "2026-12-25T19:00", "o lekach"),
            ("tomorrow in the evening", "2026-12-25T19:00", ""),
            ("jutro w nocy", "2026-12-25T22:00", ""),
            ("tomorrow night", "2026-12-25T22:00", ""),
            ("tonight about the tea", "2026-12-24T20:00", "about the tea"),
            // Days, weekdays and dates.
            (
                "dziś wieczorem o herbacie",
                "2026-12-24T19:00",
                "o herbacie",
            ),
            ("this evening", "2026-12-24T19:00", ""),
            ("dziś w nocy", "2026-12-24T22:00", ""),
            ("w piątek rano o lekach", "2026-12-25T08:00", "o lekach"),
            ("piątek rano", "2026-12-25T08:00", ""),
            ("on Friday in the evening", "2026-12-25T19:00", ""),
            ("w przyszły piątek wieczorem", "2027-01-01T19:00", ""),
            ("za tydzień w piątek rano", "2027-01-01T08:00", ""),
            ("w przyszłym tygodniu w piątek rano", "2027-01-01T08:00", ""),
            ("31 grudnia wieczorem o balu", "2026-12-31T19:00", "o balu"),
            ("5 stycznia rano", "2027-01-05T08:00", ""),
            ("pierwszego rano o czynszu", "2027-01-01T08:00", "o czynszu"),
            ("on December 31st in the evening", "2026-12-31T19:00", ""),
            // Not the present hour.
            ("za 3 dni rano o lekach", "2026-12-27T08:00", "o lekach"),
            ("za tydzień wieczorem", "2026-12-31T19:00", ""),
            // A number of something is no hour.
            ("jutro rano 2 tabletki", "2026-12-25T08:00", "2 tabletki"),
            (
                "jutro rano pierwsza dawka",
                "2026-12-25T08:00",
                "pierwsza dawka",
            ),
        ] {
            check_at(NOW, text, Some((due, subject)));
        }
        assert_eq!(parse("jutro rano").unwrap().delay_s, None);
        assert_eq!(
            reminder_keys(&parse("jutro rano o lekach").unwrap().text),
            ["lek"]
        );
    }

    #[test]
    fn a_part_alone_is_the_next_one() {
        for (now, text, due) in [
            ("2026-12-24T07:59:59", "rano", "2026-12-24T08:00"),
            ("2026-12-24T08:00:00", "rano", "2026-12-25T08:00"),
            ("2026-12-24T14:59:00", "po południu", "2026-12-24T15:00"),
            ("2026-12-24T15:00:00", "po południu", "2026-12-25T15:00"),
            ("2026-12-24T18:59:00", "wieczorem", "2026-12-24T19:00"),
            // The evening goes on, its hour has passed.
            ("2026-12-24T19:30:00", "wieczorem", "2026-12-25T19:00"),
            ("2026-12-24T21:59:00", "w nocy", "2026-12-24T22:00"),
            ("2026-12-24T22:30:00", "w nocy", "2026-12-25T22:00"),
            // In the small hours too, and with "dziś".
            ("2026-12-24T01:00:00", "w nocy", "2026-12-24T22:00"),
            ("2026-12-24T01:00:00", "dziś w nocy", "2026-12-24T22:00"),
            ("2026-12-24T01:00:00", "jutro w nocy", "2026-12-25T22:00"),
            ("2026-12-24T01:00:00", "tonight", "2026-12-24T20:00"),
        ] {
            check_at(now, text, Some((due, "")));
        }
        check("wieczorem o herbacie", "2026-12-24T19:00:00", "o herbacie");
        check(
            "wieczorem zadzwonić do mamy",
            "2026-12-24T19:00:00",
            "zadzwonić do mamy",
        );
    }

    #[test]
    fn a_usual_hour_that_has_passed() {
        // Said to be today: she asks.
        for (now, text) in [
            ("2026-12-24T10:00:00", "dziś rano"),
            ("2026-12-24T10:00:00", "this morning"),
            (NOW, "dziś rano o lekach"),
            ("2026-12-24T16:00:00", "dziś po południu"),
            ("2026-12-24T19:30:00", "dziś wieczorem"),
            ("2026-12-24T22:30:00", "dziś w nocy"),
            ("2026-12-24T20:30:00", "tonight"),
        ] {
            check_at(now, text, None);
        }
        // The next one, as in "w czwartek o 8" and "24 grudnia o 8".
        let nine = "2026-12-24T09:00:00";
        for text in ["w czwartek rano", "w czwartek o 8"] {
            check_at(nine, text, Some(("2026-12-31T08:00", "")));
        }
        for text in ["24 grudnia rano", "24 grudnia o 8"] {
            check_at(nine, text, Some(("2027-12-24T08:00", "")));
        }
        check_at(nine, "w czwartek wieczorem", Some(("2026-12-24T19:00", "")));
    }

    #[test]
    fn a_named_hour_wins_over_the_usual_one() {
        check("jutro rano o 7", "2026-12-25T07:00:00", "");
        check("wieczorem o 8", "2026-12-24T20:00:00", "");
        check(
            "za 10 minut o lekach na wieczór",
            "2026-12-24T14:15:20",
            "o lekach na wieczór",
        );
        for text in [
            // An hour, but not one that is understood: she asks.
            "jutro 7 rano",
            "jutro siódma rano",
            "jutro rano 7",
            "jutro rano siódma trzydzieści o lekach",
            "jutro rano 7:30 o lekach",
            "jutro o lekach 7:30 rano",
            "jutro rano o 25",
            "7 rano",
            "tomorrow morning seven",
            // The part belongs to the subject.
            "żeby wieczorem zadzwonić",
            "jutro żeby wieczorem zadzwonić",
            "to buy the evening paper",
            // No day.
            "30 lutego rano",
            "w przyszłym tygodniu rano",
            "na południe",
            "jutro",
        ] {
            assert_eq!(parse(text), None, "{text}");
        }
    }

    /// For cancelling the part stays a window, and it holds what the same words set.
    #[test]
    fn the_same_words_find_what_they_set() {
        for part in [
            "rano",
            "w południe",
            "po południu",
            "wieczorem",
            "w nocy",
            "in the morning",
            "at noon",
        ] {
            for day in ["jutro", "w piątek", "31 grudnia"] {
                let text = format!("{day} {part}");
                let due = parse(&text).unwrap().due;
                let window = parse_reminder_day(&text, NOW.parse().unwrap())
                    .unwrap()
                    .window;
                let window = window.unwrap();
                assert!(window.from <= due && due < window.to, "{text}");
            }
        }
    }

    #[test]
    fn date_words_are_not_keys() {
        let keys = |text: &str| reminder_keys(&parse(text).unwrap().text);
        for text in [
            "o lekach trzydziestego pierwszego grudnia o dziewiątej",
            "dnia 3.02.2027 o 8 o lekach",
            "za tydzień w piątek o 9 o lekach",
            "w przyszłym tygodniu w piątek o 9 o lekach",
            "31 grudzień o 9 o lekach",
            "pierwszego o 9 o lekach",
        ] {
            assert_eq!(keys(text), ["lek"], "{text}");
        }
        assert_eq!(keys("on the 3rd of February at 6 pm the pills"), ["pill"]);
    }

    // -- Keys of a subject -----------------------------------------------------

    #[test]
    fn keys_ignore_polish_endings() {
        for (a, b) in [
            ("o herbacie", "mam kupić herbatę"),
            ("o lekach", "wziąć leki"),
            ("o praniu", "wyjąć pranie"),
            ("o książce", "oddać książkę"),
            ("o ksiazce", "oddać książkę"),
            ("o urodzinach", "urodziny mamy"),
            ("o aptece", "iść do apteki"),
            ("about the pill", "take my pills"),
        ] {
            let of_b = reminder_keys(b);
            let shared = reminder_keys(a).iter().filter(|k| of_b.contains(k)).count();
            assert_eq!(shared, 1, "{a} / {b}");
        }
    }

    #[test]
    fn keys_tell_similar_words_apart() {
        for (a, b) in [("o lekach", "o lekarzu"), ("o praniu", "o pracy")] {
            let of_b = reminder_keys(b);
            assert!(
                !reminder_keys(a).iter().any(|k| of_b.contains(k)),
                "{a} / {b}"
            );
        }
    }

    #[test]
    fn keys_are_the_words_that_say_something() {
        assert_eq!(
            reminder_keys("o zielonej herbacie, o herbatę"),
            ["zielon", "herbac"]
        );
        assert_eq!(reminder_keys("Mom's 2 pills"), ["mom", "2", "pill"]);
        assert!(reminder_keys("o tym").is_empty());
        assert!(reminder_keys("about the").is_empty());
        assert!(reminder_keys(" , ").is_empty());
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
