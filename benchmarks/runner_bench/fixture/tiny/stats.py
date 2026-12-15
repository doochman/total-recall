"""Small statistics helpers."""


def total(values: list[float]) -> float:
    return float(sum(values))


def mean(values: list[float]) -> float:
    """The average of the values."""
    return sum(values) / len(values)


def biggest(values: list[float]) -> float:
    return max(values)
