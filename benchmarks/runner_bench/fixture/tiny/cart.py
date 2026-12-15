"""A shopping cart."""
from tiny import calc

TAX_RATE = 0.2


def checkout(prices: list[int]) -> int:
    """What the customer pays, in cents."""
    return calc.total(prices)
