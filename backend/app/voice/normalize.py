"""Spoken-text normalization for TTS (presentation only).

The engine's template text stays as is for display and logs; this turns it into words a TTS
voice reads naturally: "1 1/2 cups" -> "one and a half cups", "120 grams" -> "one hundred
twenty grams", "1/4 teaspoon" -> "a quarter teaspoon", "375°F" -> "three hundred seventy-five
degrees Fahrenheit", "tbsp" -> "tablespoons", "9-11 minutes" -> "nine to eleven minutes".
"""

from __future__ import annotations

import re

_ONES = [
    "zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
    "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen",
    "nineteen",
]  # fmt: skip
_TENS = ["", "", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]


def number_words(n: int) -> str:
    """Integer to words (US style, no "and"): 125 -> "one hundred twenty-five"."""
    if n < 0:
        return "minus " + number_words(-n)
    if n < 20:
        return _ONES[n]
    if n < 100:
        t, o = divmod(n, 10)
        return _TENS[t] + (f"-{_ONES[o]}" if o else "")
    if n < 1000:
        h, r = divmod(n, 100)
        return f"{_ONES[h]} hundred" + (f" {number_words(r)}" if r else "")
    for size, name in ((10**9, "billion"), (10**6, "million"), (1000, "thousand")):
        if n >= size:
            q, r = divmod(n, size)
            return f"{number_words(q)} {name}" + (f" {number_words(r)}" if r else "")
    raise AssertionError("unreachable")  # pragma: no cover


def decimal_words(s: str) -> str:
    """ "5.8" -> "five point eight"."""
    whole, _, frac = s.partition(".")
    out = number_words(int(whole or "0"))
    if frac:
        out += " point " + " ".join(_ONES[int(d)] for d in frac)
    return out


#: (numerator, denominator) -> (as part of a mixed number, standalone before a unit)
_FRACTIONS: dict[tuple[int, int], tuple[str, str]] = {
    (1, 2): ("a half", "half a"),
    (1, 3): ("a third", "a third of a"),
    (2, 3): ("two thirds", "two thirds of a"),
    (1, 4): ("a quarter", "a quarter"),
    (3, 4): ("three quarters", "three quarters of a"),
    (1, 8): ("an eighth", "an eighth of a"),
    (3, 8): ("three eighths", "three eighths of a"),
}

_UNITS = {
    "g": ("gram", "grams"), "gram": ("gram", "grams"), "grams": ("gram", "grams"),
    "kg": ("kilogram", "kilograms"), "mg": ("milligram", "milligrams"),
    "ml": ("milliliter", "milliliters"), "l": ("liter", "liters"),
    "oz": ("ounce", "ounces"), "lb": ("pound", "pounds"), "lbs": ("pound", "pounds"),
    "tbsp": ("tablespoon", "tablespoons"), "tbs": ("tablespoon", "tablespoons"),
    "tsp": ("teaspoon", "teaspoons"), "c": ("cup", "cups"),
    "cup": ("cup", "cups"), "cups": ("cup", "cups"),
    "teaspoon": ("teaspoon", "teaspoons"), "teaspoons": ("teaspoon", "teaspoons"),
    "tablespoon": ("tablespoon", "tablespoons"), "tablespoons": ("tablespoon", "tablespoons"),
    "min": ("minute", "minutes"), "mins": ("minute", "minutes"),
    "sec": ("second", "seconds"), "secs": ("second", "seconds"),
}  # fmt: skip
_UNIT_RE = "|".join(sorted((re.escape(u) for u in _UNITS), key=len, reverse=True))


def _unit(word: str, plural: bool) -> str:
    sing, plur = _UNITS[word.lower()]
    return plur if plural else sing


def _frac_words(num: int, den: int, standalone: bool) -> str:
    if (num, den) in _FRACTIONS:
        return _FRACTIONS[(num, den)][1 if standalone else 0]
    return f"{number_words(num)} over {number_words(den)}"


def normalize_for_speech(text: str) -> str:
    """Make template text speakable."""
    # Thousands separators first, so "1,000 grams" is one number.
    t = re.sub(r"\b\d{1,3}(?:,\d{3})+\b", lambda m: m.group(0).replace(",", ""), text)
    # Temperatures: 375°F, 375 °F, 190 °C (also "375 degrees F").
    t = re.sub(
        r"(\d+)\s*°\s*([FC])\b",
        lambda m: (
            f"{number_words(int(m.group(1)))} degrees "
            + ("Fahrenheit" if m.group(2) == "F" else "Celsius")
        ),
        t,
    )
    t = t.replace("°", " degrees")
    # Ranges: 9-11 minutes -> 9 to 11 minutes.
    t = re.sub(r"(\d+)\s*[-–]\s*(\d+)", r"\1 to \2", t)
    # Mixed numbers with a unit: 1 1/2 cups.
    t = re.sub(
        rf"\b(\d+) (\d+)/(\d+) ({_UNIT_RE})\b",
        lambda m: (
            f"{number_words(int(m.group(1)))} and "
            f"{_frac_words(int(m.group(2)), int(m.group(3)), False)} {_unit(m.group(4), True)}"
        ),
        t,
        flags=re.IGNORECASE,
    )
    # Mixed numbers without a unit.
    t = re.sub(
        r"\b(\d+) (\d+)/(\d+)\b",
        lambda m: (
            f"{number_words(int(m.group(1)))} and "
            f"{_frac_words(int(m.group(2)), int(m.group(3)), False)}"
        ),
        t,
    )
    # Fraction + unit: 1/4 teaspoon -> a quarter teaspoon; 1/2 cup -> half a cup.
    t = re.sub(
        rf"\b(\d+)/(\d+) ({_UNIT_RE})\b",
        lambda m: (
            f"{_frac_words(int(m.group(1)), int(m.group(2)), True)} {_unit(m.group(3), False)}"
        ),
        t,
        flags=re.IGNORECASE,
    )
    t = re.sub(
        r"\b(\d+)/(\d+)\b", lambda m: _frac_words(int(m.group(1)), int(m.group(2)), False), t
    )
    # Number + unit abbreviation: 120 g, 2 tbsp, 1 cup (singular for exactly 1).
    t = re.sub(
        rf"\b(\d+(?:\.\d+)?)\s?({_UNIT_RE})\b",
        lambda m: f"{decimal_words(m.group(1))} {_unit(m.group(2), m.group(1) != '1')}",
        t,
        flags=re.IGNORECASE,
    )
    # Remaining abbreviations without numbers.
    t = re.sub(r"\btbsp\b", "tablespoons", t, flags=re.IGNORECASE)
    t = re.sub(r"\btsp\b", "teaspoons", t, flags=re.IGNORECASE)
    # Remaining numbers.
    t = re.sub(r"\b\d+(?:\.\d+)?\b", lambda m: decimal_words(m.group(0)), t)
    return re.sub(r"\s+", " ", t).strip()


def split_sentences(text: str) -> list[str]:
    """Split into sentences for per-sentence synthesis (keeps terminal punctuation)."""
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p for p in parts if p]
