"""Sharing a board, in a real browser: the journeys people take to decide who sees what, and what each one leaves behind.

Share from the board, add and remove someone, invite someone new, change a role and give every board, a maintainer who makes a
board and shares it, an invitee's first open, a refusal that names someone, and the phone. Skipped without Playwright's Chromium:
    pip install playwright && playwright install --with-deps chromium && pytest tests/e2e -q
"""
from __future__ import annotations

import importlib.util
import json
import socket
import threading
import time
import urllib.request
from pathlib import Path

import pytest

playwright = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

ROOT = Path(__file__).resolve().parents[2]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _call(url: str, method: str = "GET", body=None):
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req))


@pytest.fixture(scope="module")
def board(tmp_path_factory):
    """The demo backlog behind a real Explorer on a free port, with a small team: an admin, a maintainer, a guest, a viewer."""
    from total_recall.demo import seed

    db = str(tmp_path_factory.mktemp("share") / "demo.db")
    seed(db)
    spec = importlib.util.spec_from_file_location("memory_explorer_share", ROOT / "tools" / "memory_explorer.py")
    me = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(me)  # type: ignore[union-attr]
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(me.make_app(db, None), host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    url = f"http://127.0.0.1:{port}"
    links = {}
    for name, role, projects in [("Ann Admin", "admin", "*"), ("Maya Chen", "maintainer", ["web-app"]),
                                 ("Gus Ortiz", "guest", ["api"]), ("Vi Tran", "viewer", ["api"])]:
        links[name.split()[0].lower()] = _call(url + "/people", "POST", {"name": name, "role": role, "projects": projects})["link"]
    yield url, links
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


def open_board(browser, url, who_link=None, project="web-app", width=1360, height=860, view=None):
    ctx = browser.new_context(viewport={"width": width, "height": height})
    ctx.add_init_script(f"localStorage.setItem('tr-mode', 'board'); localStorage.setItem('tr-scope', 'all'); localStorage.setItem('tr-project', '{project}');")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(who_link or url + "/board")
    page.wait_for_selector(".col, .bempty, .mtabs", timeout=10000)
    if view:
        page.click(f'#mtabs [data-view="{view}"]')
    return page, errors


def person(url, name):
    return next(p for p in _call(url + "/people")["people"] if p["name"] == name)


def test_share_from_the_board_adds_and_removes_someone(board, browser):
    url, _ = board
    page, errors = open_board(browser, url)
    page.click(".bhead .btn--share")
    sheet = page.locator(".sheet")
    sheet.locator(".sharelist").wait_for()
    assert "Share web-app" in sheet.locator("h2").inner_text()
    assert "sees every board" in sheet.inner_text()                                     # the admin is shown as such
    login = person(url, "Vi Tran")["login"]
    sheet.locator("#sh-add").select_option(login)
    sheet.locator("[data-sadd]").click()
    sheet.locator(f'[data-srm="{login}"]').wait_for()
    assert "web-app" in person(url, "Vi Tran")["projects"]
    sheet.locator(f'[data-srm="{login}"]').click()
    page.wait_for_function(f"!document.querySelector('[data-srm=\"{login}\"]')")
    assert person(url, "Vi Tran")["projects"] == ["api"]
    page.keyboard.press("Escape")
    assert page.locator(".sheet").count() == 0
    assert errors == []


def test_invite_someone_new_with_their_boards_and_a_link(board, browser):
    url, _ = board
    page, errors = open_board(browser, url)
    page.evaluate("openSettings('team')")
    page.click("[data-pnew]")
    sheet = page.locator(".sheet")
    sheet.locator("#ps-name").fill("Nia Park")
    sheet.locator('[name="ps-role"][value="viewer"]').check()
    sheet.locator('#ps-boards input[value="api"]').check()
    sheet.locator('#ps-boards input[value="web-app"]').uncheck()
    sheet.locator("button[type=submit]").click()
    link = sheet.locator(".agentcmd input")
    link.wait_for()
    assert "/join?t=" in link.input_value()
    nia = person(url, "Nia Park")
    assert nia["role"] == "viewer" and nia["projects"] == ["api"]
    assert errors == []


def test_change_a_role_and_give_every_board(board, browser):
    url, _ = board
    page, errors = open_board(browser, url)
    page.evaluate("openSettings('team')")
    page.locator('.plist li', has_text="Gus Ortiz").locator("[data-pedit]").click()
    sheet = page.locator(".sheet")
    assert sheet.locator(".choice small").first.inner_text()                           # every role says what it can do
    sheet.locator('[name="ps-role"][value="maintainer"]').check()
    sheet.locator('[name="ps-scope"][value="all"]').check()
    assert sheet.locator("#ps-boards").is_hidden()
    sheet.locator("button[type=submit]").click()
    page.wait_for_function("!document.querySelector('.sheet')")
    gus = person(url, "Gus Ortiz")
    assert gus["role"] == "maintainer" and gus["projects"] is None
    page.wait_for_function("document.querySelector('.plist').textContent.includes('Gus Ortiz · Maintainer · sees every board')")
    _call(url + f"/people/{gus['login']}", "PATCH", {"role": "guest", "projects": ["api"]})   # as it was, for the tests after
    assert errors == []


def test_a_maintainer_makes_a_board_and_shares_it(board, browser):
    url, links = board
    page, errors = open_board(browser, url, links["maya"])
    page.evaluate("boardDialog()")
    page.fill("#nb-title", "Mobile app")
    page.click(".nb button[type=submit]")
    sheet = page.locator(".sheet")
    sheet.locator(".sharelist").wait_for()
    assert "Mobile app is ready" in sheet.inner_text() and "made this board" in sheet.inner_text()
    login = person(url, "Vi Tran")["login"]
    sheet.locator("#sh-add").select_option(login)
    sheet.locator("[data-sadd]").click()
    sheet.locator(f'[data-srm="{login}"]').wait_for()
    assert "mobile-app" in person(url, "Vi Tran")["projects"]
    assert errors == []


def test_an_invitee_first_open_says_their_boards_and_role(board, browser):
    url, links = board
    page, errors = open_board(browser, url, links["vi"], project="api")
    hello = page.locator("#hello")
    hello.wait_for()
    text = hello.inner_text()
    assert "Viewer" in text and "api" in text and "Ann Admin" in text
    hello.locator("[data-hello]").click()
    assert hello.is_hidden()
    page.reload()
    page.wait_for_selector(".col")
    assert page.locator("#hello").is_hidden()                                           # once is enough
    assert errors == []


def test_a_refusal_says_why_and_whom_to_ask(board, browser):
    url, links = board
    page, errors = open_board(browser, url, links["gus"], project="api")
    page.wait_for_function("typeof S.askName === 'string'")
    msg = page.evaluate("api('DELETE', '/tasks/' + S.tasks[0].id).then(() => 'done', (e) => e.message)")
    assert "Guest" in msg and "Ask Ann Admin" in msg and "the host" not in msg
    page.click(".bhead .btn--share")                                                    # a guest sees who can see it, without controls
    sheet = page.locator(".sheet")
    sheet.locator(".sharelist").wait_for()
    assert sheet.locator("#sh-add").count() == 0 and sheet.locator("[data-srm]").count() == 0
    assert "can change who sees this board" in sheet.inner_text()
    assert errors == []


def test_on_a_phone_the_share_sheet_is_a_bottom_sheet(board, browser):
    url, _ = board
    page, errors = open_board(browser, url, width=390, height=844, view="backlog")
    page.click(".bhead .btn--share")
    page.locator(".sheet .sharelist").wait_for()
    box = page.locator(".sheet").bounding_box()
    assert abs(box["y"] + box["height"] - 844) < 2 and box["width"] >= 389            # pinned to the bottom, full width
    small = page.eval_on_selector_all(".sheet button, .sheet select", "els => els.filter(e => e.offsetParent && e.getBoundingClientRect().height < 44).map(e => e.outerHTML.slice(0, 60))")
    assert small == []
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert errors == []
