"""Every test runs away from the machine's own Total Recall settings.

The loop and join read the joined squad from ``$TR_CONFIG_DIR`` (default ``~/.config/total-recall``). On a developer's machine
that folder holds their real squad, so a test that does not name its own folder would read real boards (seen on 17 Dec 2026:
an away-mode test got the host's board list). Each test gets an empty folder unless it sets one itself.
"""
import pytest


@pytest.fixture(autouse=True)
def _no_real_total_recall_settings(tmp_path_factory, monkeypatch):
    monkeypatch.setenv("TR_CONFIG_DIR", str(tmp_path_factory.mktemp("tr-config")))
    monkeypatch.delenv("TR_SQUAD", raising=False)
    yield
