"""A stand-in for a user directory."""

_USERS = {1: "Ada", 2: "Grace", 3: "Linus"}


def fetch_user_name(user_id: int) -> str:
    """The display name for a user id; ``"unknown"`` when there is none."""
    return _USERS.get(user_id, "unknown")


def user_count() -> int:
    return len(_USERS)
