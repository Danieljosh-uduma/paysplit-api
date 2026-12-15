import pytest

from app import money


def test_money_rounding_is_integer_half_up_and_never_above_salary():
    assert money.parse_naira("600,000") == 60000000
    assert money.parse_naira("1,234.50") == 123450
    assert money.parse_naira("₦50") == 5000

    for bad in ["", "abc", "-5", "1.234", "0"]:
        with pytest.raises(money.MoneyError):
            money.parse_naira(bad)

    assert money.round_half_up(60000000, 1000) == 6000000
    assert money.round_half_up(5, 1000) == 1  # 0.5 kobo rounds up
    assert money.round_half_up(9, 1000) == 1
    assert isinstance(money.round_half_up(60000000, 1000), int)

    for amount in (1, 99, 12345, 60000000):
        assert isinstance(money.round_half_up(amount, 10000), int)
        assert money.round_half_up(amount, 10000) <= amount

    assert money.format_kobo(60000000) == "₦600,000.00"
    assert money.format_kobo(123405) == "₦1,234.05"
    assert money.format_kobo(0) == "₦0.00"
