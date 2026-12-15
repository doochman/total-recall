"""Text helpers (nothing to do with the benchmark tasks; they are here to be looked past)."""


def shout(text: str) -> str:
    return text.upper() + "!"


def squash(text: str) -> str:
    return " ".join(text.split())
