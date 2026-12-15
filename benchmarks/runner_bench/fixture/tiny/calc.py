"""Price calculations."""


def total(prices: list[int]) -> int:
    """The sum of the prices, in cents."""
    return sum(prices)


def discount(price: int, percent: int) -> int:
    return price - price * percent // 100
