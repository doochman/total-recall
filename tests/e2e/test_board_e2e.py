"""The board in a real browser, against the demo backlog: what a person does first must work and raise no page error.

Skipped unless Playwright and its Chromium are installed (CI's `board` job installs them):
    pip install playwright && playwright install --with-deps chromium && pytest tests/e2e -q
"""
from __future__ import annotations

import importlib.util
import socket
import threading
import time
from pathlib import Path

import pytest

playwright = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

ROOT = Path(__file__).resolve().parents[2]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def board(tmp_path_factory):
    """The demo backlog behind a real Explorer on a free port."""
    from total_recall.demo import seed

    db = str(tmp_path_factory.mktemp("e2e") / "demo.db")
    seed(db)
    spec = importlib.util.spec_from_file_location("memory_explorer_e2e", ROOT / "tools" / "memory_explorer.py")
    me = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(me)  # type: ignore[union-attr]
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(me.make_app(db, None), host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True


@pytest.fixture(scope="module")
def browser():
    with playwright.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:  # the package is there but its browser is not
            pytest.skip(f"Chromium is not installed: {exc}")
        yield b
        b.close()


def page_at(browser, url, width=1360, height=860, mode="inbox"):
    ctx = browser.new_context(viewport={"width": width, "height": height})
    ctx.add_init_script(f"localStorage.setItem('tr-mode', '{mode}'); localStorage.setItem('tr-project', 'all'); localStorage.setItem('tr-scope', 'all');")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(url + "/board")
    page.wait_for_selector(".ix-line, .col", timeout=10000)
    return page, errors


def waiting(page) -> int:
    return int(page.locator(".ix-line b").first.inner_text())


def test_the_inbox_opens_and_a_decision_takes_one_click(board, browser):
    page, errors = page_at(browser, board)
    before = waiting(page)
    assert before > 0 and page.locator(".ix .opt input:checked").count() >= 1      # the recommended option is picked already
    page.locator("[data-decide]").first.click()
    page.wait_for_function(f"Number(document.querySelector('.ix-line b')?.textContent) < {before}", timeout=10000)
    assert errors == []


@pytest.mark.parametrize("width", [1360, 390])
def test_the_leaderboard_opens_its_cards_and_survives_a_refresh(board, browser, width):
    page, errors = page_at(browser, board, width=width)
    page.goto(board + "/board?view=leaderboard")
    page.wait_for_selector(".wk")
    page.click("[data-wkf=earlier]")
    page.wait_for_selector("text=The week, together")
    assert page.locator("tr.p").count() == 3 and page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate("load()")                                    # the refresh every 15 seconds must not draw another view over it
    page.wait_for_timeout(800)
    page.click(".wk__tile .wk__n")
    assert page.locator(".wk__cards li").count() == 6
    page.click(".wk__cards button")
    page.wait_for_selector(".drawer")
    assert errors == []


@pytest.mark.parametrize("width", [1360, 390])
def test_the_leaderboards_charts_go_deeper_and_back_comes_out_again(board, browser, width):
    page, errors = page_at(browser, board, width=width)
    page.goto(board + "/board?view=leaderboard&period=year")
    page.wait_for_selector("[data-wktip=main]")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.evaluate("WK.data.series.lines.flatMap(l => l.values).reduce((a, b) => a + b, 0) === WK.data.team.finished.total")
    month = page.locator('[data-wktip=main][tabindex="0"]')                    # one tab stop: the running month
    month.focus()
    assert "together" in page.inner_text("#wk-tip")
    page.keyboard.press("Enter")
    page.wait_for_selector("h1:has-text('This month, together')")
    page.go_back()
    page.wait_for_selector("h1:has-text('This year, together')")
    page.click("tr.p .wk__who")
    page.wait_for_selector(".wk__one")
    assert "who=p" in page.url and page.locator(".wk__cards li").count() == 8
    page.click("[data-wkf=everyone]")
    page.wait_for_selector(".wk__podium")
    page.click("[data-wkby=created]")
    page.wait_for_function("WK.data.by === 'created' && document.querySelector('#wk-main').textContent.startsWith('Created')")
    page.click("details[data-k=t-main] summary")
    assert page.locator("details[data-k=t-main] tbody tr").count() == page.evaluate("WK.data.series.bars.filter(b => b.state !== 'later').length")
    assert errors == []


def test_a_link_to_a_week_still_works(board, browser):
    page, errors = page_at(browser, board)
    page.goto(board + "/board?view=leaderboard&week=2026-W02")
    page.wait_for_selector(".wk__nav")
    assert page.inner_text(".wk__nav .name") == "Week 2" and "at=2026-W02" in page.url and errors == []


def test_the_board_switcher_shows_one_board(board, browser):
    page, errors = page_at(browser, board, mode="board")
    page.click("#bsw")
    page.click('#boards [data-board="api"]')
    assert page.inner_text("#bsw-name") == "api"
    projects = page.eval_on_selector_all("#board .card", "cs => cs.map(c => c.textContent)")
    assert projects and all("web-app" not in t for t in projects)
    page.click("#epbtn")
    assert page.locator("#epics .epic").count() >= 1                                   # the demo's own epics
    assert errors == []


def test_every_settings_section_opens(board, browser):
    page, errors = page_at(browser, board)
    page.keyboard.press(",")
    page.wait_for_selector("#settings:not([hidden])")
    tabs = page.eval_on_selector_all("#set-nav button", "bs => bs.map(b => b.dataset.tab)")
    assert {"you", "team", "ai", "epics", "links"} <= set(tabs)
    for tab in tabs:
        page.click(f'#set-nav [data-tab="{tab}"]')
        page.wait_for_function("!document.querySelector('#set-body').textContent.includes('Loading')", timeout=10000)
        if tab not in ("loop", "backups"):        # these say plainly that no loop service is connected here
            assert page.locator("#set-body .set__err").count() == 0, tab
    page.keyboard.press("Escape")
    assert page.locator("#settings").is_hidden()
    assert errors == []


def test_a_viewer_sees_only_their_section_and_their_board(board, browser):
    import json
    import urllib.request

    req = urllib.request.Request(board + "/people", method="POST", data=json.dumps({"name": "Vi", "role": "viewer", "projects": ["api"]}).encode(),
                                 headers={"Content-Type": "application/json"})
    link = json.load(urllib.request.urlopen(req))["link"]
    ctx = browser.new_context(viewport={"width": 1360, "height": 860})
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(board + "/join?t=" + link.split("t=", 1)[1])
    page.wait_for_selector(".ix-line, .col")
    assert page.locator("#new").is_hidden() and page.locator("#prompt").is_hidden()
    page.click("#me")
    assert page.eval_on_selector_all("#set-nav button", "bs => bs.map(b => b.dataset.tab)") == ["you", "teams", "links"]
    assert errors == []


def test_the_phone_menu_is_one_list(board, browser):
    page, errors = page_at(browser, board, width=390, height=844)
    page.click("#filters")
    for sel in ("#q", "#boards", "#me"):
        assert page.locator(sel).is_visible(), sel
    assert errors == []


@pytest.mark.parametrize("font", ["", "DejaVu Sans"])
def test_the_header_fits_whatever_the_font(board, browser, font):
    """How much fits on one row depends on the reader's font: it once ran off the edge on machines with a wider one."""
    page, errors = page_at(browser, board, width=1360)
    page.goto(board + "/board?view=roadmap")
    page.wait_for_selector("#mode button >> nth=3")            # measure once every tab is drawn, not before
    if font:
        page.add_style_tag(content=f"* {{ font-family: '{font}' !important }}")
    for width in (720, 1024, 1200, 1280, 1360, 1440, 1920):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"{width} px"
        tops = page.evaluate("['new', 'me'].map(i => { const r = document.getElementById(i).getBoundingClientRect(); return r.top + r.height / 2 })")
        assert abs(tops[0] - tops[1]) < 8, f"{width} px: the settings button dropped to a line of its own"
    assert errors == []


def test_nothing_in_the_phone_menu_runs_off_the_edge(board, browser):
    page, errors = page_at(browser, board, width=390, height=844, mode="board")
    page.locator('[aria-label*="menu" i]:visible').first.click()
    page.wait_for_selector("#epics .epic")
    wide = page.evaluate("[...document.querySelectorAll('#top *')].filter(e => e.offsetWidth && e.getBoundingClientRect().right > innerWidth + 1).map(e => e.id || e.className)")
    assert wide == [] and errors == []


@pytest.mark.parametrize("width", [1360, 390])
def test_the_merge_queue_shows_every_open_pull_request_in_order(board, browser, width):
    page, errors = page_at(browser, board, width=width)
    page.locator("[data-queue]").click()
    titles = page.locator(".sheet .pq__t").all_inner_texts()
    assert titles == ["Update three packages", "Export a project as CSV", "Import from CSV", "Webhook retries", "Try a new date picker"]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth") and errors == []


def test_loose_ends_are_put_right_in_one_press_and_undone(board, browser):
    page, errors = page_at(browser, board)
    page.locator("[data-loose=landed]").click()
    page.locator("#ls-go").click()
    page.wait_for_function("!document.querySelector('[data-loose=landed]')", timeout=10000)
    page.locator(".toast button").click()
    page.wait_for_selector("[data-loose=landed]", timeout=10000)
    assert errors == []


def test_a_new_card_shows_what_reads_like_it(board, browser):
    page, errors = page_at(browser, board)
    page.locator("#new").click()
    page.locator("#n-title").type("CSV export for a project")
    page.wait_for_selector("#n-alike [data-alike]", timeout=10000)
    assert page.locator("#n-alike [data-alike]").first.inner_text() == "Export a project as CSV"
    page.locator("#n-alike [data-alike]").first.click()
    page.wait_for_selector(".drawer")
    assert "Export a project as CSV" in page.locator(".drawer").inner_text() and errors == []
