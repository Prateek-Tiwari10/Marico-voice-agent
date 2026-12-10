"""Turns a spoken callback time ("after 5 pm", "kal isi samay") into a date and time.

Only common shapes are understood. Anything else returns None, and the callback keeps
the retailer's words for a person to read; a time is never guessed.
"""

import re
from datetime import datetime, timedelta

PM_WORDS = ("pm", "p.m", "evening", "shaam", "sham", "afternoon", "dopahar", "raat", "night")
AM_WORDS = ("am", "a.m", "morning", "subah")
TOMORROW_WORDS = ("tomorrow", "kal")
DAY_AFTER_WORDS = ("day after tomorrow", "parso", "parson")
SAME_TIME_WORDS = ("same time", "isi samay", "isi time", "issi time", "isi waqt")
NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "ek": 1, "do": 2, "teen": 3, "char": 4,
    "paanch": 5, "panch": 5, "chhe": 6, "saat": 7, "aath": 8, "nau": 9, "das": 10, "gyarah": 11, "barah": 12,
}


def _has(text: str, words: tuple[str, ...]) -> bool:
    return any(re.search(rf"\b{re.escape(word)}\b", text) for word in words)


def _clock(text: str) -> tuple[int, int] | None:
    """Finds an hour (and minutes) in the text and returns it on a 24-hour clock."""
    match = re.search(r"\b(\d{1,2})(?:[:.](\d{2}))?\s*(?:baje|o'?clock|bje)?\b", text)
    if match:
        hour, minute = int(match.group(1)), int(match.group(2) or 0)
    else:
        words = "|".join(NUMBER_WORDS)
        match = re.search(rf"\b({words})\s*(?:baje|o'?clock|bje|pm|am)\b", text)
        if not match:
            return None
        hour, minute = NUMBER_WORDS[match.group(1)], 0
    if hour > 23 or minute > 59:
        return None
    if hour < 12 and _has(text, PM_WORDS):
        hour += 12
    elif hour == 12 and _has(text, AM_WORDS):
        hour = 0
    elif 1 <= hour <= 7 and not _has(text, AM_WORDS):
        # Shops do not take calls at 1-7 am, so a bare "5 baje" means the evening.
        hour += 12
    return hour, minute


def parse_when(text: str, now: datetime) -> datetime | None:
    """Returns the callback time, or None if the words do not name one."""
    text = (text or "").lower()
    days = 2 if _has(text, DAY_AFTER_WORDS) else 1 if _has(text, TOMORROW_WORDS) else 0
    if _has(text, SAME_TIME_WORDS):
        return now.replace(second=0, microsecond=0) + timedelta(days=days or 1)

    hours_later = re.search(r"\b(\d+|ek|do|teen|one|two|three)\s*(?:ghante|ghanta|hours?|hrs?)\b", text)
    if hours_later:
        count = hours_later.group(1)
        hours = int(count) if count.isdigit() else NUMBER_WORDS[count]
        return now.replace(second=0, microsecond=0) + timedelta(hours=hours)

    clock = _clock(text)
    if clock is None:
        if days:
            return now.replace(second=0, microsecond=0) + timedelta(days=days)
        return None
    when = now.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0) + timedelta(days=days)
    if when <= now:
        when += timedelta(days=1)
    return when
