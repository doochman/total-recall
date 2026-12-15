"""One version number: the package's __version__ is the one in pyproject.toml."""
import re
from pathlib import Path

import total_recall


def test_the_package_version_matches_pyproject():
    text = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text()
    assert re.search(r'^version = "([^"]+)"', text, re.M).group(1) == total_recall.__version__
