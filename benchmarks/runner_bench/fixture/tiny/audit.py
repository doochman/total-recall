"""Audit trail lines."""
from tiny.users import fetch_user_name


def audit_line(user_id: int, action: str) -> str:
    who = fetch_user_name(user_id)
    return f"{who} did {action}"
