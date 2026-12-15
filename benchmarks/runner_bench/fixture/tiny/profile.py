"""Profile text."""
from tiny.users import fetch_user_name


def profile_line(user_id: int) -> str:
    return f"Profile: {fetch_user_name(user_id)}"
