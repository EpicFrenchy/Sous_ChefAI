import pytest

from app.engine import templates as T
from app.voice.normalize import decimal_words, normalize_for_speech, number_words, split_sentences


@pytest.mark.parametrize(
    ("n", "words"),
    [(0, "zero"), (7, "seven"), (15, "fifteen"), (20, "twenty"), (45, "forty-five"),
     (100, "one hundred"),
     (120, "one hundred twenty"), (375, "three hundred seventy-five"), (1000, "one thousand"),
     (2048, "two thousand forty-eight"), (-3, "minus three")],
)  # fmt: skip
def test_number_words(n: int, words: str) -> None:
    assert number_words(n) == words


@pytest.mark.parametrize(
    ("text", "spoken"),
    [
        ("Add 1 1/2 cups all-purpose flour.", "Add one and a half cups all-purpose flour."),
        ("We need 120 grams.", "We need one hundred twenty grams."),
        ("Add 1/4 teaspoon of table salt.", "Add a quarter teaspoon of table salt."),
        ("Add 1/2 cup sugar.", "Add half a cup sugar."),
        ("Add 3/4 cup sugar.", "Add three quarters of a cup sugar."),
        ("Add 2 1/4 cups flour.", "Add two and a quarter cups flour."),
        ("Preheat to 375°F.", "Preheat to three hundred seventy-five degrees Fahrenheit."),
        (
            "Add 3 tbsp butter and 1 tsp vanilla.",
            "Add three tablespoons butter and one teaspoon vanilla.",
        ),
        ("Bake 9-11 minutes.", "Bake nine to eleven minutes."),
        ("Stop. That's 5.8 grams.", "Stop. That's five point eight grams."),
        ("Back to step 12.", "Back to step twelve."),
        ("Add 1 g of salt.", "Add one gram of salt."),
        ("That is 1,000 grams.", "That is one thousand grams."),
        ("Use 5 oz chocolate.", "Use five ounces chocolate."),
        ("No numbers here.", "No numbers here."),
    ],
)
def test_normalize_for_speech(text: str, spoken: str) -> None:
    assert normalize_for_speech(text) == spoken


def test_decimal_words() -> None:
    assert decimal_words("0.5") == "zero point five"


def test_every_engine_template_normalizes_without_digits() -> None:
    samples = [
        T.STOP.format(grams="120"), T.OVERSHOOT.format(over="15", grams="135", target="120"),
        T.TIME_LEFT_RUNNING.format(name="oven", left=T.fmt_about(281)),
        T.TIME_LEFT_MANY_RUNNING.format(Name="Baking", left=T.fmt_duration(380)),
        T.HOW_MUCH_GRAMS.format(grams="270", ingredient="flour", amount="2 1/4 cups"),
        T.TIMER_REMINDER.format(order=16, instruction="Into the oven."),
    ]  # fmt: skip
    for s in samples:
        out = normalize_for_speech(s)
        assert not any(c.isdigit() for c in out), out


def test_split_sentences() -> None:
    assert split_sentences("Stop. That's 120 grams. Next!") == [
        "Stop.",
        "That's 120 grams.",
        "Next!",
    ]
    assert split_sentences("One sentence") == ["One sentence"]
    assert split_sentences("") == []
