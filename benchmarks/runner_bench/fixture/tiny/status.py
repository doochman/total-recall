"""Which HTTP status codes are worth another try."""

RETRYABLE = (500, 502)


def is_retryable(code: int) -> bool:
    """True when a request that answered with this status code may be sent again."""
    return code in RETRYABLE


def is_ok(code: int) -> bool:
    return 200 <= code < 300
