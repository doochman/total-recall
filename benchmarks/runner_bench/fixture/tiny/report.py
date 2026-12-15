"""Reports."""
from tiny import users


def report_names(ids: list[int]) -> list[str]:
    return [users.fetch_user_name(i) for i in ids]
