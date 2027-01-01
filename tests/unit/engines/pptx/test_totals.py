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


@pytest.mark.parametrize(
    ("line", "computed", "matches"),
    [
        ("A depot supplied 15 identical fans at $24 each for a line total of $365.", "360", False),
        ("At $0.75 per basket, the charge for 160 baskets came to $120.", "120", True),
        ("At $3.25 per crate, the price for 22 crates was $72.00.", "71.5", False),
        ("At $3.25 per crate, the price for 22 crates was $72.", "71.5", True),
        ("會議廳每小時 450 元計費，本月共租借 15 小時，場租合計 6,760 元。", "6750", False),
        ("機車按每分鐘3元收費，本次使用15分鐘，租金合計45元。", "45", True),
    ],
)
def test_unit_prices_in_both_orders(line: str, computed: str, matches: bool) -> None:
    (row,) = list(arithmetic_equations(line))
    assert row[-1].trace()["computed"] == computed
    assert row[-1].agrees is matches


@pytest.mark.parametrize(
    "line",
    [
        "At $8 per box, the cost for 150 crates came to $500.",
        "At $8 per box, the extra charge for 120 boxes came to $500.",
        "At $8 per box, the charge for about 120 boxes came to $500.",
        "We bought 12 identical chairs at $5 each for a total with fees of $75.",
        "展場按每小時300元計費，本次使用50分鐘，場租合計400元。",
        "展場按每小時300元計費，本次使用3小時，含服務費合計980元。",
        "展場按每小時300元計費，本次使用約3小時，場租合計980元。",
    ],
)
def test_ambiguous_rates_are_unscored(line: str) -> None:
    assert not list(arithmetic_equations(line))


@pytest.mark.parametrize(
    ("line", "computed", "agreement"),
    [
        ("本月北站收回35台廢電器，南站收回17台，東站收回14台，三站合計66台。", "66", True),
        ("甲店售出20冊書，乙店售出12冊書，丙店售出18冊書，三店總計52冊。", "50", False),
        (
            (
                "Orders consisted of 73 mobile orders and 22 in store orders, "
                "for a combined total of 107 orders."
            ),
            "95",
            False,
        ),
        ("Sales comprised 2 bulk tickets and 5 online tickets, a total of 7 tickets.", "7", True),
    ],
)
def test_same_measure_components(line: str, computed: str, agreement: bool) -> None:
    (row,) = list(arithmetic_equations(line))
    assert row[-1].trace()["computed"] == computed
    assert row[-1].agrees is agreement


@pytest.mark.parametrize(
    "line",
    [
        "北站收回35台，南站收回17台，東站收回14台，四站合計100台。",
        "北站收回35台，南站收回17箱，東站收回14台，三站合計100台。",
        "北站收回35台，南站收回17台，東站售出14台，三站合計100台。",
        "本月北站收回35台，上月南站收回17台，東站收回14台，三站合計100台。",
        "北站收回35台，北站收回17台，東站收回14台，三站合計100台。",
        "Sales comprised 2 bulk tickets and 5 online packages, a total of 10 tickets.",
        "Sales comprised 2 bulk tickets and 5 online tickets, a total of 10 units.",
        "Sales comprised 2 bulk tickets and about 5 online tickets, a total of 10 tickets.",
    ],
)
def test_separate_scope_or_missing_component(line: str) -> None:
    assert not list(arithmetic_equations(line))
