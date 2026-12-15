"""Split a list into pages. Pages are numbered from 1."""


def page(items: list, number: int, size: int) -> list:
    """The items on page ``number`` (the first page is 1), ``size`` items to a page."""
    start = number * size
    return items[start:start + size]


def page_count(items: list, size: int) -> int:
    return -(-len(items) // size)
