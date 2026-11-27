from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.units.convert import Unit, UnknownUnitError, convert, normalize_unit, normalize_unit_cased
from app.units.density import Confidence, grams_for, load_density_table
from app.units.parse import QuantityParseError, parse_quantity

TABLE = load_density_table()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2", Fraction(2)),
        ("2.5", Fraction(5, 2)),
        ("3/4", Fraction(3, 4)),
        ("1 1/2", Fraction(3, 2)),
        ("1½", Fraction(3, 2)),
        ("1 ½", Fraction(3, 2)),
        ("½", Fraction(1, 2)),
        ("2 ⅔", Fraction(8, 3)),
        ("1⁄4", Fraction(1, 4)),
        (" 10 ", Fraction(10)),
    ],
)
def test_parse_quantity(text: str, expected: Fraction) -> None:
    q = parse_quantity(text)
    assert q.value == expected
    assert not q.is_range


def test_parse_range() -> None:
    q = parse_quantity("2-3")
    assert q.is_range and q.value == 2 and q.upper == 3
    assert parse_quantity("1 to 1 1/2").upper == Fraction(3, 2)


@pytest.mark.parametrize("bad", ["", "abc", "1/0", "1/2 1", "3-2", "1 2 3", "1/2/3"])
def test_parse_errors(bad: str) -> None:
    with pytest.raises(QuantityParseError):
        parse_quantity(bad)


@pytest.mark.parametrize(
    ("text", "unit"),
    [
        ("Tablespoons", Unit.TBSP),
        ("tsp.", Unit.TSP),
        ("fl oz", Unit.FL_OZ),
        ("Cups", Unit.CUP),
        ("", Unit.COUNT),
        ("large", Unit.COUNT),
        ("lbs", Unit.LB),
        ("pinch", Unit.PINCH),
    ],
)
def test_normalize(text: str, unit: Unit) -> None:
    assert normalize_unit(text) is unit


def test_cased_T() -> None:
    assert normalize_unit_cased("T") is Unit.TBSP
    assert normalize_unit_cased("t") is Unit.TSP


def test_unknown_unit() -> None:
    with pytest.raises(UnknownUnitError):
        normalize_unit("smidgen")


def test_known_conversions() -> None:
    assert convert(1, Unit.CUP, Unit.TBSP) == pytest.approx(16)
    assert convert(1, Unit.TBSP, Unit.TSP) == pytest.approx(3)
    assert convert(1, Unit.CUP, Unit.FL_OZ) == pytest.approx(8)
    assert convert(1, Unit.LB, Unit.OZ) == pytest.approx(16)
    assert convert(1, Unit.KG, Unit.G) == 1000
    assert convert(16, Unit.PINCH, Unit.TSP) == pytest.approx(1)


def test_cross_dimension_rejected() -> None:
    with pytest.raises(ValueError):
        convert(1, Unit.CUP, Unit.G)


VOLUME = [Unit.TSP, Unit.TBSP, Unit.CUP, Unit.FL_OZ, Unit.ML, Unit.L, Unit.PINCH]
MASS = [Unit.G, Unit.KG, Unit.OZ, Unit.LB]


@given(
    st.floats(min_value=0.001, max_value=1e5),
    st.sampled_from(VOLUME),
    st.sampled_from(VOLUME),
)
def test_volume_round_trip(v: float, a: Unit, b: Unit) -> None:
    assert convert(convert(v, a, b), b, a) == pytest.approx(v, rel=1e-9)


@given(st.floats(min_value=0.001, max_value=1e5), st.sampled_from(MASS), st.sampled_from(MASS))
def test_mass_round_trip(v: float, a: Unit, b: Unit) -> None:
    assert convert(convert(v, a, b), b, a) == pytest.approx(v, rel=1e-9)


def test_grams_mass_needs_no_density() -> None:
    r = grams_for("unobtainium", 2, "oz", TABLE)
    assert r is not None
    assert r.grams == pytest.approx(56.699, rel=1e-4)
    assert r.confidence is Confidence.HIGH


def test_grams_volume_flour() -> None:
    r = grams_for("All-Purpose Flour", 2, "cups", TABLE)
    assert r is not None and r.grams == pytest.approx(240)
    assert r.density_key == "all_purpose_flour"


def test_grams_tsp_from_cup_entry() -> None:
    r = grams_for("flour", 1, "tbsp", TABLE)
    assert r is not None and r.grams == pytest.approx(120 / 16, rel=1e-3)


def test_water_is_verified_medium() -> None:
    r = grams_for("water", 1, "cup", TABLE)
    assert r is not None and r.confidence is Confidence.MEDIUM


def test_unknown_ingredient_returns_none() -> None:
    assert grams_for("dragon fruit powder", 1, "cup", TABLE) is None


def test_count_without_each_returns_none() -> None:
    assert grams_for("flour", 2, "", TABLE) is None


def test_eggs_by_count() -> None:
    r = grams_for("large eggs", 2, "large", TABLE)
    assert r is not None and r.grams == 100


def test_salt_is_ambiguous() -> None:
    r = grams_for("salt", 1, "tsp", TABLE)
    assert r is not None
    assert r.density_key == "table_salt"
    assert r.confidence is Confidence.LOW
    assert any("table" in x for x in r.reasons)


def test_kosher_salt_brands_differ() -> None:
    dc = grams_for("diamond crystal kosher salt", 1, "tsp", TABLE)
    morton = grams_for("morton kosher salt", 1, "tsp", TABLE)
    assert dc and morton and morton.grams > dc.grams * 1.5
    amb = grams_for("kosher salt", 1, "tsp", TABLE)
    assert amb and amb.confidence is Confidence.LOW


def test_pinch_low_confidence() -> None:
    r = grams_for("water", 1, "pinch", TABLE)
    assert r is not None and r.confidence is Confidence.LOW


def test_range_low_confidence() -> None:
    r = grams_for("sugar", 1, "cup", TABLE, is_range=True)
    assert r is not None and r.confidence is Confidence.LOW


def test_every_entry_is_cited_and_has_a_value() -> None:
    for e in TABLE.entries:
        assert e.source.name, e.key
        assert any(v is not None for v in (e.g_per_cup, e.g_per_tbsp, e.g_per_tsp, e.g_per_each)), (
            e.key
        )


def test_unverified_entries_are_listed_in_todo() -> None:
    from app.units.density import DEFAULT_DENSITY_PATH

    todo = (DEFAULT_DENSITY_PATH.parents[1] / "docs" / "density_todo.md").read_text()
    for e in TABLE.entries:
        if e.needs_verification:
            assert f"`{e.key}`" in todo, e.key


def test_aliases_unique() -> None:
    seen: dict[str, str] = {}
    for e in TABLE.entries:
        for a in e.aliases:
            assert a not in seen, f"{a} in {seen.get(a)} and {e.key}"
            seen[a] = e.key
