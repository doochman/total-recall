"""Invoice text."""


def render_line(name: str, price_cents: int) -> str:
    """One line of an invoice."""
    return f"{name}: {price_cents / 100}"


def render_title(customer: str) -> str:
    return f"Invoice for {customer}"
