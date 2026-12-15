"""Money is always integer kobo. No float ever touches an amount."""

import re

CURRENCY = "NGN"

_AMOUNT = re.compile(r"\d+(\.\d{1,2})?")


class MoneyError(ValueError):
    """The text is not a valid naira amount."""


def parse_naira(text: str) -> int:
    """Turn "600,000.50" into 60000050 kobo. Raise MoneyError on bad input."""
    cleaned = text.strip().replace(",", "").replace("₦", "").replace(" ", "")
    if not _AMOUNT.fullmatch(cleaned):
        raise MoneyError("Enter an amount like 600000 or 600000.50.")
    whole, _, fraction = cleaned.partition(".")
    kobo = int(whole) * 100 + int(fraction.ljust(2, "0") or "0")
    if kobo <= 0:
        raise MoneyError("Enter an amount above zero.")
    return kobo


def round_half_up(amount: int, basis_points: int) -> int:
    """10% of ₦600,000: (60000000 * 1000 + 5000) // 10000."""
    return (amount * basis_points + 5000) // 10000


def format_kobo(kobo: int) -> str:
    sign = "-" if kobo < 0 else ""
    amount = abs(kobo)
    whole = str(amount // 100)
    grouped = re.sub(r"\B(?=(\d{3})+(?!\d))", ",", whole)
    return f"{sign}₦{grouped}.{amount % 100:02d}"


def kobo_to_naira_text(kobo: int) -> str:
    sign = "-" if kobo < 0 else ""
    amount = abs(kobo)
    return f"{sign}{amount // 100}.{amount % 100:02d}"
