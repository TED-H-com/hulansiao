"""Independent two-operand controls exercise assumptions about units, scope and prices."""

import pytest

from hulansiao.engines.pptx_forensics.arithmetic import arithmetic_equations


@pytest.mark.parametrize(
    ("line", "expected", "matches"),
    [
        ("前段運送36公斤，後段運送62公斤，合計98公斤。", "98", True),
        ("甲組得票21張，乙組得票39張，兩組共計65張。", "60", False),
        (
            "First team received 7 forms and second team received 4, a mean of 5.5 per team.",
            "5.5",
            True,
        ),
        (
            "North shipped 23 crates and South shipped 19 crates, for a combined total of 53.",
            "42",
            False,
        ),
        ("We bought 12 chairs at $19 each for a total price of $228.", "228", True),
        ("全場共有17排，每排30席，合計480席。", "510", False),
        ("Each tray holds 15 cups, so 60 full trays contain 900 cups.", "900", True),
        ("購買3張票，每張80元，總價共計240元。", "240", True),
    ],
)
def test_only_explicit_totals(line: str, expected: str, matches: bool) -> None:
    (row,) = list(arithmetic_equations(line))
    assert row[-1].trace()["computed"] == expected
    assert row[-1].agrees is matches


@pytest.mark.parametrize(
    "line",
    [
        "甲廠製造7件，乙廠製造16箱，兩廠合計25件。",
        "甲班收件6份，乙班收件8份，三班合計20份。",
        "甲組6人，乙組8人，兩組加權平均10人。",
        "今年甲組14人，去年乙組30人，合計50人。",
        "購買5張票，每張20元，含稅總價120元。",
        "We bought 5 chairs at $19 each for a total price of $110 including tax.",
        "We sold 5 crates and returned 7 crates, for a total of 14 crates.",
        "A shipped 12 kg and B shipped 300 grams, totaling 13 kg.",
        "Each box holds 50 items and 2 pallets contain 125 items.",
        "A received 5 and B received 6, a weighted mean of 5.9.",
        "Each tray holds 5 cups, so 9 full trays may contain 25 cups.",
        "We bought 8 chairs at $12 per month for a total cost of $400.",
    ],
)
def test_withhold_ambiguous_totals(line: str) -> None:
    assert not list(arithmetic_equations(line))
