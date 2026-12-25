"""When a reminder is due, as Jessica says it: "09:00" today, else with its day —
"jutro o 09:00", "w piątek o 09:00", "31 grudnia o 09:00". The words are in
``configs/phrases.yaml``.
"""

from __future__ import annotations

from datetime import datetime

from blazend.i18n import msg, table


def spoken_due(due: datetime, now: datetime, lang: str) -> str:
    """The day is counted in calendar dates. A weekday names one of the next six days:
    the seventh has today's name."""
    clock = due.strftime("%H:%M")
    days = (due.date() - now.date()).days
    if days == 0:
        return clock
    if days == 1:
        return msg("reminder.at_tomorrow", lang, time=clock)
    if days == 2:
        return msg("reminder.at_day_after_tomorrow", lang, time=clock)
    if 2 < days <= 6:
        return msg("reminder.at_weekday", lang, day=table("on_days", due.weekday(), lang), time=clock)
    return msg("reminder.at_date", lang, day=due.day, month=table("months", due.month, lang), time=clock)


def reminder_lead(category: str, due: datetime, now: datetime, lang: str) -> str:
    """The start of a confirmation: "Przypomnę Ci o 09:00", "Przypomnę Ci jutro o 09:00"."""
    key = {"alarm": "reminder.lead_alarm", "event": "reminder.lead_event"}.get(category, "reminder.lead_default")
    when = spoken_due(due, now, lang)
    if due.date() == now.date():
        return msg(key, lang, time=when)
    return msg(f"{key}_day", lang, when=when)
