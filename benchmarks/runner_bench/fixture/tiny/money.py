"""Money helpers. Amounts are kept as whole cents."""


def to_cents(amount: float) -> int:
    return round(amount * 100)


def add_cents(a: int, b: int) -> int:
    return a + b
