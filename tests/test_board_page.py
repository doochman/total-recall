"""The board is one HTML file with its script inline and no build step. These checks catch what a page error would otherwise
show only in a browser: a script that does not parse, an element the script looks for that the page does not have, a
Settings link to a section that does not exist, and personal details written into a file every user gets."""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

BOARD = Path(__file__).resolve().parent.parent / "tools" / "board.html"
HTML = BOARD.read_text()
SCRIPT = HTML[HTML.index("<script>") + len("<script>"): HTML.rindex("</script>")]


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed here; CI's board job has it")
def test_the_script_parses(tmp_path):
    f = tmp_path / "board.js"
    f.write_text(SCRIPT)
    r = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_every_element_the_script_looks_up_exists():
    wanted = set(re.findall(r"\$\('([A-Za-z0-9_-]+)'\)", SCRIPT)) | set(re.findall(r"getElementById\('([A-Za-z0-9_-]+)'\)", SCRIPT))
    present = set(re.findall(r'id="([A-Za-z0-9_-]+)"', HTML)) | set(re.findall(r"\.id = '([A-Za-z0-9_-]+)'", SCRIPT))
    assert wanted, "the script looks nothing up: the pattern above no longer matches its style"
    assert sorted(wanted - present) == []


def test_every_settings_link_names_a_section():
    sections = set(re.findall(r"\['([a-z]+)', '[^']+', \(\) =>", SCRIPT))
    assert {"you", "team", "ai", "epics", "loop", "backups", "links"} <= sections
    linked = set(re.findall(r'data-settings="([a-z]+)"', HTML)) | set(re.findall(r"openSettings\('([a-z]+)'\)", SCRIPT))
    assert linked and linked <= sections, linked - sections


def test_every_header_item_has_a_place_in_the_phone_menu():
    """On a phone the header is one list ordered by CSS `order`: an item without one lands at the top of the menu."""
    header = HTML[HTML.index('<header class="top"'): HTML.index("</header>")]
    for item in ("#q", "#qa-form", "#new", "#bpick", "#scope", "#tiers", "#epick", ".m-l-me"):
        assert re.search(re.escape(item) + r" \{ order: \d+", HTML), f"{item} has no order in the phone menu"
    assert 'id="me"' in header and 'id="bpick"' in header and 'id="filters-row"' in header


@pytest.mark.parametrize("private", ["Chris", "00-plenary", "command_center", "Agenticstiger", "ts.net:", "5200", "5210", "5300", ":10000"])
def test_nothing_personal_is_written_into_the_board(private):
    assert private not in HTML, f"{private!r} is in tools/board.html: it comes from the server or a setting, not the file"


def test_epics_and_links_come_from_the_server():
    assert re.search(r"let EPICS = \{\};", SCRIPT), "the board's epics are a setting (GET /settings), not a constant"
    assert "TR_BOARD_LINKS" in HTML or "linkRows(" in SCRIPT


def test_a_persons_key_goes_only_with_the_requests_that_ask_a_model():
    m = re.search(r"const AI_PATHS = (/.+/);", SCRIPT)
    assert m, "AI_PATHS is gone: the key must not go with every request"
    assert "tasks\\/draft" in m.group(1) and "groom" in m.group(1) and "ai\\/test" in m.group(1)
    assert "X-TR-AI-Key" in SCRIPT and SCRIPT.count("X-TR-AI-Key") == 1


def test_the_memory_page_opens_no_stream_that_does_not_exist():
    """The Explorer used to open /api/stream, which lives on the Hive, and got a 404 for ever (card 06769c80). Live memory updates
    were dropped on purpose: the page must not open that stream again."""
    page = (Path(__file__).resolve().parent.parent / "tools" / "memory_explorer.html").read_text()
    assert not re.search(r"EventSource\(\s*['\"][^'\"]*/api/stream", page)


def test_a_first_look_at_a_backlog_with_no_sprint_opens_on_everything():
    """Pressing b on the demo showed an empty board (the default filter was This sprint and no card had one)."""
    assert re.search(r"!localStorage\.getItem\('tr-scope'\) && S\.scope === 'S1' && !tasks\.some\(\(t\) => meta\(t\)\.sprint === 'S1'\)\) S\.scope = 'all'", HTML)


def test_the_board_only_ever_calls_its_own_server():
    """CodeQL js/request-forgery: api() refuses any path that is not relative to this board (no //host, no https://)."""
    assert re.search(r"async function api\(method, path, body, raw\) \{\n  // Only this board's own server.*\n  if \(typeof path !== 'string' \|\| !/\^\\/\(\?!\\/\)/\.test\(path\)\) throw", HTML)


def test_the_memory_page_escapes_attributes_and_pins_its_one_outside_script():
    page = (Path(__file__).resolve().parent.parent / "tools" / "memory_explorer.html").read_text()
    esc = page[page.index("function escHtml(s) {"): page.index("}", page.index("function escHtml(s) {"))]
    assert "&quot;" in esc and "&#39;" in esc                                       # used inside title="..."
    assert "mermaid@10/" not in page and re.search(r"mermaid@\d+\.\d+\.\d+/dist/mermaid\.min\.js", page)
    assert "s.integrity = 'sha384-" in page and "securityLevel: 'strict'" in page


def test_the_leaderboard_shows_the_servers_words_and_is_hidden_until_the_server_says_it_is_on():
    block = HTML.split("/* ── Leaderboard: who moved", 1)[1].split("end of Leaderboard", 1)[0]
    assert "esc(d.bulk_rule)" in block and "rule)" in block                 # how a number is counted is said once, in leaders.py
    assert "http" not in block and "Math.random" not in block               # the charts are drawn here, from the answer and nothing else
    assert "WK.on = st.leaderboard === true" in HTML and "WK.on ? [['week', 'Leaderboard']]" in HTML
