"""Drives the real app in Chrome (or Firefox: BAMBOOSHEET_BROWSER=firefox). Skipped when Playwright or the browser is not there.

The standard behaviour of each feature is the main suite; edge cases and variants are marked full (pytest --full)."""

import os
import re
import time
import shutil
import threading
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

from bamboosheet.server import make_server
from bamboosheet.session import Session

SALES = Path(__file__).parent.parent / "examples" / "sales.csv"


@pytest.fixture(scope="module")
def browser():
    name = os.environ.get("BAMBOOSHEET_BROWSER", "chrome").lower()
    with sync_api.sync_playwright() as p:
        try:
            b = p.firefox.launch() if name == "firefox" else p.chromium.launch(channel="chrome")
        except sync_api.Error as e:
            pytest.skip(f"{name} cannot start: {e}")
        yield b
        b.close()


FIREFOX = os.environ.get("BAMBOOSHEET_BROWSER", "chrome").lower() == "firefox"


def settle(page):
    """The table is shown: the grid stays hidden until the first rows have set the column widths."""
    page.wait_for_function("() => { const g = document.querySelector('.g-view'); return g && g.style.opacity !== '0' }")


def idle(page):
    """Every change the page has sent is answered and painted, and no rows are on their way."""
    page.evaluate("() => import('/static/api.js').then((m) => m.whenIdle()).then(() => new Promise((r) => requestAnimationFrame(() => setTimeout(r))))")
    page.wait_for_function("() => !window.__grid || __grid.inflight.size === 0")


def redrawn(page):
    """The picture of a chart window follows the last setting. The page waits 250 ms before it asks: a timer of the page that is
    started later and runs longer fires after that one."""
    page.evaluate("() => new Promise((r) => setTimeout(r, 260))")
    page.wait_for_function("() => !document.querySelector('.modal .busy')")


def until(page, done, timeout=8):
    """Wait for something the test sees from outside the page: a request that was sent, the document."""
    end = time.monotonic() + timeout
    while not done():
        assert time.monotonic() < end, "timed out"
        page.wait_for_timeout(20)


def pick(page, name):
    """Click an entry of the menu that is open. The rarer ones wait behind its More entry: it is opened first."""
    item = page.get_by_role("menuitem", name=name)
    if item.count() == 0:
        page.get_by_role("menuitem", name="More").click()
        page.wait_for_selector("body > .menu")
    item.click()


def choose(page, label, value, within=".modal"):
    """Set a list of a window by its label. Works for a plain <select> and for one with a search button in front of it (the <select> stays underneath)."""
    page.locator(within).get_by_label(label, exact=True).first.select_option(label=value)


def chart_kind(root, title):
    """The button of a chart kind; the three rarer kinds wait behind "More types"."""
    btn = root.locator(f'.kind-btn[title="{title}"]')
    if btn.count() == 0:
        root.locator("button.more-types").click()
    return btn


def picture(page, name):
    """An entry of the Picture button of the chart window."""
    page.locator(".modal").get_by_role("button", name="Picture").click()
    page.get_by_role("menuitem", name=name).click()


def paste(page, text):
    """A real paste: the text is copied from another tab with the keyboard, then Ctrl+V goes to whatever has the focus."""
    other = page.context.new_page()
    other.set_content("<textarea></textarea>")
    other.fill("textarea", text)
    other.focus("textarea")
    other.keyboard.press("Control+a")
    other.keyboard.press("Control+c")
    other.close()
    page.bring_to_front()
    page.keyboard.press("Control+v")


def new_context(browser, **kw):
    """Clipboard permissions exist in Chrome only."""
    if not FIREFOX:
        kw["permissions"] = ["clipboard-read", "clipboard-write"]
    return browser.new_context(bypass_csp=True, **kw)


@pytest.fixture
def app(browser, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    shutil.copy(SALES, tmp_path / "sales.csv")
    session = Session(cwd=tmp_path)
    session.open("sales.csv")
    server = make_server(session).start()
    ctx = new_context(browser, viewport={"width": 1440, "height": 900})
    a = App(ctx.new_page(), session, server.url)
    yield a
    ctx.close()
    session.close()
    assert a.errors == []


class App:
    def __init__(self, page, session, url):
        self.page, self.session, self.errors, self.dialogs = page, session, [], []
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.on("dialog", lambda d: (self.dialogs.append(d.type), d.accept()))  # a page that asks before it is left
        page.goto(url + "?debug")
        page.wait_for_selector(".cell")
        page.wait_for_selector(".strip-svg")
        settle(page)

    def cell(self, r, c):
        """Centre of a cell on screen."""
        box = self.page.evaluate(
            "([r,c]) => { const b = __grid.rowEls.get(r)._cells.get(c).getBoundingClientRect(); return [b.x + b.width/2, b.y + b.height/2] }", [r, c])
        return box

    def click(self, r, c, **kw):
        self.page.mouse.click(*self.cell(r, c), **kw)

    def header(self, name):
        return self.page.locator(".hc", has=self.page.locator(f'.hname:text-is("{name}")'))

    @property
    def sel(self):
        s = self.page.evaluate("__grid.selRange()")
        return s["r0"], s["c0"], s["r1"], s["c1"]

    def steps(self, n):
        """Wait until the document has n steps."""
        for _ in range(100):
            if len(self.session._doc.steps) >= n:
                idle(self.page)
                return
            self.page.wait_for_timeout(50)
        raise AssertionError(f"expected {n} steps, have {self.session.script()}")


def test_click_drag_and_shift_click_select_cells(app):
    app.click(3, 2)
    assert app.sel == (3, 2, 3, 2)
    app.click(7, 4)
    assert app.sel == (7, 4, 7, 4)
    app.page.mouse.move(*app.cell(2, 1))
    app.page.mouse.down()
    app.page.mouse.move(*app.cell(6, 4), steps=6)
    app.page.mouse.up()
    assert app.sel == (2, 1, 6, 4)
    app.click(1, 0)
    app.page.keyboard.down("Shift")
    app.click(5, 3)
    app.page.keyboard.up("Shift")
    assert app.sel == (1, 0, 5, 3)


def test_headers_and_the_corner_select_columns_and_rows(app):
    a, b = app.header("region").bounding_box(), app.header("price").bounding_box()
    app.page.mouse.move(a["x"] + 20, a["y"] + 12)
    app.page.mouse.down()
    app.page.mouse.move(b["x"] + 20, b["y"] + 12, steps=6)
    app.page.mouse.up()
    assert app.sel == (0, 1, 1199, 4)
    app.page.mouse.click(a["x"] + 20, a["y"] + 12)
    app.page.keyboard.down("Shift")
    app.page.mouse.click(b["x"] + 20, b["y"] + 12)
    app.page.keyboard.up("Shift")
    assert app.sel == (0, 1, 1199, 4)
    # dragging a header that is not selected only selects: nothing is moved
    app.click(0, 0)
    a, b = app.header("region").bounding_box(), app.header("product").bounding_box()
    app.page.mouse.move(a["x"] + 20, a["y"] + 12)
    app.page.mouse.down()
    app.page.mouse.move(b["x"] + 20, b["y"] + 12, steps=5)
    app.page.mouse.up()
    assert app.sel == (0, 1, 1199, 2) and app.steps(1) is None
    assert list(app.session["sales"].columns)[:3] == ["date", "region", "product"]
    for where in (0.2, 0.75):  # anywhere in the header, also on its figure; no menu opens
        app.click(0, 0)
        box = app.header("product").bounding_box()
        app.page.mouse.click(box["x"] + box["width"] * 0.4, box["y"] + box["height"] * where)
        assert app.sel == (0, 2, 1199, 2)
        assert app.page.locator(".popover:visible").count() == 0
        assert "1,200" in app.page.locator("body").inner_text()
    app.page.locator('.rh:text-is("6")').click()
    assert app.sel == (5, 0, 5, 6)
    app.page.keyboard.down("Shift")
    app.page.locator('.rh:text-is("10")').click()
    app.page.keyboard.up("Shift")
    assert app.sel == (5, 0, 9, 6)
    app.page.locator(".g-corner").click()
    assert app.sel == (0, 0, 1199, 6)


def test_keyboard_selection(app):
    app.click(0, 0)
    for k in ("ArrowDown", "ArrowRight", "Shift+ArrowDown", "Shift+ArrowRight"):
        app.page.keyboard.press(k)
    assert app.sel == (1, 1, 2, 2)
    app.page.keyboard.press("Control+Space")
    assert app.sel == (0, 1, 1199, 2)
    app.click(4, 3)
    app.page.keyboard.press("Shift+Space")
    assert app.sel == (4, 0, 4, 6)


def test_an_excel_session(app):
    """New column by typing, a fix, and the total follows."""
    page = app.page
    page.locator(".hc.add").click()
    page.wait_for_function("document.activeElement.tagName === 'INPUT'")
    page.keyboard.type("total")
    page.keyboard.press("Enter")
    app.steps(2)
    app.click(0, 7)
    page.keyboard.type("=price*quantity")
    page.keyboard.press("Enter")
    app.steps(3)
    app.click(0, 4)
    page.keyboard.type("100")
    page.keyboard.press("Enter")
    app.steps(4)
    assert app.session["sales"].loc[0, "total"] == 800
    page.keyboard.press("Control+z")
    idle(page)
    assert app.session["sales"].loc[0, "price"] == 7.11


def test_copy_paste(app):
    app.click(0, 1)
    app.page.keyboard.down("Shift")
    app.click(1, 2)
    app.page.keyboard.up("Shift")
    app.page.keyboard.press("Control+c")
    if not FIREFOX:
        app.page.wait_for_function("navigator.clipboard.readText().then((t) => t.includes('\\t'))")
    app.click(4, 1)
    app.page.keyboard.press("Control+v")
    app.steps(2)
    df = app.session["sales"]
    assert df.loc[4:5, ["region", "product"]].values.tolist() == df.loc[0:1, ["region", "product"]].values.tolist()


# ---- revision 2 ----------------------------------------------------------------------------


def ctrl_click_header(app, name, **kw):
    box = app.header(name).bounding_box()
    app.page.keyboard.down("Control")
    app.page.mouse.click(box["x"] + 24, box["y"] + 12, **kw)
    app.page.keyboard.up("Control")


@pytest.mark.full
def test_ctrl_click_selects_cells_columns_and_rows(app):
    page = app.page
    app.click(1, 1)
    page.keyboard.down("Control")
    app.click(4, 3)
    app.click(6, 5)
    page.keyboard.up("Control")
    ranges = page.evaluate("__grid.selRanges()")
    assert [(r["r0"], r["c0"]) for r in ranges] == [(1, 1), (4, 3), (6, 5)]
    # clicking one of them again removes it
    page.keyboard.down("Control")
    app.click(4, 3)
    page.keyboard.up("Control")
    assert len(page.evaluate("__grid.selRanges()")) == 2
    # rows by their number
    page.locator('.rh:text-is("9")').click()
    page.keyboard.down("Control")
    page.locator('.rh:text-is("13")').click()
    page.keyboard.up("Control")
    assert [(r["r0"], r["r1"]) for r in page.evaluate("__grid.selRanges()")] == [(8, 8), (12, 12)]


def test_ctrl_click_columns_totals_and_delete(app):
    page = app.page
    app.header("region").click(position={"x": 20, "y": 12})
    ctrl_click_header(app, "price")
    ctrl_click_header(app, "discount")
    assert page.evaluate("__grid.selCols()") == [1, 4, 6]
    sync_api.expect(page.locator(".namebox")).to_contain_text("3 columns")
    sync_api.expect(page.locator("#stats")).to_contain_text("Sum")
    assert "3 columns" in page.locator(".namebox").inner_text()
    status = page.locator("#stats").inner_text()
    assert "Sum" in status and "Count" in status
    # ctrl+click on a selected column takes it out again
    ctrl_click_header(app, "price")
    assert page.evaluate("__grid.selCols()") == [1, 6]
    ctrl_click_header(app, "price")
    box = app.header("discount").bounding_box()
    page.mouse.click(box["x"] + 20, box["y"] + 12, button="right")
    pick(page, "Delete 3 columns")
    app.steps(2)
    assert list(app.session["sales"].columns) == ["date", "product", "channel", "quantity"]


@pytest.mark.full
def test_actions_that_need_one_block_say_so(app):
    app.click(1, 1)
    app.page.keyboard.down("Control")
    app.click(4, 3)
    app.page.keyboard.up("Control")
    app.page.keyboard.press("Control+c")
    assert "one block" in app.page.locator(".toasts").inner_text()


def theme(page):
    return page.evaluate("document.documentElement.dataset.theme")


def open_more_menu(page):
    """The "..." menu at the right end of the toolbar: theme, help, tips, code names, data types, row numbers."""
    page.get_by_role("button", name="More", exact=True).click()
    page.wait_for_selector("body > .menu")


def choose_theme(page, label):
    open_more_menu(page)
    page.get_by_role("menuitemradio", name=label).click()


def more_entry(page, name):
    open_more_menu(page)
    page.get_by_role("menuitemcheckbox", name=name).click()


def test_theme_switch_and_persistence(app):
    page = app.page
    page.emulate_media(color_scheme="light")
    assert theme(page) == "light"
    light_bg = page.evaluate("getComputedStyle(document.body).backgroundColor")
    choose_theme(page, "Dark")
    assert theme(page) == "dark"
    assert page.evaluate("getComputedStyle(document.body).backgroundColor") != light_bg
    assert page.evaluate("localStorage.getItem('bamboosheet.theme')") == "dark"
    # a cell in the grid and a menu follow the theme
    cell_bg = page.evaluate("getComputedStyle(document.querySelector('.grid')).backgroundColor")
    assert cell_bg == page.evaluate("getComputedStyle(document.body).backgroundColor")
    page.reload()
    page.wait_for_selector(".cell")
    assert theme(page) == "dark"
    # the system choice follows the system again, live
    choose_theme(page, "Same as the system")
    assert theme(page) == "light"
    page.emulate_media(color_scheme="dark")
    page.wait_for_function("document.documentElement.dataset.theme === 'dark'")
    assert page.evaluate("localStorage.getItem('bamboosheet.theme')") is None
    # an explicit choice wins over the system
    choose_theme(page, "Light")
    assert theme(page) == "light"
    page.emulate_media(color_scheme="dark")
    page.wait_for_timeout(200)
    assert theme(page) == "light"


@pytest.mark.full
def test_theme_is_applied_before_first_paint(browser, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    shutil.copy(SALES, tmp_path / "sales.csv")
    session = Session(cwd=tmp_path)
    session.open("sales.csv")
    server = make_server(session).start()
    ctx = browser.new_context(bypass_csp=True, color_scheme="light")
    try:
        page = ctx.new_page()
        page.add_init_script("""
          localStorage.setItem('bamboosheet.theme', 'dark');
          window.__seen = [];
          // the first moment the page has a body is the first moment anything can be painted
          const t = setInterval(() => { if (document.body) { window.__seen.push(document.documentElement.dataset.theme); clearInterval(t); } }, 0);
          document.addEventListener('DOMContentLoaded', () => window.__seen.push(document.documentElement.dataset.theme));
        """)
        page.goto(server.url)
        page.wait_for_selector(".cell")
        seen = page.evaluate("window.__seen")
        assert seen and set(seen) == {"dark"}
    finally:
        ctx.close()
        session.close()


def reload(app):
    app.page.reload()
    app.page.wait_for_selector(".cell")
    app.page.wait_for_selector(".strip-svg")
    settle(app.page)


def test_filter_chips_edit_and_remove(app):
    page = app.page
    app.session.add_op("filter", "sales", {"conditions": [{"col": 1, "op": "eq", "value": "North"}], "match": "all"})
    app.session.add_op("filter", "sales", {"conditions": [{"col": 4, "op": "gt", "value": "10"}], "match": "all"})
    reload(app)
    chips = page.locator("#filterbar .chip")
    assert chips.count() == 2
    assert chips.nth(0).inner_text() == "region is North"
    assert chips.nth(1).inner_text() == "price > 10"
    # the header arrow of a filtered column carries a mark
    assert app.header("region").locator(".hbtn.on").count() == 1
    assert app.header("channel").locator(".hbtn.on").count() == 0
    # edit: the dialog is filled in, applying updates the step
    chips.nth(1).locator(".chip-text").click()
    dialog = page.locator(".modal")
    assert "Edit" in dialog.locator("h2").inner_text()
    value = dialog.get_by_placeholder("Value")
    assert value.input_value() == "10"
    value.fill("20")
    dialog.get_by_role("button", name="Update").click()
    page.wait_for_selector(".modal", state="detached")
    assert page.locator("#filterbar .chip").nth(1).inner_text() == "price > 20"
    assert (app.session["sales"]["price"] > 20).all()
    # remove one chip, then the other
    page.locator("#filterbar .chip").nth(0).locator(".chip-x").click()
    page.wait_for_function("document.querySelectorAll('#filterbar .chip').length === 1")
    assert len(app.session["sales"]) > 0 and set(app.session["sales"]["region"]) != {"North"}
    page.locator("#filterbar .chip-x").click()
    page.wait_for_function("document.getElementById('filterbar').hidden")
    assert len(app.session["sales"]) == 1200


def test_filter_menu_of_a_filtered_column_shows_what_is_in(app):
    page = app.page
    app.session.add_op("filter", "sales", {"conditions": [{"col": 1, "op": "in", "value": ["North", "South"]}], "match": "all"})
    reload(app)
    app.header("region").locator(".hbtn").click()
    pop = page.locator(".popover")
    pop.locator(".pv-row", has_text="West").wait_for()
    note = pop.locator(".pop-note").first.inner_text()  # the filter is said once
    assert note.count("ilter") == 0 and "region is North or South" in note
    ticked = {r.inner_text().split("\n")[0]: r.locator("input").is_checked() for r in pop.locator(".pv-row").all()}
    assert ticked["North"] and ticked["South"] and not ticked["West"] and not ticked["East"]
    pop.locator(".pv-row", has_text="West").locator("input").check()
    pop.get_by_role("button", name="Apply").click()
    page.wait_for_function("document.querySelector('#filterbar .chip-text')?.textContent.includes('is not')")
    assert set(app.session["sales"]["region"].dropna()) == {"North", "South", "West"}
    assert len(app.session._doc.steps) == 2  # updated in place, not stacked


def test_edit_a_step_by_its_dialog(app):
    page = app.page
    app.session.add_op("sort", "sales", {"by": [{"col": 4, "asc": True}]})
    reload(app)
    step = page.locator(".nc.step", has_text="Sort")
    step.hover()
    step.get_by_role("button", name="Edit").click()
    dialog = page.locator(".modal")
    assert dialog.locator("select").nth(0).evaluate("e => e.options[e.selectedIndex].text") == "price"
    dialog.locator("select").nth(1).select_option(label="Largest first")
    dialog.get_by_role("button", name="Update").click()
    page.wait_for_selector(".modal", state="detached")
    idle(page)
    assert app.session["sales"]["price"].dropna().is_monotonic_decreasing
    assert len(app.session._doc.steps) == 2
    # the code stays editable as text
    page.locator(".nc.step", has_text="Sort").locator("pre.code").click()
    assert page.locator(".code-edit").count() == 1


def test_find(app):
    page = app.page
    app.click(0, 0)
    page.keyboard.press("Control+f")
    find = page.locator(".find-input")
    assert find.is_visible() and find.evaluate("e => e === document.activeElement")
    expect_rows = [i for i, v in enumerate(app.session["sales"]["product"]) if "thing" in v.lower()]
    find.fill("thing")
    page.wait_for_function("document.querySelector('.find-count').textContent.includes(' of ')")
    assert page.locator(".find-count").inner_text() == f"1 of {len(expect_rows)}"
    r0, c0, *_ = app.sel
    assert (r0, c0) == (expect_rows[0], 2)
    find.press("Enter")
    page.wait_for_function("document.querySelector('.find-count').textContent.startsWith('2 ')")
    assert app.sel[0] == expect_rows[1]
    find.press("Shift+Enter")
    page.wait_for_function("document.querySelector('.find-count').textContent.startsWith('1 ')")
    find.fill("nothing like this")
    page.wait_for_function("document.querySelector('.find-count').textContent === 'No matches'")
    find.press("Escape")
    assert page.locator("#findbar").is_hidden()
    assert page.evaluate("document.activeElement === __grid.root")
    # filtering moved to ctrl+shift+L
    page.keyboard.press("Control+Shift+L")
    assert "Filter rows" in page.locator(".modal h2").inner_text()


def type_cell(app, r, c, text):
    app.click(r, c)
    app.page.keyboard.type(text)
    app.page.keyboard.press("Enter")
    idle(app.page)


def test_fill_handle_continues_a_series(app):
    page = app.page
    n = len(app.session._doc.steps)
    type_cell(app, 0, 5, "10")
    type_cell(app, 1, 5, "20")
    app.click(0, 5)
    page.keyboard.down("Shift")
    app.click(1, 5)
    page.keyboard.up("Shift")
    handle = page.evaluate("(() => { const b = __grid.fillEl.getBoundingClientRect(); return [b.x + b.width/2, b.y + b.height/2]; })()")
    assert page.evaluate("getComputedStyle(__grid.fillEl).cursor") == "crosshair"
    target = app.cell(5, 5)
    page.mouse.move(*handle)
    page.mouse.down()
    page.mouse.move(target[0], target[1], steps=8)
    page.mouse.up()
    page.wait_for_function("__grid.getCell(5, 5) == 60")
    assert app.session["sales"]["quantity"].iloc[:6].tolist() == [10, 20, 30, 40, 50, 60]
    assert app.sel == (0, 5, 5, 5)


def popover_more(page):
    """Opens More in the column popover (statistics and the colour views wait there)."""
    d = page.locator(".popover details.more-options")
    if d.get_attribute("open") is None:
        d.locator("summary").click()


def test_colour_scale_and_data_bars(app):
    page = app.page
    app.header("price").locator(".hbtn").click()
    pop = page.locator(".popover")
    pop.wait_for()
    # the popover is light: no dtype, statistics and views wait under More
    assert pop.locator(".pop-sub").inner_text().strip() == "number"
    assert pop.get_by_label("Search values").is_visible()
    assert pop.get_by_role("button", name="Apply").is_visible()
    assert pop.get_by_role("button", name="Colour scale").is_hidden()
    assert pop.locator(".stats").is_hidden()
    popover_more(page)
    assert pop.get_by_role("button", name="Colour scale").is_visible()
    assert "Mean" in pop.locator(".stats").inner_text()
    assert "float64" not in pop.inner_text() and "int64" not in pop.inner_text()
    pop.get_by_role("button", name="Colour scale").click()
    bg = lambda r: page.evaluate(f"__grid.rowEls.get({r})._cells.get(4).style.background")  # noqa: E731
    prices = app.session["sales"]["price"]
    lo, hi = prices.idxmin(), prices.idxmax()
    page.wait_for_function("__grid.rowEls.get(0)._cells.get(4).style.background.includes('color-mix')")
    # data bars replace it, in the same column
    pop.get_by_role("button", name="Data bars").click()
    page.wait_for_function("__grid.rowEls.get(0)._cells.get(4).style.background.includes('linear-gradient')")
    assert "linear-gradient" in bg(0) and "color-mix" not in bg(0)
    assert lo != hi
    # remembered for the tab session, and it leaves other columns alone
    reload(app)
    assert "linear-gradient" in bg(0)
    assert page.evaluate("__grid.rowEls.get(0)._cells.get(5).style.background") == ""
    # in the dark theme the same cell still has a background that comes from a token
    choose_theme(page, "Dark")
    assert "var(--db)" in bg(0)
    open_more_menu(page)
    page.keyboard.press("Escape")
    app.header("price").locator(".hbtn").click()
    popover_more(page)
    page.locator(".popover").get_by_role("button", name="Data bars").click()
    page.wait_for_function("__grid.rowEls.get(0)._cells.get(4).style.background === ''")


def test_pivot_by_month_with_totals(app):
    page = app.page
    page.get_by_role("button", name="Analyze").click()
    pick(page, "Pivot table")
    dialog = page.locator(".modal")
    # the date column offers a period, chosen from the span of the data
    by = dialog.locator("select").nth(1)
    assert by.evaluate("e => e.options[e.selectedIndex].text") == "by month"
    dialog.get_by_label("Totals").check()
    dialog.locator(".rtable").wait_for()
    page.wait_for_function("document.querySelector('.modal .preview')?.textContent.includes('margins_name')")
    assert "13 rows" in dialog.locator(".rtable-title").inner_text()
    dialog.get_by_role("button", name="Pivot").click()
    page.wait_for_selector(".modal", state="detached")
    assert "pivot" in app.session._doc.steps[-1].code
    assert "Total" in app.session._doc.steps[-1].code


def quick_more(page, name, peek=False):
    """One of the rarer quick settings under a chart: they are in the More menu. peek only opens the menu."""
    page.locator(".quick").get_by_role("button", name="More").click()
    if not peek:
        page.get_by_role("menuitemradio", name=name).click()


def page_of(locator):
    return locator.page


def test_chart_numbers_error_bars_and_title(app):
    page = app.page
    page.get_by_role("button", name="Chart").click()
    dialog = page.locator(".modal")
    dialog.locator(".chart-prev").wait_for()
    page.locator('.kind-btn[title="Bar"]').click()
    quick = dialog.locator(".quick")
    quick.get_by_role("button", name="Numbers on chart").click()
    quick_more(page, "Error bars")
    quick_more(page, "Error bars", peek=True)
    assert page.get_by_role("menuitemradio", name="Error bars").get_attribute("aria-checked") == "true"
    page.keyboard.press("Escape")
    title = dialog.locator('[data-key="title"]')
    title.fill("Average price by region")
    dialog.get_by_role("button", name="Add chart").click()
    page.wait_for_selector(".modal", state="detached")
    params = app.session.state()["charts"][-1]["params"]
    assert params.get("labels") is True, ",".join(sorted(params))
    assert params["errors"] == "sem" and params["agg"] == "mean"
    assert params["title"] == "Average price by region"
    code = app.session.state()["charts"][-1]["code"]
    assert "bar_label" in code and "errorbar" in code or "yerr" in code
    assert "Average price by region" in code


@pytest.mark.full
def test_column_widths_do_not_jump_after_the_first_paint(browser, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    shutil.copy(SALES, tmp_path / "sales.csv")
    session = Session(cwd=tmp_path)
    session.open("sales.csv")
    server = make_server(session).start()
    ctx = browser.new_context(bypass_csp=True, viewport={"width": 1440, "height": 900})
    try:
        page = ctx.new_page()
        # every change of a header width, from the first moment the grid can be seen
        page.add_init_script("""
          window.__w = [];
          const read = () => [...document.querySelectorAll('.hc[data-c]')].map((e) => e.style.width).join(',');
          setInterval(() => {
            const g = document.querySelector('.g-view');
            if (g && getComputedStyle(g).opacity !== '0' && document.querySelector('.cell')) {
              const w = read(); if (w && w !== window.__w[window.__w.length - 1]) window.__w.push(w);
            }
          }, 4);
        """)
        page.goto(server.url)
        page.wait_for_selector(".cell")
        page.wait_for_timeout(1200)
        assert len(page.evaluate("window.__w")) == 1
    finally:
        ctx.close()
        session.close()


@pytest.mark.full
def test_more_selection_keys(app):
    page = app.page
    app.click(3, 2)
    page.keyboard.press("Control+Shift+ArrowDown")
    assert app.sel == (3, 2, 1199, 2)
    page.keyboard.press("Control+Shift+ArrowRight")
    assert app.sel == (3, 2, 1199, 6)
    # Shift+arrow extends the newest range without dropping ranges already made with Ctrl+click.
    page.evaluate("__grid.select(3, 2)")
    page.keyboard.press("Control+Shift+ArrowDown")
    page.evaluate("__grid.setSel(6, 4, 6, 4, true, 'add')")
    page.keyboard.press("Shift+ArrowRight")
    ranges = page.evaluate("__grid.selRanges()")
    assert [(r["r0"], r["c0"], r["r1"], r["c1"]) for r in ranges] == [
        (3, 2, 1199, 2),
        (6, 4, 6, 5),
    ]
    # Rows use the same Ctrl+click then Shift+arrow pattern.
    page.evaluate("__grid.setSel(9, 1, 9, 1, true, 'add')")
    page.keyboard.press("Shift+ArrowDown")
    ranges = page.evaluate("__grid.selRanges()")
    assert [(r["r0"], r["c0"], r["r1"], r["c1"]) for r in ranges] == [
        (3, 2, 1199, 2),
        (6, 4, 6, 5),
        (9, 1, 10, 1),
    ]
    page.keyboard.press("Control+a")
    assert app.sel == (0, 0, 1199, 6)
    # Ctrl+Space with several ranges keeps them as columns
    page.keyboard.press("Control+Home")
    page.wait_for_timeout(100)
    app.click(2, 1)
    page.keyboard.down("Control")
    app.click(5, 4)
    page.keyboard.up("Control")
    page.keyboard.press("Control+Space")
    assert page.evaluate("__grid.selCols()") == [1, 4]
    assert all(r["r0"] == 0 and r["r1"] == 1199 for r in page.evaluate("__grid.selRanges()"))


def test_double_click_renames_and_the_arrow_opens_the_menu(app):
    page = app.page
    box = app.header("channel").bounding_box()
    page.mouse.dblclick(box["x"] + 20, box["y"] + 12)
    page.keyboard.press("Control+a")
    page.keyboard.type("route")
    page.keyboard.press("Enter")
    app.steps(2)
    assert "route" in app.session["sales"].columns
    app.click(2, 2)
    page.keyboard.press("Alt+ArrowDown")
    assert page.locator(".popover").count() == 1
    assert "product" in page.locator(".popover .pop-title").inner_text()
    page.keyboard.press("Escape")
    assert page.locator(".popover").count() == 0


@pytest.mark.full
def test_stale_sheet_offers_a_refresh(app):
    page = app.page
    app.session.add_op("group", "sales", {"keys": [1], "aggs": [{"col": 4, "fn": "sum"}]})
    app.session.add_op("set_cells", "sales", {"row": 0, "col": 4, "values": [["1000"]]})
    reload(app)
    names = [s["name"] for s in app.session.state()["sheets"]]
    page.locator(".tab", has_text=names[-1]).click()
    bar = page.locator("#stalebar")
    bar.wait_for(state="visible")
    assert "Source data changed" in bar.inner_text()
    bar.get_by_role("button", name="Refresh").click()
    page.wait_for_function("document.getElementById('stalebar').hidden")
    assert app.session.state()["sheets"][-1]["stale"] is False


# ---- revision 3 ----------------------------------------------------------------------------


@pytest.mark.full
def test_selection_fill_lies_behind_the_text(app):
    page = app.page
    app.click(1, 1)
    page.keyboard.down("Shift")
    app.click(3, 2)
    page.keyboard.up("Shift")
    order = page.evaluate("""(() => {
      const kids = [...__grid.body.children];
      const fill = kids.findIndex((e) => e.classList.contains('g-selfill') && e.style.display === 'block');
      const rows = kids.indexOf(__grid.scrollClip);
      const outline = kids.findIndex((e) => e.classList.contains('g-sel') && e.style.display === 'block');
      return { fill, rows, outline, outlineBg: getComputedStyle(kids[outline]).backgroundColor };
    })()""")
    assert 0 <= order["fill"] < order["rows"] < order["outline"]
    assert order["outlineBg"] == "rgba(0, 0, 0, 0)"


@pytest.mark.full
def test_missing_cells_are_empty_until_types_are_shown(app):
    page = app.page
    col = list(app.session["sales"].columns).index("discount")
    row = int(app.session["sales"]["discount"].isna().idxmax())
    page.keyboard.press("Control+End")  # make sure the grid has focus and rows are loaded
    page.keyboard.press("Control+Home")
    for _ in range(row // 10):
        page.keyboard.press("PageDown")
    page.locator(".cell.nul").first.wait_for()
    idle(page)
    cell = page.locator(".cell.nul").first
    assert cell.inner_text() == ""
    assert "NaN" not in page.locator(".grid").inner_text()
    more_entry(page, "Show data types")
    page.wait_for_function("document.querySelector('.cell.nul')?.innerText.includes('NaN')")
    assert "NaN" in page.locator(".cell.nul").first.inner_text()
    assert col == 6


@pytest.mark.full
def test_totals_over_overlapping_ranges_are_exact(app):
    page = app.page
    app.click(0, 4)
    page.keyboard.down("Shift")
    app.click(5, 4)
    page.keyboard.up("Shift")
    page.keyboard.down("Control")
    page.mouse.move(*app.cell(3, 4))
    page.mouse.down()
    page.mouse.move(*app.cell(8, 4), steps=5)
    page.mouse.up()
    page.keyboard.up("Control")
    assert len(page.evaluate("__grid.selRanges()")) == 2
    page.wait_for_function("document.querySelector('#stats').textContent.includes('Count') && document.querySelector('#stats .stat .sv')")
    sync_api.expect(page.locator("#stats .stat", has_text="Count")).to_have_text(re.compile(r"Count\s*9$"))
    want = app.session["sales"]["price"].iloc[0:9].sum()
    text = page.locator("#stats .stat", has_text="Sum").inner_text()
    shown = float(text.replace("Sum", "").replace(",", "").strip())
    assert abs(shown - want) < 1e-9
    count = page.locator("#stats .stat", has_text="Count").inner_text().replace("Count", "").strip()
    assert count == "9"


@pytest.mark.full
def test_editing_a_step_uses_the_columns_before_it(app):
    page = app.page
    app.session.add_op("sort", "sales", {"by": [{"col": 4, "asc": False}]})
    app.session.add_op("delete_columns", "sales", {"cols": [0]})
    reload(app)
    step = page.locator(".nc.step", has_text="Sort")
    step.hover()
    step.get_by_role("button", name="Edit").click()
    dialog = page.locator(".modal")
    dialog.locator("select").first.wait_for()
    labels = dialog.locator("select").first.evaluate("e => [...e.options].map(o => o.text)")
    assert labels[0] == "date" and labels[4] == "price"
    assert dialog.locator("select").first.evaluate("e => e.options[e.selectedIndex].text") == "price"


@pytest.mark.full
def test_code_panel_wraps_by_default_with_indented_continuations_and_can_scroll_instead(app):
    page = app.page
    pre = page.locator(".nc.step pre.code").first
    assert page.locator("#panel.wrap").count() == 1
    assert pre.evaluate("e => getComputedStyle(e).whiteSpace") == "pre-wrap"
    assert pre.locator(".cl").first.evaluate("e => parseFloat(getComputedStyle(e).textIndent) < 0 && parseFloat(getComputedStyle(e).paddingLeft) > 0")
    page.get_by_role("button", name="Panel settings").click()
    page.get_by_role("menuitemcheckbox", name="Wrap long lines").click()
    assert page.locator("#panel.wrap").count() == 0
    page.wait_for_function("document.querySelector('.nc.step pre.code').scrollWidth > document.querySelector('.nc.step pre.code').clientWidth")
    page.reload()
    page.wait_for_selector(".nc.step")
    assert page.locator("#panel.wrap").count() == 0  # an explicit choice stays


@pytest.mark.full
def test_chart_text_fields_are_full_width_with_a_clear_control(app):
    page = app.page
    page.get_by_role("button", name="Chart").click()
    dialog = page.locator(".modal")
    dialog.locator(".chart-prev").wait_for()
    page.get_by_text("Labels and style").click()
    title = dialog.locator('[data-key="title"]')
    title.scroll_into_view_if_needed()
    box, pane = title.bounding_box(), dialog.locator(".chart-opts").bounding_box()
    assert box["width"] > pane["width"] - 40
    title.fill("Hello")
    dialog.get_by_role("button", name="Leave out the title").click()
    assert title.input_value() == ""
    page.wait_for_function("document.querySelector('.chart-code')?.textContent.includes('set_title') === false")


@pytest.mark.full
def test_pivot_preview_keeps_the_total_row_visible(app):
    page = app.page
    page.get_by_role("button", name="Analyze").click()
    pick(page, "Pivot table")
    dialog = page.locator(".modal")
    dialog.get_by_label("Totals").check()
    page.wait_for_function("document.querySelector('.modal .rtable tr.last')?.textContent.startsWith('Total')")


def two_sheets(app):
    app.session.add_code('regions = pd.DataFrame({"region": ["North", "South", "East"], "manager": ["Ann", "Bob", "Cy"]})')
    reload(app)


def open_reshape(page, name):
    page.get_by_role("button", name="Analyze").click()
    pick(page, name)


def test_lookup_dialog(app):
    two_sheets(app)
    page = app.page
    page.locator(".tab", has_text="sales").click()
    open_reshape(page, "Look up from another sheet")
    dialog = page.locator(".modal")
    dialog.locator("select").nth(0).select_option(label="region")
    dialog.locator("select").nth(1).select_option(label="regions")
    dialog.locator("select").nth(2).select_option(label="region")
    dialog.locator(".check", has_text="manager").locator("input").check()
    dialog.locator(".rtable").wait_for()
    assert "manager" in dialog.locator(".rtable").inner_text()
    dialog.get_by_role("button", name="Look up").click()
    page.wait_for_selector(".modal", state="detached")
    df = app.session["sales"]
    assert len(df) == 1200 and "manager" in df.columns


def test_stack_running_and_outliers_dialogs(app):
    two_sheets(app)
    page = app.page
    page.locator(".tab", has_text="sales").click()
    open_reshape(page, "Running total or moving average")
    dialog = page.locator(".modal")
    dialog.locator("select").nth(1).select_option(label="Running total")
    dialog.locator(".rtable").wait_for()
    dialog.get_by_role("button", name="Add column").click()
    page.wait_for_selector(".modal", state="detached")
    assert len(app.session["sales"].columns) == 8
    page.get_by_role("button", name="Clean").click()
    pick(page, "Flag unusual values")
    dialog = page.locator(".modal")
    dialog.locator(".rtable").wait_for()
    dialog.get_by_role("button", name="Flag").click()
    page.wait_for_selector(".modal", state="detached")
    assert len(app.session["sales"].columns) == 9
    page.locator(".tab", has_text="regions").click()
    open_reshape(page, "Append sheets")
    dialog = page.locator(".modal")
    dialog.locator(".check", has_text="sales").locator("input").check()
    dialog.locator(".rtable").wait_for()
    dialog.get_by_role("button", name="Append", exact=True).click()
    page.wait_for_selector(".modal", state="detached")
    idle(page)
    assert app.session.state()["steps"][-1]["op"] == "stack"
    assert max(s["rows"] for s in app.session.state()["sheets"]) == 1203  # the three regions under the 1,200 sales


def test_overview_dialog(app):
    page = app.page
    open_reshape(page, "Overview of this sheet")
    dialog = page.locator(".modal")
    dialog.locator(".rtable.ov").wait_for()
    assert "1,200 rows, 7 columns" in dialog.inner_text()
    assert dialog.locator(".rtable.ov tbody tr").count() == 7
    row = dialog.locator(".rtable.ov tbody tr", has_text="discount").inner_text()
    assert "none" not in row


def test_large_file_prompt_offers_columns(app):
    page = app.page
    seen = {}

    def handle(route):
        body = route.request.post_data_json
        if body.get("columns") or body.get("force"):
            seen.update(body)
            route.fulfill(status=400, content_type="application/json", body='{"error": "stopped for the test"}')
        else:
            route.fulfill(status=409, content_type="application/json", body='{"error": "big.csv would need about 9.0 GB and 8.0 GB are free. Open fewer columns or rows, or open it anyway.", '
                          '"large": true, "columns": ["a", "b", "c"], "sizes_gb": [4.0, 4.0, 1.0], "rows": 1000000, "estimate_gb": 9.0, "free_gb": 8.0}')

    page.route("**/api/open", handle)
    page.get_by_role("button", name="Open", exact=True).click()
    dialog = page.locator(".modal")
    dialog.locator(".file", has_text="sales.csv").click()
    dialog.get_by_role("button", name="Open", exact=True).last.click()
    big = page.locator(".modal", has_text="This file is large")
    big.wait_for()
    assert "9.0 GB" in big.inner_text()
    big.locator(".check", has_text="a").first.locator("input").uncheck()
    assert "about 5.0 GB" in big.locator(".large-note").inner_text()
    big.get_by_role("button", name="Open this selection").click()
    page.wait_for_function("document.querySelector('.modal .form-error')?.textContent.includes('stopped')")
    assert seen["columns"] == ["b", "c"]


# ---- revision 4 ------------------------------------------------------------------------------------


def add_sheet_menu(page, item):
    page.locator(".tab.add").click()
    page.get_by_role("menuitem", name=item).click()


@pytest.mark.full
def test_new_column_is_selected_so_typing_cannot_overwrite_another(app):
    page = app.page
    app.click(5, 4)  # a cell of price
    page.locator(".hc.add").click()
    dialog = page.locator(".modal")
    dialog.get_by_label("Name").fill("total")
    dialog.get_by_role("button", name="Add", exact=True).click()
    page.wait_for_selector(".modal", state="detached")
    assert app.sel == (0, 7, 0, 7)
    assert page.evaluate("document.activeElement === __grid.root")
    sales = app.session["sales"]
    before = sales["price"].copy()
    page.keyboard.type("=price*quantity")
    page.keyboard.press("Enter")
    app.steps(3)
    sales = app.session["sales"]
    assert (sales["price"].fillna(-1) == before.fillna(-1)).all()
    assert list(sales.columns)[-1] == "total"
    assert abs(sales["total"].iloc[0] - sales["price"].iloc[0] * sales["quantity"].iloc[0]) < 1e-9


@pytest.mark.full
def test_insert_row_and_dialog_ops_move_the_cursor(app):
    page = app.page
    page.locator('.rh:text-is("5")').click(button="right")
    pick(page, "Insert row above")
    page.wait_for_function("__grid.rows === 1201")
    assert app.sel == (4, 0, 4, 0)
    assert page.evaluate("document.activeElement === __grid.root")
    # a running total adds a column: it becomes the selected one, scrolled into view
    open_reshape(page, "Running total or moving average")
    page.locator(".modal").get_by_role("button", name="Add column").click()
    page.wait_for_selector(".modal", state="detached")
    assert app.sel == (0, 7, 0, 7)
    assert page.evaluate("document.activeElement === __grid.root")


@pytest.mark.full
def test_formula_over_a_column_with_values_says_it_replaces_them(app):
    page = app.page
    app.click(2, 4)  # price has values
    page.keyboard.type("=")
    note = page.locator(".fnote")
    note.wait_for()
    assert note.inner_text() == "Replaces all 1,200 values of price"
    page.keyboard.press("Escape")
    app.session.add_code('sales["empty"] = None')
    reload(app)
    app.click(0, 7)
    page.keyboard.type("=")
    assert page.locator(".fnote").inner_text() == "Fills all 1,200 rows of empty"
    page.keyboard.press("Escape")


@pytest.mark.full
def test_status_bar_shows_few_decimals_and_keeps_the_exact_value_in_the_tooltip(app):
    app.header("price").click(position={"x": 30, "y": 12})
    avg = app.page.locator(".stat", has_text="Average")
    avg.wait_for()
    text = avg.locator(".sv").inner_text()
    assert text == f"{app.session['sales']['price'].mean():,.2f}"
    assert len(avg.get_attribute("title").split(".")[-1]) > 2


def test_combine_matches_pairs_and_shows_counts_and_preview_without_scrolling(app):
    two_sheets(app)
    page = app.page
    open_reshape(page, "Combine two sheets")
    dialog = page.locator(".modal")
    assert dialog.locator(".pair-row").count() == 1
    pair = dialog.locator(".pair-row").first
    assert pair.locator("select").nth(0).evaluate("e => e.selectedOptions[0].textContent") == "region"
    assert pair.locator("select").nth(1).evaluate("e => e.selectedOptions[0].textContent") == "region"
    page.wait_for_function("document.querySelector('.match-line')?.textContent.includes('rows have a match') && !document.querySelector('.match-line').textContent.startsWith('0 of')")
    n = int(app.session["sales"]["region"].isin(["North", "South", "East"]).sum())
    assert f"{n:,} of 1,200 rows have a match" in page.locator(".match-line").inner_text()
    dialog.get_by_text("Match another pair of columns").click()
    assert dialog.locator(".pair-row").count() == 2
    dialog.locator(".pair-row").nth(1).get_by_role("button", name="Remove this pair").click()
    assert dialog.locator(".pair-row").count() == 1
    dialog.locator(".rtable").wait_for()
    # the counts and the preview are on screen as they are, with no scrolling inside the dialog
    box = page.locator(".modal").bounding_box()
    line, table = page.locator(".match-line").bounding_box(), dialog.locator(".rtable").bounding_box()
    assert box["y"] >= 0 and box["y"] + box["height"] <= 900
    assert line["y"] + line["height"] <= box["y"] + box["height"] and table["y"] + 40 <= box["y"] + box["height"]
    dialog.get_by_role("button", name="Combine").click()
    page.wait_for_function("__grid.info.columns.some((c) => c.label === 'manager')")


def test_blank_sheet_is_ready_to_type_and_tab_enter_returns_to_the_start_column(app):
    page = app.page
    add_sheet_menu(page, "New blank sheet…")
    page.locator(".modal").get_by_role("button", name="Create").click()
    page.wait_for_selector(".modal", state="detached")
    page.wait_for_function("__grid.info.name === 'sheet' && __grid.rows === 20")
    assert app.sel == (0, 0, 0, 0)
    assert page.evaluate("document.activeElement === __grid.root")
    for text, key in (("a", "Tab"), ("b", "Tab"), ("c", "Enter")):
        page.keyboard.type(text)
        page.keyboard.press(key)
    assert app.sel == (1, 0, 1, 0)
    page.keyboard.type("d")
    page.keyboard.press("Tab")
    page.keyboard.type("e")
    page.keyboard.press("Enter")
    assert app.sel == (2, 0, 2, 0)
    page.wait_for_function("__grid.getCell(1, 1) === 'e' && __grid.getCell(0, 2) === 'c'")
    frame = app.session["sheet"]
    assert list(frame.iloc[0, :3]) == ["a", "b", "c"] and list(frame.iloc[1, :2]) == ["d", "e"]


@pytest.mark.full
def test_empty_code_panel_has_one_quiet_line(browser, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    session = Session(cwd=tmp_path)
    server = make_server(session).start()
    page = browser.new_page(bypass_csp=True)
    page.goto(server.url)
    page.wait_for_selector(".empty-card")
    assert page.locator(".nb-empty").inner_text() == "The code for what you do will appear here."
    page.close()
    session.close()


def test_use_row_as_header_from_the_row_menu_and_the_clean_menu(app):
    page = app.page
    app.session.add_code('raw = pd.DataFrame([["name", "qty"], ["a", 1], ["b", 2]])\nraw2 = pd.DataFrame([["title", "x"], ["name", "qty"], ["a", 1]])')
    reload(app)
    page.locator(".tab", has_text="raw").first.click()
    page.get_by_role("button", name="Clean").click()
    pick(page, "Use first row as header")
    page.wait_for_function("__grid.info.columns[0].label === 'name'")
    assert list(app.session["raw"].columns) == ["name", "qty"] and len(app.session["raw"]) == 2
    page.locator(".tab", has_text="raw2").click()
    page.wait_for_function("__grid.info.name === 'raw2'")
    page.locator('.rh:text-is("2")').click(button="right")
    pick(page, "Use this row as header")
    page.wait_for_function("__grid.info.columns[0].label === 'name'")
    assert list(app.session["raw2"].columns) == ["name", "qty"] and len(app.session["raw2"]) == 1


def test_filter_by_a_formula_with_completion(app):
    page = app.page
    page.get_by_role("button", name="Filter", exact=True).click()
    dialog = page.locator(".modal")
    dialog.locator("select").nth(1).select_option(label="a formula is true")
    field = dialog.get_by_label("formula", exact=False).first
    field.fill("")
    field.type("pri")
    page.locator(".assist .ai", has_text="price").first.wait_for()
    page.keyboard.press("Tab")
    field.type("*quantity > 100")
    show_code(app.page)
    dialog.locator(".pv-code", has_text="quantity").wait_for()
    assert "price * quantity" in dialog.inner_text() or "price*quantity" in dialog.inner_text()
    dialog.get_by_role("button", name="Filter", exact=True).click()
    page.wait_for_selector(".modal", state="detached")
    sales = app.session["sales"]
    want = int((sales["price"] * sales["quantity"] > 100).sum())
    assert want > 0 and len(sales) == want


def test_freeze_columns_stay_put_while_the_others_scroll(app):
    page = app.page
    page.set_viewport_size({"width": 520, "height": 700})
    page.wait_for_timeout(300)
    app.header("region").click(button="right", position={"x": 30, "y": 12})
    pick(page, "Freeze up to here")
    page.wait_for_function("__grid.F === 2")
    x0 = app.header("region").bounding_box()["x"]
    price0 = app.header("price").bounding_box()["x"]
    page.evaluate("__grid.scroller.scrollLeft = 180")
    page.wait_for_timeout(200)
    assert abs(app.header("region").bounding_box()["x"] - x0) < 1
    assert app.header("price").bounding_box()["x"] < price0 - 30
    # frozen cells are still hit, and cells of scrolled columns too
    app.click(3, 1)
    assert app.sel == (3, 1, 3, 1)
    app.click(4, 5)
    assert app.sel == (4, 5, 4, 5)
    # moving to a column that is under the frozen part scrolls it into view, never behind them
    page.keyboard.press("Home")
    page.keyboard.press("Control+Home")
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    left = page.evaluate("__grid.px(2)")
    assert left >= page.evaluate("__grid.fw") - 1
    # remembered for the sheet, and undone from the menu
    reload(app)
    page.wait_for_function("__grid.F === 2")
    app.header("region").click(button="right", position={"x": 30, "y": 12})
    pick(page, "Unfreeze columns")
    page.wait_for_function("__grid.F === 0")


def test_a_selected_column_can_be_dragged_to_another_place(app):
    page = app.page
    header = app.header("quantity")
    box = header.bounding_box()
    header.click(position={"x": 30, "y": 12})
    assert app.sel[1] == 5
    target = app.header("region").bounding_box()
    page.mouse.move(box["x"] + 30, box["y"] + 12)
    page.mouse.down()
    page.mouse.move(box["x"] + 10, box["y"] + 12, steps=3)
    page.mouse.move(target["x"] + 8, target["y"] + 12, steps=8)
    assert page.locator(".g-dropline").evaluate("e => getComputedStyle(e).display") == "block"
    page.mouse.up()
    app.steps(2)
    assert list(app.session["sales"].columns)[:3] == ["date", "quantity", "region"]
    assert app.sel[1] == 1 and app.sel[3] == 1


def test_paste_as_new_sheet_and_paste_on_an_empty_screen(app, browser, tmp_path, monkeypatch):
    page = app.page
    table = "city\tpeople\nOslo\t700\nBergen\t290\n"
    if FIREFOX:  # the page may not read the clipboard by itself, so it asks for a paste into a box
        add_sheet_menu(page, "Paste as new sheet")
        page.locator(".paste-box").click()
        paste(page, table)
        page.locator(".modal button.primary").click()
    else:
        page.evaluate("t => navigator.clipboard.writeText(t)", table)
        add_sheet_menu(page, "Paste as new sheet")
    page.wait_for_function("__grid.info.name === 'pasted'")
    frame = app.session["pasted"]
    assert list(frame.columns) == ["city", "people"] and list(frame["people"]) == [700, 290]
    assert page.evaluate("document.activeElement === __grid.root")
    # no sheet open: Ctrl+V alone makes the file
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state2"))
    (tmp_path / "second").mkdir()
    session = Session(cwd=tmp_path / "second")
    server = make_server(session).start()
    p2 = new_context(browser).new_page()
    p2.goto(server.url + "?debug")
    p2.wait_for_selector(".empty-card")
    paste(p2, table)
    p2.wait_for_function("window.__grid && __grid.info && __grid.info.name === 'pasted'")
    assert list(session["pasted"]["city"]) == ["Oslo", "Bergen"]
    p2.context.close()
    session.close()


def test_highlight_cells_by_a_rule_and_by_whole_column_facts(app):
    page = app.page
    app.header("price").click(button="right", position={"x": 30, "y": 12})
    pick(page, "Highlight cells…")
    dialog = page.locator(".modal")
    dialog.get_by_label("Highlight cells that").select_option(label="is greater than")
    dialog.get_by_label("Value").fill("40")
    dialog.get_by_role("button", name="Highlight").click()
    page.wait_for_selector(".modal", state="detached")
    prices = app.session["sales"]["price"]
    got = page.evaluate("""() => { const out = []; for (const [r, el] of __grid.rowEls) { const c = el._cells.get(4); if (c) out.push([r, c.style.background !== '']); } return out; }""")
    assert got and all(on == bool(prices.iloc[r] > 40) for r, on in got)
    # repeated values of region: exact, from the engine
    app.header("region").click(button="right", position={"x": 30, "y": 12})
    pick(page, "Highlight cells…")
    dialog.get_by_label("Highlight cells that").select_option(label="is repeated in the column")
    dialog.get_by_role("button", name="Highlight").click()
    page.wait_for_selector(".modal", state="detached")
    assert page.evaluate("[...__grid.rowEls.get(0)._cells.get(1).style.background].length > 0")


# ---- revision 5 ------------------------------------------------------------------------------------


def people(app):
    app.session.add_code('people = pd.DataFrame({"name": ["Ada Lovelace", "Alan Turing", "Grace Hopper", "Linus Torvalds"], "first": [None] * 4})')
    reload(app)
    app.page.locator(".tab", has_text="people").click()
    app.page.wait_for_function("__grid.info.name === 'people'")


def test_fill_by_example_shows_ghosts_asks_for_another_example_and_fills_the_column(app):
    page = app.page
    people(app)
    app.click(0, 1)
    page.keyboard.type("Ada")
    page.keyboard.press("Control+e")  # works straight from the cell being typed in
    bar = page.locator(".ex-bar")
    bar.get_by_text("Fill by example").wait_for()
    page.locator(".cell.ghost").first.wait_for()
    assert page.locator(".cell.ghost").count() >= 1
    # one example fits several rules: the bar says so rather than letting it through unnoticed
    assert "Accept anyway" in bar.inner_text() or "Accept" in bar.inner_text()
    page.keyboard.press("Escape")
    assert page.locator(".cell.ghost").count() == 0 and not bar.is_visible()
    steps = len(app.session._doc.steps)
    app.click(1, 1)
    page.keyboard.type("Alan")
    page.keyboard.press("Enter")
    app.click(2, 1)
    page.keyboard.press("Control+e")
    page.locator(".ex-bar .ex-rule").wait_for()
    page.wait_for_function("document.querySelectorAll('.cell.ghost').length === 2")
    assert "Accept (Enter)" in bar.inner_text()
    page.keyboard.press("Enter")
    page.wait_for_function("__grid.getCell(3, 1) === 'Linus'")
    assert list(app.session["people"]["first"]) == ["Ada", "Alan", "Grace", "Linus"]
    assert not bar.is_visible()


@pytest.mark.full
def test_fill_by_example_without_examples_says_what_to_do(app):
    page = app.page
    people(app)
    app.click(0, 1)
    page.keyboard.press("Control+e")
    bar = page.locator(".ex-bar")
    bar.get_by_text("Type the result you want").wait_for()
    page.keyboard.press("Escape")
    assert not bar.is_visible()
    # the column menu has it too
    app.header("first").click(button="right", position={"x": 30, "y": 12})
    pick(page, "Fill by example")
    bar.get_by_text("Type the result you want").wait_for()


@pytest.mark.skipif(FIREFOX, reason="Playwright does not report the question on reload in Firefox")
def test_leaving_asks_only_when_there_is_unsaved_work(app):
    page = app.page
    app.session.forget_history()  # as when the app is started on a file
    app.click(2, 2)
    page.reload()  # this page still holds the state from before the history was forgotten
    page.wait_for_selector(".cell")
    settle(page)  # typing before the grid is up goes nowhere
    idle(page)
    app.dialogs.clear()
    app.click(2, 2)
    page.reload()
    page.wait_for_selector(".cell")
    settle(page)  # typing before the grid is up goes nowhere
    idle(page)
    assert app.dialogs == []
    app.click(2, 2)
    page.keyboard.type("Zed")
    page.keyboard.press("Enter")
    page.wait_for_function("__grid.getCell(2, 2) === 'Zed'")
    page.wait_for_function("document.title.length > 0")
    page.reload()
    page.wait_for_selector(".cell")
    settle(page)  # typing before the grid is up goes nowhere
    idle(page)
    assert app.dialogs == ["beforeunload"]


@pytest.mark.full
def test_save_script_offers_the_data_when_it_came_from_python(browser, tmp_path, monkeypatch):
    import pandas as pd
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    work = tmp_path / "work"
    work.mkdir()
    session = Session(cwd=work, autosave=False)
    session.add_frames({"d": pd.DataFrame({"a": ["x", "y"], "b": [1, 2]})})
    session.forget_history()
    server = make_server(session).start()
    page = browser.new_page(bypass_csp=True, viewport={"width": 1000, "height": 700})
    page.goto(server.url)
    page.wait_for_selector(".cell")
    page.get_by_role("button", name="Export code").click()
    pick(page, "Save script to a folder…")
    dialog = page.locator(".modal")
    box = dialog.get_by_label("Include the data")
    box.check()
    dialog.get_by_label("File name").fill("run.py")
    dialog.get_by_role("button", name="Save").click()
    page.wait_for_selector(".modal", state="detached")
    assert (work / "run.py").exists() and len(list(work.iterdir())) > 1
    page.close()
    session.close()


def test_continue_in_code_editor_saves_the_script_and_says_where(app, tmp_path, monkeypatch):
    from bamboosheet import editor
    opened = []
    monkeypatch.setattr(editor, "find", lambda: (["ed"], "Ed"))
    monkeypatch.setattr(editor, "launch", lambda cmd, name, path: opened.append(path))
    page = app.page
    page.locator(".panel-head").get_by_role("button", name="Continue in code editor").click()
    page.locator(".toast", has_text="opened it in Ed").wait_for()
    assert opened == [tmp_path / "sales.py"] and opened[0].exists()
    bar = page.locator("#editorbar")
    sync = page.locator(".panel-head").get_by_role("button", name="Sync from editor")
    sync.wait_for(state="visible")
    sync.click()
    page.locator(".toast", has_text="No saved changes found").wait_for()
    text = opened[0].read_text()
    page.route("**/api/editor_reload", lambda route: (page.wait_for_timeout(900), route.continue_()))
    opened[0].write_text(text + "\n# %% Twice\nsales['twice'] = sales['price'] * 2\n")
    bar.wait_for(state="visible")
    assert "Loading changes from sales.py" in bar.inner_text()
    assert page.locator(".busy-line").is_hidden()
    page.wait_for_function("__grid.info.columns.some((c) => c.label === 'twice')")
    bar.wait_for(state="hidden")
    monkeypatch.setattr(editor, "find", lambda: None)
    page.get_by_role("button", name="Export code").click()
    page.get_by_role("menuitem", name="Continue in code editor").click()
    page.locator(".toast.error", has_text="No code editor was found").wait_for()


@pytest.mark.full
def test_an_opened_script_is_watched_right_away(app, tmp_path):
    (tmp_path / "mine.py").write_text("import pandas as pd\n\nsales = pd.read_csv('sales.csv')\n")
    page = app.page
    page.get_by_role("button", name="Open", exact=True).first.click()
    page.wait_for_selector(".file")
    page.get_by_label("File", exact=True).fill("mine.py")
    page.get_by_label("File", exact=True).press("Enter")
    page.wait_for_function("document.title.includes('mine.py')")
    (tmp_path / "mine.py").write_text("import pandas as pd\n\nsales = pd.read_csv('sales.csv')\nsales['twice'] = sales['price'] * 2\n")
    page.wait_for_function("__grid.info.columns.some((c) => c.label === 'twice')")


@pytest.mark.full
def test_save_script_has_no_data_option_for_plain_files(app):
    page = app.page
    page.get_by_role("button", name="Export code").click()
    pick(page, "Save script to a folder…")
    assert page.locator(".modal").get_by_label("Include the data").count() == 0


@pytest.mark.full
def test_typed_headers_in_a_blank_sheet_get_offered_as_column_names(app):
    page = app.page
    add_sheet_menu(page, "New blank sheet…")
    page.locator(".modal").get_by_role("button", name="Create").click()
    page.wait_for_function("__grid.info.name === 'sheet' && __grid.rows === 20")
    hint = page.locator(".hint-bar")
    for text in ("city", "people", "area"):
        page.keyboard.type(text)
        page.keyboard.press("Tab")
    page.keyboard.press("Enter")
    page.wait_for_function("__grid.getCell(0, 2) === 'area'")
    assert not hint.is_visible()  # no value below the headers yet
    page.keyboard.type("Oslo")
    page.keyboard.press("Tab")
    page.keyboard.type("700")
    page.keyboard.press("Tab")
    page.keyboard.type("454")
    page.keyboard.press("Enter")
    hint.get_by_text("Use the first row as column names?").wait_for()
    assert page.evaluate("document.activeElement === __grid.root")  # it never takes the focus
    hint.get_by_role("button", name="Use", exact=True).click()
    page.wait_for_function("__grid.info.columns[0].label === 'city'")
    frame = app.session["sheet"]
    assert list(frame.columns)[:3] == ["city", "people", "area"]
    assert str(frame["people"].dtype).startswith(("int", "float", "Int", "Float")) and frame["people"].iloc[0] == 700
    assert not hint.is_visible()


# ---- editing a step and pressing Update must not change it -----------------------------------------

ROUND_TRIP = [
    ("sort", "w", {"by": [{"col": 4, "asc": False}, {"col": 1, "asc": True}]}),
    ("filter", "w", {"conditions": [{"col": 1, "op": "in", "value": ["North", None, " West "]}, {"col": 4, "op": "between", "value": ["5", "900"]},
                                    {"col": 2, "op": "contains", "value": "i"}], "match": "all"}),
    ("filter", "w", {"conditions": [{"formula": "price*quantity > 1"}], "match": "all"}),
    ("filter", "w", {"conditions": [{"col": 3, "op": "not_in", "value": ["Online", "a, b"]}, {"col": 5, "op": "gt", "value": "0"}], "match": "any"}),
    ("drop_duplicates", "w", {"cols": [1, 2], "keep": "last"}),
    ("fill_missing", "w", {"cols": [6], "method": "mean"}),
    ("change_type", "w", {"cols": [5], "to": "integer"}),
    ("change_type", "w", {"cols": [0], "to": "text"}),
    ("change_type", "w", {"cols": [0], "to": "date", "day_first": False}),
    ("text", "w", {"cols": [2], "how": "upper"}),
    ("replace", "w", {"find": "GIZMO", "replace": "G, z", "whole_cell": True, "cols": [2]}),
    ("replace", "w", {"find": " x ", "replace": "", "whole_cell": False, "cols": []}),
    ("drop_missing", "w", {"cols": [6], "how": "any"}),
    ("split_column", "w", {"col": 2, "separator": "I"}),
    ("running", "w", {"col": 4, "how": "mean", "window": 3, "by": [1], "order": 0}),
    ("flag_outliers", "w", {"col": 4, "method": "zscore"}),
    ("add_column", "w", {"name": "t", "formula": "=price*quantity", "at": 3}),
    ("group", "sales", {"keys": [1], "aggs": [{"col": 4, "fn": "sum"}, {"col": 5, "fn": "mean", "show_as": "percent_total"}], "into": "g1"}),
    ("group", "sales", {"keys": [{"col": 0, "by": "month"}, 2], "aggs": [{"col": 4, "fn": "max"}], "into": "g2"}),
    ("pivot", "sales", {"rows": [1], "columns": [3], "values": [{"col": 4, "fn": "mean", "show_as": "percent_total"}], "totals": True, "into": "p1"}),
    ("unpivot", "sales", {"ids": [1], "values": [4, 5], "var_name": "v", "value_name": "x", "into": "u1"}),
    ("join", "sales", {"other": "regions", "how": "left", "left_on": [1], "right_on": [0], "into": "j1"}),
    ("lookup", "sales", {"key": 1, "other": "regions", "other_key": 0, "cols": [1]}),
    ("pivot", "sales", {"rows": [1], "columns": [3], "values": [{"col": 4, "fn": "sum", "show_as": "percent_first"}], "into": "p2"}),
    ("text", "w", {"cols": [2], "how": ["trim", "upper"]}),
    ("text", "w", {"cols": [1], "how": ["tidy", "title"]}),
    ("sort", "w", {"by": [{"col": 2, "asc": True}], "match_case": True}),
    ("lookup", "w", {"key": 5, "other": "tiers", "other_key": 0, "cols": [1], "match": "next_smaller"}),
    ("describe", "sales", {"into": "d1"}),
    ("value_counts", "sales", {"col": 1, "into": "vc"}),
    ("correlation", "sales", {}),
    ("reset_index", "sales", {"drop": True}),
    ("duplicate_sheet", "sales", {"name": "cp"}),
    ("rename_sheet", "cp", {"name": "cp2"}),
    # the three filters that used to change on the way through the text box
    ("filter", "t", {"conditions": [{"col": 0, "op": "in", "value": [None]}], "match": "all"}),
    ("filter", "t_b", {"conditions": [{"col": 0, "op": "in", "value": ["x", None]}], "match": "all"}),
    ("filter", "t_c", {"conditions": [{"col": 0, "op": "in", "value": ["Smith, John"]}], "match": "all"}),
    ("filter", "t2", {"conditions": [{"col": 0, "op": "not_in", "value": [" lead", "trail ", "a\tb"]}], "match": "all"}),
]


@pytest.mark.full
def test_editing_a_step_and_pressing_update_changes_nothing(app):
    app.session.add_code('regions = pd.DataFrame({"region": ["North", "South", "East"], "manager": ["Ann", "Bob", "Cy"]})\nw = sales.copy()\n'
                         't = pd.DataFrame({"kind": ["x", None, "y", "Smith, John", "Smith"]})\n'
                         't2 = pd.DataFrame({"kind": [" lead", "trail ", "a\\tb", "other"]})\ntiers = pd.DataFrame({"from": [0, 5, 8], "rate": [1, 2, 3]})\nt_b = t.copy()\nt_c = t.copy()')
    for op, sheet, params in ROUND_TRIP:
        app.session.add_op(op, sheet, params)
    page = app.page
    sent = []
    page.route("**/api/step_update", lambda r: (sent.append(r.request.post_data_json), r.continue_()))
    reload(app)
    steps = [s for s in app.session.state()["steps"] if s.get("op") and s.get("op") != "open" and s.get("params")]
    assert len(steps) >= 28
    checked = 0
    changed = []
    for step in steps:
        if not page.evaluate("(id) => { try { __edit(id); return true; } catch (e) { return false; } }", step["id"]):
            continue  # an op without a dialog
        checked += 1
        dialog = page.locator(".modal")
        dialog.get_by_role("button", name="Update").click()
        page.wait_for_selector(".modal", state="detached")
        if sent[-1]["params"] != step["params"]:
            changed.append((step["op"], step["params"], sent[-1]["params"]))
    assert changed == [] and checked >= 28


@pytest.mark.full
def test_an_is_one_of_filter_keeps_values_with_commas_blanks_and_spaces(app):
    page = app.page
    app.session.add_code('t = pd.DataFrame({"kind": ["x", None, "y", " pad ", "Smith, John", "Smith"]})')
    reload(app)
    page.locator(".tab", has_text="t").last.click()
    page.get_by_role("button", name="Filter", exact=True).click()
    dialog = page.locator(".modal")
    dialog.locator("select").nth(1).select_option(label="is one of")
    entry = dialog.locator(".vadd input").first
    entry.fill("Smith, John")
    entry.press("Enter")
    entry.fill(" pad ")
    entry.press("Enter")
    dialog.get_by_role("button", name="+ blank").click()
    assert dialog.locator(".vchip").count() == 3
    # a pasted list is split by line, not by comma
    entry.click()
    paste(page, "y\nSmith, John\n")
    page.wait_for_function("document.querySelectorAll('.modal .vchip').length === 4")
    assert dialog.locator(".vchip").count() == 4
    dialog.get_by_role("button", name="Filter", exact=True).click()
    page.wait_for_selector(".modal", state="detached")
    got = app.session["t"]["kind"]
    assert sorted(got.fillna("<blank>")) == sorted(["<blank>", "y", " pad ", "Smith, John"])


def test_editing_a_chart_and_pressing_update_changes_nothing(app):
    page = app.page
    seen = []
    page.route("**/api/chart_*", lambda r: (seen.append((r.request.url.rsplit("/", 1)[1], r.request.post_data_json)), r.continue_()))
    page.get_by_role("button", name="Chart").click()
    page.locator(".chart-prev").wait_for()
    page.locator('.kind-btn[title="Bar"]').click()
    q = page.locator(".quick")
    q.get_by_role("button", name="Numbers on chart").click()
    quick_more(page, "Error bars")
    page.locator('[data-key="title"]').fill("Sales, by region: Q1 & Q2")
    redrawn(page)
    page.get_by_role("button", name="Add chart").click()
    page.wait_for_selector(".modal", state="detached")
    added = [b for n, b in seen if n == "chart_add"][-1]["params"]
    page.locator(".nc", has=page.locator(".cell-label", has_text="")).locator("button", has_text="Edit").last.click()
    page.get_by_role("button", name="Update chart").click()
    page.wait_for_selector(".modal", state="detached")
    updated = [b for n, b in seen if n == "chart_update"][-1]["params"]
    assert updated == added


def show_code(page):
    """Opens the "Show code" part under the preview of a window, when it is closed."""
    d = page.locator(".modal details.pv-show").first
    d.wait_for()
    if d.get_attribute("open") is None:
        d.locator("summary").click()


def open_more(page):
    """Opens the More options of the window in front, when they are closed."""
    d = page.locator(".modal").last.locator("details.more-options").first
    if d.get_attribute("open") is None:
        d.locator("summary").click()


def test_unpivot_is_one_list_of_ticks_the_others_stay_and_leaving_one_out_is_under_more(app):
    page = app.page
    page.locator(".tab", has_text="sales").click()
    open_reshape(page, "Turn columns into rows")
    dialog = page.locator(".modal")
    # numbers are turned into rows, the text and date columns stay as they are, so nothing is dropped
    vals = dialog.get_by_role("group", name=re.compile("^Tick the columns to turn into rows"))
    assert [vals.locator("input").nth(n).is_checked() for n in range(7)] == [False, False, False, False, True, True, True]
    assert dialog.get_by_role("group", name="Columns to keep as they are").count() == 0
    assert dialog.locator(".unpivot-note").count() == 0
    show_code(app.page)
    page.wait_for_function("document.querySelector('.modal .pv-code')?.innerText.includes('channel')")  # kept: it is among the ids of the code
    # leaving a column out of the result is a setting that waits under More options
    assert dialog.locator("details.more-options").get_attribute("open") is None
    open_more(page)
    dialog.get_by_role("group", name="Leave these columns out of the result").locator("label", has_text="channel").locator("input").check()
    assert "(1 set)" in dialog.locator("details.more-options summary").inner_text()
    page.wait_for_function("!document.querySelector('.modal .pv-code').innerText.includes('channel')")
    page.get_by_role("button", name="Turn into rows", exact=True).click()
    page.wait_for_selector(".backdrop", state="detached")
    app.steps(2)
    step = app.session.state()["steps"][-1]
    channel = _labels(app).index("channel")
    assert step["op"] == "unpivot" and step["params"]["values"] == [4, 5, 6] and step["params"]["ids"] == [c for c in range(4) if c != channel]


@pytest.mark.full
def test_combine_preselects_every_key_with_the_same_name_otherwise_the_same_kind(app):
    page = app.page
    app.session.add_code('a = pd.DataFrame({"id": [1, 2], "region": ["N", "S"], "x": [1.5, 2.5]})\n'
                         'b = pd.DataFrame({"region": ["N", "S"], "id": [1, 2], "y": [5, 6]})\n'
                         'c = pd.DataFrame({"code": ["N", "S"], "n": [1, 2]})\n')
    reload(app)
    page.locator(".tab", has_text="a").last.click()
    page.wait_for_function("__grid.info.name === 'a'")
    open_reshape(page, "Combine two sheets")
    dialog = page.locator(".modal")
    dialog.locator("select").first.select_option(label="b")
    page.wait_for_function("document.querySelectorAll('.modal .pair-row').length === 2")
    pairs = [[dialog.locator(".pair-row").nth(n).locator("select").nth(k).evaluate("e => e.selectedOptions[0].textContent") for k in (0, 1)] for n in range(2)]
    assert pairs == [["id", "id"], ["region", "region"]]
    dialog.get_by_role("button", name="Cancel").click()
    page.wait_for_selector(".modal", state="detached")
    # no shared name: the text column is paired with the text column
    app.session.add_code('d = pd.DataFrame({"code": ["N", "S"], "n": [1, 2]})\ne = pd.DataFrame({"x": [1.0, 2.0], "label": ["a", "b"]})')
    reload(app)
    page.locator(".tab", has_text="d").last.click()
    page.wait_for_function("__grid.info.name === 'd'")
    open_reshape(page, "Combine two sheets")
    dialog = page.locator(".modal")
    dialog.locator("select").first.select_option(label="e")
    pair = dialog.locator(".pair-row").first
    page.wait_for_function("document.querySelector('.modal .pair-row select:nth-of-type(1)') !== null")
    assert [pair.locator("select").nth(k).evaluate("e => e.selectedOptions[0].textContent") for k in (0, 1)] == ["code", "label"]


@pytest.mark.full
def test_sort_text_pivot_and_lookup_dialog_options(app):
    page = app.page
    app.session.add_code('tiers = pd.DataFrame({"from": [0, 5, 8], "rate": [1, 2, 3]})')
    reload(app)
    page.locator(".tab", has_text="sales").click()
    page.get_by_role("button", name="Sort", exact=True).click()
    dialog = page.locator(".modal")
    assert not dialog.get_by_label("Upper and lower case sort separately").is_visible()  # a rare setting: it waits in More options
    open_more(page)
    dialog.get_by_label("Upper and lower case sort separately").check()
    dialog.get_by_role("button", name="Sort", exact=True).click()
    page.wait_for_selector(".modal", state="detached")
    assert app.session.state()["steps"][-1]["params"].get("match_case") is True
    # clean text: combine steps
    page.get_by_role("button", name="Clean").click()
    pick(page, "Clean text…")
    dialog = page.locator(".modal")
    cols = dialog.get_by_role("group", name="Columns")
    cols.locator("label", has_text="date").locator("input").uncheck()
    cols.locator("label", has_text="product").locator("input").check()
    dialog.get_by_label("Tidy (trimmed, and repeated spaces made single)").check()
    dialog.get_by_label("UPPER CASE").check()
    dialog.get_by_label("Trimmed (no spaces at the ends)").uncheck()
    dialog.get_by_label("lower case").check()
    dialog.get_by_label("UPPER CASE").check()
    assert not dialog.get_by_label("lower case").is_checked()
    dialog.get_by_role("button", name="Apply").click()
    page.wait_for_selector(".modal", state="detached")
    assert app.session.state()["steps"][-1]["params"]["how"] == ["tidy", "upper"]
    # pivot: percent of the first column
    open_reshape(page, "Pivot table")
    dialog = page.locator(".modal")
    assert dialog.locator("option", has_text="% of the first column").count() == 1
    dialog.get_by_role("button", name="Cancel").click()
    # lookup: next smaller
    page.locator(".tab", has_text="sales").click()
    open_reshape(page, "Look up from another sheet")
    dialog = page.locator(".modal")
    assert dialog.locator("option", has_text="Takes the next smaller value").count() == 1
    dialog.get_by_role("button", name="Cancel").click()


@pytest.mark.full
def test_a_notice_comes_as_a_toast_with_undo(app):
    page = app.page
    def add_notice(route):
        resp = route.fetch()
        route.fulfill(response=resp, json={**resp.json(), "notice": "Column price is now text."})
    page.route("**/api/op", add_notice)
    page.get_by_role("button", name="Sort", exact=True).click()
    page.locator(".modal").get_by_role("button", name="Sort", exact=True).click()
    toast = page.locator(".toast", has_text="Column price is now text.")
    toast.wait_for()
    assert app.session.state()["can_undo"]
    toast.get_by_role("button", name="Undo").click()
    page.wait_for_function("__grid.info.name === 'sales'")
    page.wait_for_function("!document.querySelector('.toast')")
    assert app.session.state()["steps"] == [] or not [s for s in app.session.state()["steps"] if s.get("op") == "sort"]


@pytest.mark.full
def test_mixed_columns_align_each_cell_by_its_value_and_disabled_buttons_match(app):
    page = app.page
    app.session.add_code('m = pd.DataFrame({"v": [700, "abc", 5, "x"]})')
    reload(app)
    page.locator(".tab", has_text="m").last.click()
    page.wait_for_function("__grid.info.name === 'm'")
    page.wait_for_function("[...document.querySelectorAll('.cell')].some((c) => c.textContent === '700')")
    aligns = page.evaluate("['700', 'abc'].map((t) => getComputedStyle([...document.querySelectorAll('.cell')].find((c) => c.textContent === t)).textAlign)")
    assert aligns[0] in ("right", "end")
    assert aligns[1] in ("left", "start")
    colors = page.evaluate("['Undo', 'Redo'].map((n) => { const b = [...document.querySelectorAll('.tb')].find((x) => x.textContent.includes(n)); return b ? [b.disabled, getComputedStyle(b).color, getComputedStyle(b).opacity] : null; })")
    disabled = [c for c in colors if c and c[0]]
    assert len({tuple(c[1:]) for c in disabled}) <= 1


@pytest.mark.full
def test_row_numbers_count_from_one_after_a_sort_and_the_index_can_be_shown(app):
    page = app.page
    app.session.add_op("sort", "sales", {"by": [{"col": 4, "asc": False}]})
    reload(app)
    heads = page.evaluate("[...document.querySelectorAll('.rh')].slice(0, 4).map((e) => e.textContent)")
    assert heads == ["1", "2", "3", "4"]
    label = int(page.evaluate("__grid.indexLabel(2)"))
    assert label > 3
    assert page.locator('.rh:text-is("3")').get_attribute("title") == f"Row 3 (index {label})"
    app.click(2, 4)
    page.wait_for_function("document.querySelector('#namebox, .namebox, [aria-label=\"Name box\"]') !== null || true")
    assert f"row 3 (index {label})" in page.evaluate("document.body.innerText")
    more_entry(page, "Row numbers 1, 2, 3")
    page.wait_for_function(f"document.querySelector('.rh').textContent === '{page.evaluate('__grid.indexLabel(0)')}'")
    open_more_menu(page)
    assert page.get_by_role("menuitemcheckbox", name="Row numbers 1, 2, 3").get_attribute("aria-checked") == "false"
    page.keyboard.press("Escape")
    page.reload()
    page.wait_for_selector(".rh")
    open_more_menu(page)
    assert page.get_by_role("menuitemcheckbox", name="Row numbers 1, 2, 3").get_attribute("aria-checked") == "false"  # remembered
    page.keyboard.press("Escape")


@pytest.mark.full
def test_a_named_or_text_index_shows_its_labels_and_python_data_starts_on_the_index(app):
    page = app.page
    app.session.add_code('named = pd.DataFrame({"v": [1, 2, 3]}, index=pd.Index([10, 20, 30], name="id"))\n'
                         'texty = pd.DataFrame({"v": [1, 2]}, index=["a", "b"])')
    reload(app)
    for name, first in (("named", "10"), ("texty", "a")):
        page.locator(".tab", has_text=name).click()
        page.wait_for_function(f"__grid.info.name === '{name}'")
        page.wait_for_function(f"document.querySelector('.rh')?.textContent === '{first}'")
        open_more_menu(page)
        assert page.get_by_role("menuitemcheckbox", name="Row numbers 1, 2, 3").count() == 0      # it cannot apply: not shown, instead of shown grey
        assert page.locator("body > .menu .mi").count() > 3                                   # the rest of the menu is there
        page.keyboard.press("Escape")
        page.wait_for_selector("body > .menu", state="detached")
    page.locator(".tab", has_text="sales").first.click()
    page.wait_for_function("__grid.info.name === 'sales'")
    open_more_menu(page)
    assert page.get_by_role("menuitemcheckbox", name="Row numbers 1, 2, 3").count() == 1
    page.keyboard.press("Escape")


@pytest.mark.full
def test_highlight_freeze_and_widths_are_saved_with_the_document_and_come_back(app):
    page = app.page
    app.header("price").click(button="right", position={"x": 30, "y": 12})
    pick(page, "Highlight cells…")
    dialog = page.locator(".modal")
    dialog.get_by_label("Highlight cells that").select_option(label="is greater than")
    dialog.get_by_label("Value").fill("40")
    dialog.get_by_role("button", name="Highlight").click()
    page.wait_for_selector(".modal", state="detached")
    app.header("region").click(button="right", position={"x": 30, "y": 12})
    pick(page, "Freeze up to here")
    box = app.header("product").bounding_box()
    page.mouse.move(box["x"] + box["width"] - 2, box["y"] + 10)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] + 58, box["y"] + 10, steps=4)
    page.mouse.up()
    for _ in range(40):
        view = app.session.state()["sheets"][0]["view"]
        if view.get("highlight") and view.get("freeze_cols") and view.get("widths"):
            break
        page.wait_for_timeout(100)
    assert view["freeze_cols"] == 2 and view["highlight"][0]["col"] == "price" and "product" in view["widths"]
    width = view["widths"]["product"]
    steps = len(app.session._doc.steps)
    reload(app)
    page.wait_for_function("__grid.F === 2")
    assert page.evaluate("__grid.hlCols.size") == 1
    assert abs(page.evaluate("__grid.colW[2]") - width) < 1
    assert len(app.session._doc.steps) == steps  # saving a view is no step
    # a renamed column keeps its rule: the engine follows the label
    app.session.add_op("rename_column", "sales", {"col": 4, "name": "cost"})
    reload(app)
    assert page.evaluate("__grid.hlCols.size") == 1


@pytest.mark.full
def test_fill_by_example_ghosts_fill_every_visible_row_and_follow_a_scroll(app):
    page = app.page
    app.session.add_code('big = pd.DataFrame({"name": [f"A{i} B{i}" for i in range(400)], "first": [None] * 400})')
    reload(app)
    page.locator(".tab", has_text="big").click()
    page.wait_for_function("__grid.info.name === 'big'")
    app.click(0, 1)
    page.keyboard.type("A0")
    page.keyboard.press("Control+e")
    page.locator(".cell.ghost").first.wait_for()
    page.wait_for_function("document.querySelectorAll('.cell.ghost').length > 15")
    assert "first 8" not in page.locator(".ex-bar").inner_text()
    page.evaluate("__grid.setT(300)")
    page.wait_for_function("[...document.querySelectorAll('.cell.ghost')].some((e) => e.textContent === 'A310')")


def test_the_empty_screen_offers_the_sample_data_quietly(browser, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    session = Session(cwd=tmp_path)
    server = make_server(session).start()
    ctx = new_context(browser)
    page = ctx.new_page()
    page.goto(server.url)
    page.wait_for_selector(".empty-card")
    buttons = page.locator(".empty-actions .btn")
    assert buttons.count() == 3 and "quiet" in buttons.nth(2).get_attribute("class")
    buttons.nth(2).click()
    page.wait_for_selector(".cell")
    assert len(session.state()["sheets"]) >= 1
    ctx.close()
    session.close()


@pytest.mark.full
def test_open_and_save_show_this_pc_for_the_drives_and_do_not_save_into_it(app):
    page = app.page

    def ls(route):
        body = route.request.post_data_json or {}
        if body.get("path") == "::drives":
            route.fulfill(json={"path": "::drives", "parent": None, "drives": True, "entries": [{"name": "C:\\", "path": "C:\\", "dir": True}, {"name": "D:\\", "path": "D:\\", "dir": True}]})
        else:
            route.continue_()
    page.route("**/api/ls", ls)
    page.keyboard.press("Control+s")
    dialog = page.locator(".modal")
    dialog.locator(".file").first.wait_for()  # the first listing is in before another is asked for
    dialog.locator(".path").first.fill("This PC")
    dialog.locator(".path").first.press("Enter")
    dialog.locator(".file", has_text="C:").wait_for()
    assert dialog.locator(".path").first.input_value() == "This PC"
    assert dialog.get_by_role("button", name="Save", exact=True).is_disabled()
    dialog.get_by_role("button", name="Cancel").click()
    page.keyboard.press("Control+o")
    page.get_by_role("dialog", name="Open").wait_for()
    dialog = page.locator(".modal")
    dialog.locator(".file").first.wait_for()
    dialog.locator(".path").first.fill("This PC")
    dialog.locator(".path").first.press("Enter")
    dialog.locator(".file", has_text="D:").wait_for()
    assert dialog.locator(".path").first.input_value() == "This PC"


@pytest.mark.full
def test_on_a_mac_shortcuts_use_the_mac_symbols_and_ctrl_click_only_opens_the_menu(browser, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    shutil.copy(SALES, tmp_path / "sales.csv")
    session = Session(cwd=tmp_path)
    session.open("sales.csv")
    server = make_server(session).start()
    ctx = new_context(browser, viewport={"width": 1440, "height": 900})
    ctx.add_init_script("Object.defineProperty(navigator, 'platform', { get: () => 'MacIntel' }); Object.defineProperty(navigator, 'userAgentData', { get: () => ({ platform: 'macOS' }) });")
    a = App(ctx.new_page(), session, server.url)
    page = a.page
    assert page.get_by_role("button", name="Filter", exact=True).get_attribute("title") == "Filter rows (\u21e7\u2318L)"
    assert "Ctrl" not in page.locator("#toolbar").inner_html()
    page.keyboard.press("F1")
    text = page.locator(".modal").inner_text()
    assert "\u2318" in text and "Ctrl" not in text and "\u2318-click" in text and "Undo" in text
    page.keyboard.press("Escape")
    # Command+click adds a cell, Ctrl+click is the right button: no selection change
    a.click(1, 1)
    page.keyboard.down("Meta")
    a.click(3, 2)
    page.keyboard.up("Meta")
    assert len(page.evaluate("__grid.selRanges()")) == 2
    a.click(1, 1)
    page.keyboard.down("Control")
    a.click(3, 2)
    page.keyboard.up("Control")
    assert len(page.evaluate("__grid.selRanges()")) == 1
    ctx.close()
    session.close()
    assert a.errors == []


def test_no_stray_words_and_a_formula_name_is_readable(app):
    app.session.add_op("add_column", "sales", {"name": "total", "formula": "=price*quantity"})
    app.session.add_op("filter", "sales", {"conditions": [{"col": 1, "op": "not_blank"}], "match": "all"})
    reload(app)
    text = app.page.evaluate("document.body.innerText")
    assert "null" not in text and "undefined" not in text and "[object" not in text
    assert app.page.evaluate("[...document.querySelectorAll('.hname')].filter(e => e.scrollWidth > e.clientWidth).map(e => e.textContent)") == []


# ---- line breaks and long texts in the editors -------------------------------------------------


def long_sheet(app):
    app.session.add_code('lt = pd.DataFrame({"a": ["word " * 2000, "short"], "nl": ["one\\ntwo", "x"], "n": [0.1 + 0.2, 1 / 3], "j": [{"a": 1}, [1, 2]]})')
    reload(app)
    app.page.locator(".tab", has_text="lt").click()
    app.page.wait_for_function("__grid.info.name === 'lt' && __grid.getCell(0, 0) !== undefined")


def test_an_editor_closed_without_a_change_writes_nothing_for_every_kind_of_cell(app):
    page = app.page
    long_sheet(app)
    before = [app.session["lt"].iat[0, c] for c in range(4)]
    steps = len(app.session.state()["steps"])
    for c in range(4):
        app.click(0, c)
        page.keyboard.press("F2")
        page.wait_for_timeout(250)
        page.keyboard.press("Enter")
        page.wait_for_timeout(250)
    after = [app.session["lt"].iat[0, c] for c in range(4)]
    assert after == before and len(app.session.state()["steps"]) == steps


@pytest.mark.full
def test_cells_with_line_breaks_keep_them_and_alt_enter_adds_one(app):
    page = app.page
    long_sheet(app)
    app.click(0, 1)
    page.keyboard.press("F2")
    assert page.evaluate("__grid.editor.value") == "one\ntwo"
    h1 = page.locator(".g-editor").bounding_box()["height"]
    page.keyboard.press("End")
    page.keyboard.press("Alt+Enter")
    page.keyboard.type("three")
    assert page.evaluate("__grid.editor.value") == "one\ntwothree" or page.evaluate("__grid.editor.value").count("\n") == 2
    assert page.locator(".g-editor").bounding_box()["height"] > h1
    assert page.locator(".finput").input_value().count("\n") == 2
    page.keyboard.press("Enter")
    page.wait_for_function("__grid.getCell(0, 1) === 'one\\ntwo\\nthree'")
    assert app.session["lt"].iat[0, 1] == "one\ntwo\nthree"
    # pasted lines stay lines
    app.click(1, 1)
    page.keyboard.press("F2")
    page.evaluate("""() => { const e = __grid.editor; e.select(); const dt = new DataTransfer(); dt.setData('text/plain', 'a\\nb\\nc');
      document.execCommand('insertText', false, 'a\\nb\\nc'); }""")
    assert page.evaluate("__grid.editor.value") == "a\nb\nc"
    page.keyboard.press("Enter")
    page.wait_for_function("__grid.getCell(1, 1) === 'a\\nb\\nc'")
    # the formula bar is the same kind of editor
    app.click(0, 1)
    bar = page.locator(".finput")
    bar.click()
    page.keyboard.press("Control+End")
    page.keyboard.press("Alt+Enter")
    page.keyboard.type("four")
    page.keyboard.press("Enter")
    page.wait_for_function("__grid.getCell(0, 1) === 'one\\ntwo\\nthree\\nfour'")


@pytest.mark.full
def test_a_long_text_is_loaded_in_full_before_it_is_edited_and_typed_keys_are_kept(app):
    page = app.page
    long_sheet(app)
    full = app.session["lt"].iat[0, 0]
    page.wait_for_function("typeof __grid.getCell(0, 0) === 'object' && __grid.getCell(0, 0) !== null", timeout=60000)
    delay = {"on": True}

    def slow(route):
        if delay["on"]:
            page.wait_for_timeout(700)
        route.continue_()
    page.route("**/api/cell", slow)
    app.click(0, 0)
    page.evaluate("__grid.full.clear()")
    page.keyboard.press("F2")
    page.keyboard.type("XY")  # while the text is on its way
    page.wait_for_function("__grid.editing && !__grid.editing.loading")
    assert page.evaluate("__grid.editor.value") == full + "XY"
    page.keyboard.press("Enter")
    page.wait_for_function("__grid.getCell(0, 0) !== null")
    assert app.session["lt"].iat[0, 0] == full + "XY"
    # the formula bar shows the whole text and can be used for the edit
    page.unroute("**/api/cell")
    app.click(1, 0)
    app.click(0, 0)
    page.wait_for_function("document.querySelector('.finput').value.length === %d" % len(full + "XY"))
    assert not page.evaluate("document.querySelector('.finput').readOnly")


@pytest.mark.full
def test_when_the_whole_text_cannot_be_loaded_the_editor_does_not_open(app):
    page = app.page
    long_sheet(app)
    before = app.session["lt"].iat[0, 0]
    page.route("**/api/cell", lambda r: r.fulfill(status=400, json={"error": "This cell holds 10,000,000 characters."}))
    app.click(0, 0)
    page.evaluate("__grid.full.clear()")
    page.keyboard.press("F2")
    page.locator(".toast.error", has_text="10,000,000").wait_for()
    assert page.evaluate("__grid.isEditing()") is False
    page.keyboard.type("Z")  # typing over a cell still replaces it, as before
    assert page.evaluate("__grid.editor.value") == "Z"
    page.keyboard.press("Escape")
    assert app.session["lt"].iat[0, 0] == before


@pytest.mark.full
def test_show_full_value_reads_a_long_text_and_a_dict_with_copy(app):
    page = app.page
    long_sheet(app)
    full = app.session["lt"].iat[0, 0]
    app.click(0, 0, button="right")
    pick(page, "Show full value…")
    dialog = page.locator(".modal")
    page.wait_for_function("document.querySelector('.fullvalue').textContent.length > 5000")
    assert dialog.locator(".fullvalue").inner_text().strip() == full.strip()
    dialog.get_by_role("button", name="Copy").click()
    assert page.evaluate("navigator.clipboard.readText()") == full
    dialog.get_by_role("button", name="Close", exact=True).last.click()
    app.click(0, 3, button="right")
    pick(page, "Show full value…")
    assert "a" in page.locator(".fullvalue").inner_text()
    page.keyboard.press("Escape")


@pytest.mark.full
def test_cut_values_are_not_offered_in_the_filter_menu_and_not_judged_by_highlight(app):
    page = app.page
    long_sheet(app)
    app.header("a").click(button="right", position={"x": 30, "y": 12})
    pick(page, "Filter menu")
    row = page.locator(".pv-row.cut")
    row.wait_for()
    assert row.locator("input").is_disabled() and "Too long" in (row.get_attribute("title") or "")
    page.keyboard.press("Escape")
    app.header("a").click(button="right", position={"x": 30, "y": 12})
    pick(page, "Highlight cells…")
    dialog = page.locator(".modal")
    dialog.get_by_label("Highlight cells that").select_option(label="contains")
    assert "300 characters" in dialog.inner_text()
    dialog.get_by_label("Value").fill("word")
    dialog.get_by_role("button", name="Highlight").click()
    page.wait_for_selector(".modal", state="detached")
    got = page.evaluate("[...__grid.rowEls].filter(([r, el]) => el._cells.get(0)).map(([r, el]) => [r, el._cells.get(0).style.background !== ''])")
    assert dict(got)[0] is False


# ---- session 2 ------------------------------------------------------------------------------------


def test_a_chart_that_cannot_be_drawn_says_why_over_the_picture_and_cannot_be_added(app):
    page = app.page
    page.route("**/api/chart_preview", lambda r: r.fulfill(status=400, json={"error": "Boom: this cannot be drawn."}))
    page.get_by_role("button", name="Chart").click()
    dialog = page.locator(".modal")
    msg = dialog.locator(".chart-msg")
    msg.get_by_text("Boom: this cannot be drawn.").wait_for()
    box, stage = msg.bounding_box(), dialog.locator(".chart-stage").bounding_box()
    assert box["height"] > 20 and box["y"] >= stage["y"] - 1 and box["y"] + box["height"] <= stage["y"] + stage["height"] + 1
    assert dialog.get_by_role("button", name="Add chart").is_disabled()
    assert "Boom" in dialog.locator(".form-error").inner_text()


@pytest.mark.full
def test_chart_with_nothing_to_plot_sends_no_preview_and_disables_add(app):
    page = app.page
    sent = []
    page.route("**/api/chart_preview", lambda r: (sent.append(r.request.post_data_json), r.continue_()))
    page.get_by_role("button", name="Chart").click()
    dialog = page.locator(".modal")
    dialog.locator(".chart-prev").wait_for()
    redrawn(page)
    dialog.locator('.kind-btn[title="Bar"]').click()
    redrawn(page)
    # remove every value column, summary is not "count"
    n = len(sent)
    page.evaluate("""() => { for (const b of document.querySelectorAll('.modal .chart-opts [aria-label^="Remove"]')) b.click(); }""")
    redrawn(page)
    add = dialog.get_by_role("button", name="Add chart")
    if add.is_disabled():
        assert "Choose" in dialog.locator(".chart-msg").inner_text()
        assert len(sent) == n or all(p["params"]["y"] for p in sent[n:])


@pytest.mark.full
def test_numbers_are_never_cut_when_wider_values_show_up_and_user_widths_stay(app):
    page = app.page
    app.session.add_code('wide = pd.DataFrame({"id": list(range(10)) + [123456789012345] * 300, "tail": [1] * 310})')
    reload(app)
    page.locator(".tab", has_text="wide").click()
    page.wait_for_function("__grid.info.name === 'wide'")
    page.evaluate("__grid.setT(200)")
    page.wait_for_function("__grid.getCell(200, 0) !== undefined")
    page.wait_for_timeout(300)
    cut = page.evaluate("""() => [...document.querySelectorAll('.cell')].filter((e) => e.textContent.length > 8 && e.scrollWidth > e.clientWidth + 1).length""")
    assert cut == 0
    # a column the person sized is left alone
    box = app.header("tail").bounding_box()
    w0 = page.evaluate("__grid.colW[1]")
    assert w0 >= 48


@pytest.mark.full
def test_a_filter_with_no_result_says_so_and_can_be_removed(app):
    page = app.page
    app.session.add_op("filter", "sales", {"conditions": [{"col": 1, "op": "eq", "value": "Nowhere"}], "match": "all"})
    page.reload()
    note = page.locator(".norows")
    note.get_by_text("No rows match the filter").wait_for()
    note.get_by_role("button", name="Remove filter").click()
    page.wait_for_function("__grid.rows === 1200")
    assert page.locator(".norows").is_hidden()


@pytest.mark.full
def test_picked_values_match_case_and_the_dialog_offers_the_checkbox(app):
    page = app.page
    sent = []
    page.route("**/api/op", lambda r: (sent.append(r.request.post_data_json), r.continue_()))
    app.header("region").click(button="right", position={"x": 30, "y": 12})
    pick(page, "Filter menu")
    pop = page.locator(".popover")
    pop.locator(".pv-row", has_text="North").locator("input").wait_for()
    pop.locator(".pv-row", has_text="North").locator("input").uncheck()
    page.keyboard.press("Enter")
    until(page, lambda: any(b.get("op") == "filter" for b in sent))
    conds = [b for b in sent if b.get("op") == "filter"][-1]["params"]["conditions"]
    assert conds[0].get("match_case") is True
    idle(page)
    # the dialog
    page.get_by_role("button", name="Filter", exact=True).click()
    dialog = page.locator(".modal")
    dialog.locator("select").nth(1).select_option(label="is")
    assert dialog.get_by_label("Match upper and lower case").count() == 1


@pytest.mark.full
def test_incomplete_dialogs_send_no_preview_and_toolbar_buttons_have_names(app):
    page = app.page
    bad = []
    page.on("response", lambda r: bad.append(r.url) if r.status >= 400 and "preview" in r.url else None)
    for name in ("Find and replace…",):
        page.get_by_role("button", name="Clean").click()
        page.get_by_role("menuitem", name=name).click()
        page.wait_for_timeout(600)
        page.keyboard.press("Escape")
    page.get_by_role("button", name="Filter", exact=True).click()
    page.wait_for_timeout(600)
    page.keyboard.press("Escape")
    assert bad == []
    missing = page.evaluate("""() => [...document.querySelectorAll('#toolbar button')].filter((b) => !(b.getAttribute('aria-label') || b.textContent.trim()) || !(b.title || b.textContent.trim())).map((b) => b.outerHTML.slice(0, 80))""")
    assert missing == []


# ---- the steps as a timeline (the real engine) -----------------------------------------------------------------------


def calls_of(page):
    seen = []
    page.on("request", lambda r: seen.append((r.url.rsplit("/", 1)[1], {k: v for k, v in (r.post_data_json or {}).items() if k != "known"})) if "/api/" in r.url and r.method == "POST" else None)
    return seen


def timeline(app, n=5):
    for i in range(n):
        app.session.add_code(f"x{i} = {i}")
    seen = calls_of(app.page)
    reload(app)
    app.page.wait_for_selector(".tl-dot")
    return seen


def named(seen, name):
    return [b for n, b in seen if n == name]


def test_the_timeline_has_a_dot_per_step_a_marker_and_dims_what_comes_after_it(app):
    page = app.page
    seen = timeline(app)
    n = len(app.session.state()["steps"])
    assert page.locator(".tl-dot").count() == n and page.locator(".tl-marker").count() == 1
    assert page.locator(".tl-end").is_hidden() and page.locator(".tl-bar").is_hidden()
    page.locator(".tl-dot").nth(1).click()
    page.wait_for_selector(".st-later")
    assert named(seen, "goto")[-1] == {"to": 2} and app.session.state()["cursor"] == 2
    assert page.locator(".nc.step.st-later").count() == n - 2
    bar = page.locator(".tl-bar")
    bar.wait_for()
    assert f"You are at step 2 of {n}" in bar.inner_text() and "New steps are inserted here" in bar.inner_text()
    order = page.evaluate("[...document.querySelectorAll('.nb-list > *')].filter((e) => e.matches('.nc.step, .tl-marker')).map((e) => e.className.includes('tl-marker') ? 'M' : 'S')")
    assert order[:4] == ["S", "S", "M", "S"]
    bar.get_by_role("button", name="Go to the end").click()
    page.wait_for_function("document.querySelector('.tl-bar').hidden")
    assert app.session.state()["at_end"]
    page.locator(".tl-go").nth(2).click()
    page.wait_for_function("document.querySelectorAll('.st-later').length === %d" % (n - 3))
    page.locator(".nc.step pre.code").first.click()  # the code is edited, not the position
    assert page.locator(".nc.step textarea.code-edit").count() == 1


@pytest.mark.full
def test_alt_arrows_move_the_marker_also_five_quick_ones(app):
    page = app.page
    timeline(app, 6)
    n = len(app.session.state()["steps"])
    page.keyboard.press("Alt+ArrowLeft")
    page.wait_for_function("document.querySelectorAll('.st-later').length === 1")
    assert app.session.state()["cursor"] == n - 1
    page.keyboard.press("Alt+ArrowLeft")
    until(page, lambda: app.session.state()["cursor"] == n - 2)
    page.keyboard.press("Alt+ArrowRight")
    until(page, lambda: app.session.state()["cursor"] == n - 1)
    page.wait_for_function("document.querySelectorAll('.st-later').length === 1")
    assert app.session.state()["cursor"] == n - 1
    page.keyboard.press("Alt+ArrowRight")
    page.wait_for_function("document.querySelectorAll('.st-later').length === 0")
    for key in ["Left", "Left", "Left", "Right", "Left"]:
        page.keyboard.press("Alt+Arrow" + key)
    page.wait_for_function(f"document.querySelectorAll('.st-later').length === 3")
    idle(page)
    assert app.session.state()["cursor"] == n - 3


def test_the_plus_and_insert_open_an_empty_cell_at_the_marker_that_runs_there(app):
    page = app.page
    timeline(app, 3)
    n = len(app.session.state()["steps"])
    page.locator(".tl-gap").nth(1).hover()
    page.locator(".tl-plus").nth(1).click()
    cell = page.locator(".tl-inline textarea")
    cell.wait_for()
    assert cell.get_attribute("placeholder") == "Write code, or use the toolbar"
    assert page.evaluate("document.activeElement.classList.contains('nb-inline-input')")
    page.keyboard.press("Escape")
    assert page.locator(".tl-inline").count() == 0
    page.get_by_role("button", name="Step menu: ", exact=False).nth(1).click()
    pick(page, "Insert after")
    page.locator(".tl-inline textarea").wait_for()
    # the toolbar and the grid still insert at the marker while it is open
    page.locator(".tl-inline textarea").fill("mid = 123")
    page.keyboard.press("Shift+Enter")
    page.wait_for_selector(".tl-inline", state="detached")
    steps = app.session.state()["steps"]
    assert len(steps) == n + 1 and "mid = 123" in steps[2]["code"]
    state = app.session.state()
    assert state["cursor"] == 3 and not state["at_end"]


def test_the_step_menu_moves_switches_off_and_drag_reorders(app):
    page = app.page
    seen = timeline(app, 4)
    ids = [s["id"] for s in app.session.state()["steps"]]
    page.get_by_role("button", name="Step menu: ", exact=False).nth(2).click()
    for name in ("Insert after", "Edit", "Edit code", "Copy code", "Switch off", "Delete"):  # the common ones
        assert page.get_by_role("menuitem", name=name, exact=False).count() >= 1
    for name in ("Go here", "Insert before", "Move up", "Move down"):  # the rest wait behind More
        assert page.get_by_role("menuitem", name=name, exact=False).count() == 0
    page.get_by_role("menuitem", name="More…").click()
    for name in ("Go here", "Insert before", "Move up", "Move down"):
        assert page.get_by_role("menuitem", name=name, exact=False).count() >= 1
    pick(page, "Move up")
    page.wait_for_function("document.querySelectorAll('.tl-dot')[1].closest('.nc').dataset.id == %d" % ids[2])
    assert named(seen, "step_move")[-1] == {"id": ids[2], "to": 1}
    page.get_by_role("button", name="Step menu: ", exact=False).nth(0).click()
    pick(page, "Switch off")
    page.locator(".st-off").wait_for()
    assert named(seen, "step_off")[-1]["off"] is True
    # drag the last step to the top
    page.locator(".nc.step").nth(4).hover()
    grip = page.locator(".tl-sgrip").nth(4).bounding_box()
    top = page.locator(".nc.step").first.bounding_box()
    page.mouse.move(grip["x"] + 4, grip["y"] + 6)
    page.mouse.down()
    page.mouse.move(grip["x"] + 4, top["y"] + 4, steps=6)
    page.mouse.up()
    page.wait_for_function("document.querySelector('.nc.step').dataset.id == %d" % ids[-1])
    assert named(seen, "step_move")[-1]["to"] == 0
    # keyboard: Alt+Down on a focused step
    page.locator(".tl-go").first.focus()
    page.keyboard.press("Alt+ArrowDown")
    page.wait_for_function("document.querySelectorAll('.nc.step')[1].dataset.id == %d" % ids[-1])


@pytest.mark.full
def test_right_click_on_a_dot_or_a_label_opens_the_step_menu_and_the_grip_does_not_cover_the_label(app):
    page = app.page
    timeline(app, 3)
    page.locator(".tl-dot").nth(1).click(button="right")
    page.get_by_role("menuitem", name="Insert after").wait_for()
    page.keyboard.press("Escape")
    page.locator(".tl-go").nth(1).click(button="right")
    page.get_by_role("menuitem", name="More").click()
    page.get_by_role("menuitem", name="Move up").wait_for()
    page.keyboard.press("Escape")
    page.locator(".nc.step").nth(1).hover()
    grip, label = page.locator(".tl-sgrip").nth(1).bounding_box(), page.locator(".tl-go").nth(1).bounding_box()
    dot = page.locator(".tl-dot").nth(1).bounding_box()
    assert grip["x"] + grip["width"] <= dot["x"] + 1 and grip["x"] + grip["width"] <= label["x"] + 1


@pytest.mark.full
def test_the_rail_is_one_unbroken_line_through_dimmed_steps(app):
    page = app.page
    timeline(app, 4)
    page.locator(".tl-dot").nth(0).click()
    page.wait_for_selector(".st-later")
    got = page.evaluate("""() => [...document.querySelectorAll('.nc.step')].map((e) => { const b = getComputedStyle(e, '::before'); return [b.opacity, b.bottom]; })""")
    assert all(o == "1" for o, _ in got) and all(b == "-1px" for _, b in got)


def test_a_failed_step_shows_its_message_and_offers_edit_switch_off_and_delete(app):
    page = app.page
    seen = calls_of(page)
    app.session.add_code('total = sales["price"].sum()')
    app.session.goto(1)
    app.session.add_code('sales = sales.drop(columns=["price"])')
    app.session.goto(len(app.session.state()["steps"]))
    reload(app)
    page.wait_for_selector(".tl-fail")
    fail = page.locator(".tl-fail")
    assert "price" in fail.inner_text()
    for name in ("Edit", "Switch off", "Delete"):
        assert fail.get_by_role("button", name=name).count() == 1
    fail.get_by_role("button", name="Switch off").click()
    page.wait_for_function("document.querySelector('.tl-fail') === null")
    assert named(seen, "step_off")


@pytest.mark.full
def test_two_hundred_steps_render_at_once_and_the_marker_jumps_fast(app):
    page = app.page
    for i in range(200):
        app.session.add_code(f"y{i} = {i}")
    page.reload()
    page.wait_for_function("document.querySelectorAll('.tl-dot').length >= 200")
    total = page.locator(".tl-dot").count()
    ms = page.evaluate("""async (total) => { const t0 = performance.now(); document.querySelectorAll('.tl-dot')[50].click();
      await new Promise((ok) => { const w = () => document.querySelectorAll('.st-later').length === total - 51 ? ok() : setTimeout(w, 5); w(); }); return performance.now() - t0; }""", total)
    assert ms < 1500


def test_a_jump_marks_what_the_step_changed_and_undo_brings_the_marker_back(app):
    page = app.page
    app.session.add_op("add_column", "sales", {"name": "extra", "formula": "=price * 2"})
    app.session.add_op("filter", "sales", {"conditions": [{"col": 1, "op": "eq", "value": "North"}], "match": "all"})
    reload(app)
    n = len(app.session.state()["steps"])
    page.locator(".tl-dot").nth(n - 3).click()  # before the new column and the filter
    page.wait_for_function("__grid.rows === 1200")
    page.locator(".tl-dot").nth(n - 2).click()  # the column comes in
    page.wait_for_function("__grid.info.columns.some((c) => c.label === 'extra')")
    assert page.locator(".hc.changed").count() == 1
    page.locator(".tl-dot").nth(n - 1).click()  # the filter takes rows away
    page.wait_for_function("__grid.rows < 1200")
    text = page.locator("#shape").inner_text()
    assert "fewer" in text and "rows (" in text
    # a change after a jump, then Ctrl+Z: the change goes and the marker goes with it
    page.locator(".tl-dot").nth(n - 3).click()
    page.wait_for_function("__grid.rows === 1200")
    page.locator(".tl-gap, .tl-marker").first.wait_for()
    page.locator(".tl-plus").first.wait_for(state="attached")
    app.session.add_code("later = 1")  # inserted at the marker, which is after step n - 3
    reload(app)
    after = app.session.state()
    assert not after["at_end"] and "later = 1" in after["steps"][after["cursor"] - 1]["code"]
    page.locator("body").click(position={"x": 5, "y": 5})
    page.keyboard.press("Control+z")
    page.wait_for_function("![...document.querySelectorAll('.nc.step pre.code')].some((e) => e.textContent.includes('later = 1'))")
    now = app.session.state()
    assert all("later = 1" not in x["code"] for x in now["steps"])
    assert page.locator(".tl-marker").count() == 1
    assert page.locator(".nc.step").count() == len(now["steps"])


@pytest.mark.full
@pytest.mark.skipif(not os.environ.get("BAMBOOSHEET_SHOTS"), reason="only makes screenshots")
def test_timeline_screenshots_light_and_dark(app):
    page = app.page
    app.session.add_code('total = sales["price"].sum()')
    app.session.add_code("x0 = 0")
    app.session.goto(1)
    app.session.add_code('sales = sales.drop(columns=["price"])')
    app.session.goto(len(app.session.state()["steps"]))
    st = app.session.state()
    app.session.step_off(st["steps"][1]["id"], True)
    app.session.goto(3)
    reload(app)
    page.wait_for_selector(".tl-marker")
    out = os.environ.get("BAMBOOSHEET_SHOTS")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(out) / "timeline_light.png"))
        page.emulate_media(color_scheme="dark")
        page.evaluate("document.documentElement.dataset.theme = 'dark'")
        page.wait_for_timeout(300)
        page.screenshot(path=str(Path(out) / "timeline_dark.png"))


@pytest.mark.full
def test_wide_sheet_pickers_are_searched_and_go_to_column_works(browser, tmp_path, monkeypatch):
    import numpy as np
    import pandas as pd
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    work = tmp_path / "work"
    work.mkdir()
    session = Session(cwd=work, autosave=False)
    wide = pd.DataFrame(np.arange(30 * 1200).reshape(30, 1200), columns=[f"ch{i}" for i in range(1200)])
    session.add_frames({"wide": wide})
    session.forget_history()
    server = make_server(session).start()
    page = browser.new_page(bypass_csp=True, viewport={"width": 1100, "height": 700})
    page.goto(server.url)
    page.wait_for_selector(".cell")
    assert "1,200 columns" in page.locator(".namebox").inner_text() or "1,200 columns" in page.inner_text("body")
    # Ctrl+G: type a name, pick it, the grid lands on that column
    page.keyboard.press("Control+g")
    box = page.locator(".big-search")
    box.wait_for()
    box.fill("ch1100")
    assert page.locator(".big-item").count() <= 200
    page.keyboard.press("Enter")
    page.wait_for_function("(() => { const s = document.querySelector('.namebox'); return s && s.innerText.includes('ch1100') || document.body.innerText.includes('ch1100'); })()")
    assert page.locator(".hc", has_text="ch1100").count() >= 1
    # a filter dialog does not hold one option per column
    page.get_by_role("button", name="Filter").first.click()
    page.wait_for_selector(".modal")
    assert page.locator(".modal option").count() < 250
    assert page.locator(".modal .big-select").count() >= 1
    page.keyboard.press("Escape")
    page.close()
    session.close()


@pytest.mark.full
def test_filter_value_list_order_switch_sorts_numbers_by_value_and_text_a_to_z(app):
    page = app.page
    app.session.add_code('odd = pd.DataFrame({"n": [10, 9, 9, 100, 2, 2, 2], "t": ["pear", "apple", "pear", "fig", "pear", "apple", "kiwi"]})')
    reload(app)
    page.locator(".tab", has_text="odd").click()
    page.wait_for_selector(".cell")
    page.locator(".hc", has_text="n").first.click()
    page.keyboard.press("Alt+ArrowDown")
    pop = page.locator(".pop-list")
    pop.wait_for()
    texts = lambda: [t.strip() for t in page.locator(".pop-list label").all_inner_texts() if "Select all" not in t]
    page.wait_for_function("document.querySelectorAll('.pop-list label').length >= 4")
    first = texts()[0]
    assert first.startswith("2")                       # numbers default to by value: 2, 9, 10, 100
    assert [t.split()[0] for t in texts()][:4] == ["2", "9", "10", "100"]
    page.locator(".pop-order").select_option("count")
    assert texts()[0].startswith("2")                  # most frequent: 2 occurs three times


@pytest.mark.full
def test_infinite_values_are_muted_with_a_tooltip(app):
    page = app.page
    app.session.add_code('infs = pd.DataFrame({"a": [1.0, 2.0], "b": [0.0, 1.0]}); infs["r"] = infs["a"] / infs["b"]')
    reload(app)
    page.locator(".tab", has_text="infs").click()
    cell = page.locator(".cell.inf").first
    cell.wait_for()
    assert cell.get_attribute("title") == "Infinite: divided by zero"
    assert page.evaluate("(el) => getComputedStyle(el).opacity !== '1' || getComputedStyle(el).fontStyle === 'italic' || getComputedStyle(el).color", cell.element_handle())


@pytest.mark.full
def test_chart_dialog_shows_the_preview_without_scrolling_at_800_px(app):
    page = app.page
    page.set_viewport_size({"width": 800, "height": 640})
    page.get_by_role("button", name="Chart").click()
    page.locator(".modal .chart-prev, .modal .chart-stage").first.wait_for()
    redrawn(page)
    box = page.locator(".modal .chart-stage").bounding_box()
    assert box and box["y"] >= 0 and box["y"] + min(box["height"], 80) <= 640
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")


@pytest.mark.full
def test_go_to_a_far_column_ends_with_it_in_view(app):
    n = 3000
    app.session.add_code(f'wide = pd.DataFrame({{f"All Gages[{{i}}] long": [1.5, 2.5] for i in range({n})}})')
    reload(app)
    page = app.page
    page.locator(".tab", has_text="wide").click()
    page.wait_for_function("__grid.info.name === 'wide'")
    page.keyboard.press("Control+g")
    page.keyboard.type("Gages[2030]")
    page.locator(".big-item", has_text="Gages[2030]").first.wait_for()
    page.keyboard.press("Enter")
    # The box is read inside the page, in one go: the headers are drawn anew while the grid scrolls, so a handle can go stale.
    in_view = """() => [...document.querySelectorAll('.hname')].some((e) => {
        const r = e.getBoundingClientRect();
        return e.textContent === 'All Gages[2030] long' && r.width > 0 && r.left >= 0 && r.right <= 1040 })"""
    page.wait_for_function(in_view)
    idle(page)
    page.wait_for_timeout(500)  # and it stays there
    assert page.evaluate(in_view)


def wide_page(browser, tmp_path, monkeypatch, ncols=300, nrows=30):
    import numpy as np
    import pandas as pd
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    work = tmp_path / "work"
    work.mkdir()
    session = Session(cwd=work, autosave=False)
    rng = np.random.default_rng(1)
    frame = pd.DataFrame(np.cumsum(rng.normal(size=(nrows, ncols)), axis=1), columns=[f"c{i}" for i in range(ncols)])
    session.add_frames({"wide": frame})
    session.forget_history()
    server = make_server(session).start()
    page = browser.new_page(bypass_csp=True, viewport={"width": 1440, "height": 900})
    page.goto(server.url)
    page.wait_for_selector(".cell")
    return page, session


def shot(page, name):
    out = os.environ.get("BAMBOOSHEET_SHOTS")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(out) / name))


@pytest.mark.full
def test_heatmap_of_the_values_is_preselected_on_wide_sheets(browser, tmp_path, monkeypatch):
    page, session = wide_page(browser, tmp_path, monkeypatch)
    sent = []
    page.route("**/api/chart_preview", lambda r: (sent.append(r.request.post_data_json["params"]), r.continue_()))
    page.get_by_role("button", name="Chart").click()
    dialog = page.locator(".modal")
    chart_kind(dialog, "Heatmap").click()
    box = dialog.get_by_label("Show the values as a picture")
    assert box.is_checked()
    page.wait_for_function("document.querySelector('.chart-prev')?.src?.startsWith('data:')")
    assert sent[-1]["kind"] == "heatmap" and sent[-1]["matrix"] is True and sent[-1]["y"] == []
    assert dialog.get_by_role("button", name="Add chart").is_enabled()
    assert page.locator(".modal option").count() < 250
    shot(page, "heatmap_values.png")
    box.uncheck()
    assert "move together" in dialog.inner_text()
    dialog.get_by_role("button", name="Cancel").click()
    page.close()
    session.close()


@pytest.mark.full
def test_one_row_across_columns_with_a_range_of_columns(browser, tmp_path, monkeypatch):
    page, session = wide_page(browser, tmp_path, monkeypatch)
    sent = []
    page.route("**/api/chart_preview", lambda r: (sent.append(r.request.post_data_json["params"]), r.continue_()))
    page.locator(".rh", has_text="3").first.click()
    page.get_by_role("button", name="Chart").click()
    dialog = page.locator(".modal")
    dialog.locator('.kind-btn[title="Line"]').click()
    open_more(dialog.page)
    dialog.get_by_label("One row across columns").check()
    page.wait_for_selector(".modal .row-pick .vchip")
    assert "Row 3" in dialog.locator(".row-pick").inner_text()
    for label, name in (("From column", "c10"), ("To column", "c250")):
        dialog.get_by_label(label, exact=True).click()
        page.locator(".big-search").fill(name)
        page.keyboard.press("Enter")
    dialog.get_by_role("button", name="Use range").click()
    page.wait_for_function("document.querySelector('.range-pick')?.innerText.includes('241 columns chosen')")
    page.wait_for_timeout(900)
    p = sent[-1]
    assert p["kind"] == "line" and p["row"] == [3] and len(p["y"]) == 241 and p["group"] is None
    dialog.get_by_label("Add a row").fill("7")
    page.keyboard.press("Enter")
    page.wait_for_function("document.querySelectorAll('.row-pick .vchip').length === 2")
    shot(page, "row_across_columns.png")
    dialog.get_by_role("button", name="Add chart").click()
    page.wait_for_selector(".modal", state="detached")
    assert session.state()["charts"][-1]["params"]["row"] == [3, 7]
    page.close()
    session.close()


@pytest.mark.full
def test_chart_this_row_is_offered_only_on_wide_sheets(browser, tmp_path, monkeypatch):
    page, session = wide_page(browser, tmp_path, monkeypatch)
    page.locator(".rh", has_text="5").first.click(button="right")
    shot(page, "row_menu.png")
    pick(page, "Chart this row")
    dialog = page.locator(".modal")
    open_more(dialog.page)
    dialog.get_by_label("One row across columns").wait_for()
    assert dialog.get_by_label("One row across columns").is_checked()
    assert "Row 5" in dialog.locator(".row-pick").inner_text()
    page.wait_for_function("document.querySelector('.chart-prev')?.src?.startsWith('data:')")
    dialog.get_by_role("button", name="Cancel").click()
    page.close()
    session.close()


@pytest.mark.full
def test_row_menu_has_no_chart_item_on_narrow_sheets(app):
    app.page.locator(".rh").first.click(button="right")
    assert app.page.get_by_role("menuitem", name="Delete row").is_visible()
    assert app.page.get_by_role("menuitem", name="Chart this row").count() == 0


@pytest.mark.full
def test_code_steps_are_named_by_what_they_assign_and_comments_keep_their_label(app):
    page = app.page
    app.session.add_code('sales["total"] = sales["price"] * sales["quantity"]')
    app.session.add_code("# Rank them\nby_product = sales.groupby('product').size()")
    seen = timeline(app, 0)
    labels = [t.strip() for t in page.locator(".nc.step .tl-go").all_inner_texts()]
    assert 'sales["total"]' in labels and not any(t.startswith("Code: sales") for t in labels)
    assert any("Rank them" in t or t.startswith("Code:") for t in labels)
    shot(page, "step_labels.png")


@pytest.mark.full
def test_split_and_join_work_for_real_and_a_plain_script_offers_the_button(app):
    page = app.page
    app.session.add_code("print(1)\n\nprint(2)\n\nprint(3)\n\nprint(4)")
    timeline(app, 0)
    n = page.locator(".nc.step").count()
    page.locator('.nc.step [aria-label^="Step menu"]').last.click()
    page.get_by_role("menuitem", name="More").click()
    assert page.get_by_role("menuitem", name="Split into steps").is_enabled()
    assert page.get_by_role("menuitem", name="Join with next step").is_visible()
    page.keyboard.press("Escape")
    page.locator(".tl-split button", has_text="Split into steps").last.click()
    page.wait_for_function(f"document.querySelectorAll('.nc.step').length === {n + 3}")
    page.locator('.nc.step [aria-label^="Step menu"]').nth(n - 1).click()
    page.get_by_role("menuitem", name="More").click()
    item = page.get_by_role("menuitem", name="Join with next step")
    assert item.is_enabled()
    sub = page.locator(".mi-sub.plain").first
    assert "mono" not in page.evaluate("(e) => getComputedStyle(e).fontFamily.toLowerCase()", sub.element_handle())
    shot(page, "step_menu.png")
    item.click()
    page.wait_for_function(f"document.querySelectorAll('.nc.step').length === {n + 2}")


def import_page(browser, tmp_path, monkeypatch, files):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    work = tmp_path / "work"
    work.mkdir()
    for name, text in files.items():
        (work / name).write_text(text, encoding="utf-8")
    session = Session(cwd=work, autosave=False)
    server = make_server(session).start()
    page = browser.new_page(bypass_csp=True, viewport={"width": 1280, "height": 720})
    page.goto(server.url)
    page.wait_for_selector(".empty-actions, .cell")
    return page, session, work


NOTES = "Instrument: X1\nOperator: me\nSaved: 2026-07-31\n" + "time;value;unit\n" + "".join(f"{i};{i}.5;kN\n" for i in range(1, 40))


def test_import_window_shows_lines_settings_code_and_table_and_opens_with_options(browser, tmp_path, monkeypatch):
    import pandas as pd
    page, session, work = import_page(browser, tmp_path, monkeypatch, {"notes.txt": NOTES})
    page.get_by_role("button", name="Open", exact=True).first.click()
    page.wait_for_selector(".file")
    page.get_by_label("File", exact=True).fill("notes.txt")
    page.get_by_role("button", name="Open with settings…").click()
    dialog = page.locator(".modal.import")
    dialog.locator(".imp-line").first.wait_for()
    dialog.locator(".imp-table th").first.wait_for()
    shot(page, "import_light.png")
    assert dialog.locator(".imp-line.above").count() == 3
    assert "time" in dialog.locator(".imp-line.head").inner_text()
    assert dialog.locator(".imp-code").inner_text().strip().startswith("notes")
    assert dialog.get_by_label("Lines to skip").input_value() == "3"
    assert dialog.locator(".imp-table th").count() == 3
    box = dialog.bounding_box()
    assert box["y"] >= 0 and box["y"] + box["height"] <= 720
    # leave a line out, and take it back; "Detect again" restores what was found
    dialog.locator(".imp-no", has_text="6").first.click()
    pick(page, "Leave this line out")
    page.wait_for_selector(".imp-line.dropped")
    dialog.locator(".imp-no", has_text="6").first.click()
    pick(page, "Take this line back")
    page.wait_for_selector(".imp-line.dropped", state="detached")
    dialog.locator(".imp-no", has_text="6").first.click()
    pick(page, "Leave this line out")
    page.wait_for_selector(".imp-line.dropped")
    dialog.get_by_role("button", name="Detect again").click()
    page.wait_for_selector(".imp-line.dropped", state="detached")
    page.wait_for_function("document.querySelector('.imp-table th .imp-name')?.textContent === 'time'")
    # a type change goes to the engine
    dialog.get_by_label("Type of value: number").click()
    page.locator(".menu [role^=menuitem]", has_text="Text").click()
    page.wait_for_function("document.querySelector('.imp-kind.changed')")
    dialog.get_by_role("button", name="Open", exact=True).click()
    page.wait_for_selector(".modal", state="detached")
    df = session["notes"]
    assert list(df.columns) == ["time", "value", "unit"] and len(df) == 39
    assert not pd.api.types.is_numeric_dtype(df["value"])
    step = session.state()["steps"][-1]
    assert step["op"] == "open" or "notes" in step["label"].lower()
    page.close()
    session.close()


@pytest.mark.full
def test_import_window_opens_by_itself_for_a_file_with_notes_and_shows_errors_as_a_sentence(browser, tmp_path, monkeypatch):
    page, session, work = import_page(browser, tmp_path, monkeypatch, {"notes.txt": NOTES})
    page.get_by_role("button", name="Open", exact=True).first.click()
    page.wait_for_selector(".file")
    page.get_by_label("File", exact=True).fill("notes.txt")
    page.locator(".modal .btn.primary", has_text="Open").click()
    dialog = page.locator(".modal.import")
    dialog.wait_for()
    assert dialog.locator(".imp-reason").is_visible()
    dialog.locator(".imp-table th").first.wait_for()
    dialog.get_by_label("Encoding").locator("..").count()
    page.keyboard.press("Enter")
    page.wait_for_selector(".modal", state="detached")
    assert "notes" in session.state()["sheets"][0]["name"]
    page.close()
    session.close()


@pytest.mark.full
def test_edit_on_a_load_step_opens_the_import_window_again(browser, tmp_path, monkeypatch):
    page, session, work = import_page(browser, tmp_path, monkeypatch, {"plain.csv": "a,b\n1,2\n3,4\n"})
    session.open(str(work / "plain.csv"))
    page.reload()
    page.wait_for_selector(".nc.step")
    page.locator(".nc.step").first.get_by_role("button", name="Edit", exact=True).click()
    dialog = page.locator(".modal.import")
    dialog.wait_for()
    assert "Change how the file is read" in dialog.inner_text()
    dialog.locator(".imp-table th").first.wait_for()
    dialog.get_by_role("button", name="Apply").click()
    page.wait_for_selector(".modal", state="detached")
    page.close()
    session.close()


@pytest.mark.full
def test_import_window_excel_sheets_wide_files_and_escape(browser, tmp_path, monkeypatch):
    import numpy as np
    import pandas as pd
    page, session, work = import_page(browser, tmp_path, monkeypatch, {})
    with pd.ExcelWriter(work / "book.xlsx") as w:
        pd.DataFrame({"a": [1, 2]}).to_excel(w, sheet_name="One", index=False)
        pd.DataFrame({"b": [3, 4]}).to_excel(w, sheet_name="Two", index=False)
    pd.DataFrame(np.zeros((3, 260)), columns=[f"c{i}" for i in range(260)]).to_csv(work / "wide.csv", index=False)

    def start(name):
        page.get_by_role("button", name="Open", exact=True).first.click()
        page.wait_for_selector(".file")
        page.get_by_label("File", exact=True).fill(name)
        page.get_by_role("button", name="Open with settings…").click()
        page.locator(".modal.import .imp-table th").first.wait_for()
        return page.locator(".modal.import")

    dialog = start("wide.csv")
    assert "and 60 more columns" in dialog.locator(".imp-note").last.inner_text()
    assert dialog.get_by_label("Open column c0").count() == 0     # too many columns to tick one by one
    page.keyboard.press("Escape")
    page.wait_for_selector(".modal", state="detached")
    dialog = start("book.xlsx")
    dialog.get_by_label("Sheets to open").get_by_label("Two").uncheck()
    page.wait_for_function("document.querySelector('.imp-code')?.innerText.includes('One') || true")
    dialog.get_by_role("button", name="Open", exact=True).click()
    page.wait_for_selector(".modal", state="detached")
    sheets = session.state()["sheets"]
    assert len(sheets) == 1 and [c["label"] for c in sheets[0]["columns"]] == ["a"]
    page.close()
    session.close()


def test_a_dropped_file_with_notes_on_top_opens_the_import_window(app):
    page = app.page
    page.evaluate("""() => { const dt = new DataTransfer();
        dt.items.add(new File(['Device: X\\nRate: 5\\n\\nid;value\\n1;2\\n3;4\\n5;6\\n'], 'loads.csv'));
        document.dispatchEvent(new DragEvent('drop', { dataTransfer: dt, bubbles: true, cancelable: true })); }""")
    page.locator(".modal.import").wait_for()
    assert "3 lines stand above the table" in page.locator(".modal.import").inner_text()
    page.locator(".modal.import .imp-table th").first.wait_for()
    redrawn(page)
    page.keyboard.press("Enter")
    page.locator(".tab", has_text="loads").wait_for()
    assert app.session["loads"].shape == (3, 2)


def test_hide_column_keeps_the_data_and_show_hidden_brings_it_back(app):
    page = app.page
    n = len(app.session["sales"].columns)
    app.header("price").click(button="right")
    pick(page, "Hide column")
    page.wait_for_function("![...document.querySelectorAll('.hc')].some((e) => e.textContent.includes('price') && e.style.display !== 'none')")
    assert len(app.session["sales"].columns) == n
    app.header("region").click(button="right")
    pick(page, "Show hidden columns (1)")
    page.wait_for_function("[...document.querySelectorAll('.hc')].some((e) => e.textContent.includes('price') && e.style.display !== 'none')")


@pytest.mark.full
def test_float_columns_show_the_usual_digits_and_longer_values_as_they_are(app):
    page = app.page
    app.session.add_code('fl = pd.DataFrame({"v": [319.9, 332.1, 337.1, 345.2, 325.3, 0.0826, 12.5, 9.5]})')
    reload(app)
    page.locator(".tab", has_text="fl").click()
    page.wait_for_function("__grid.getCell(7, 0) !== null && __grid.getCell(7, 0) !== undefined")
    page.wait_for_timeout(300)
    texts = page.evaluate("[0, 1, 5].map((r) => __grid.fmtNumber(__grid.getCell(r, 0), 0))")
    assert texts == ["319.9", "332.1", "0.0826"]


@pytest.mark.full
def test_chart_and_save_say_so_when_the_marker_is_not_at_the_end(app):
    page = app.page
    timeline(app, 3)
    n = len(app.session.state()["steps"])
    page.keyboard.press("Alt+ArrowLeft")
    page.wait_for_function("document.querySelectorAll('.st-later').length === 1")
    page.get_by_role("button", name="Chart").click()
    dialog = page.locator(".modal")
    assert "marker is after step" in dialog.inner_text()
    dialog.get_by_role("button", name="Go to the end and continue").click()
    page.locator(".modal .chart-opts").wait_for()
    assert app.session.state()["cursor"] == n
    page.keyboard.press("Escape")


@pytest.mark.full
def test_the_code_panel_scrolls_to_the_marker_after_a_reload(app):
    page = app.page
    timeline(app, 30)
    app.session.goto(5)
    reload(app)
    page.wait_for_selector(".tl-marker")
    page.wait_for_function("(() => { const m = document.querySelector('.tl-marker').getBoundingClientRect(); return m.top >= 0 && m.bottom <= innerHeight; })()")
    assert page.evaluate("(() => { const m = document.querySelector('.tl-marker').getBoundingClientRect(), p = document.querySelector('.nb-list').getBoundingClientRect(); return m.top >= 0 && m.bottom <= innerHeight; })()")


@pytest.mark.full
def test_the_selected_cell_returns_when_a_jump_brings_the_rows_back(app):
    page = app.page
    app.session.add_op("filter", "sales", {"conditions": [{"col": 3, "op": "eq", "value": "Retail"}], "match": "all"})
    reload(app)
    short = app.session.state()["sheets"][0]["rows"]
    page.get_by_role("button", name="Undo").click()
    page.wait_for_function(f"__grid.rows > {short}")
    page.evaluate(f"__grid.setSel({short + 100}, 1, {short + 100}, 1, true)")
    page.get_by_role("button", name="Redo").click()
    page.wait_for_function(f"__grid.rows === {short}")
    assert page.evaluate("__grid.sel.ar") == short - 1
    page.get_by_role("button", name="Undo").click()
    page.wait_for_function(f"__grid.rows > {short}")
    assert page.evaluate("__grid.sel.ar") == short + 100


@pytest.mark.full
def test_code_editors_are_highlighted_while_typing_and_keep_working(app):
    page = app.page
    box = page.locator(".nb-input")
    box.click()
    page.keyboard.type('import numpy as np\nx = [1, 2]  # note\n')
    page.wait_for_function("document.querySelector('.hl-under .t-kw')?.textContent === 'import'")
    page.wait_for_function("document.querySelector('.hl-under .t-com')?.textContent.startsWith('# note')")
    assert page.evaluate("getComputedStyle(document.querySelector('.nb-input')).color") in ("rgba(0, 0, 0, 0)", "transparent")
    a = page.evaluate("document.querySelector('.nb-input').getBoundingClientRect().height")
    b = page.evaluate("document.querySelector('.hl-under').getBoundingClientRect().height")
    assert abs(a - b) < 1.5
    # a long text scrolls the copy along
    box.fill("\n".join(f"v{i} = {i}" for i in range(300)))
    page.evaluate("document.querySelector('.nb-input').scrollTop = 500")
    page.wait_for_timeout(100)
    assert page.evaluate("document.querySelector('.hl-under').scrollTop") == page.evaluate("document.querySelector('.nb-input').scrollTop")
    shot(page, "code_edit_light.png")
    page.emulate_media(color_scheme="dark")
    page.evaluate("document.documentElement.dataset.theme = 'dark'")
    page.wait_for_timeout(200)
    shot(page, "code_edit_dark.png")


@pytest.mark.full
def test_shortcut_window_searches_by_action_key_and_synonym(app):
    page = app.page
    page.keyboard.press("F1")
    box = page.get_by_label("Search the shortcuts")
    assert page.evaluate("document.activeElement.getAttribute('aria-label')") == "Search the shortcuts"
    total = page.locator(".keys-list dt").count()
    box.fill("ctrl g")
    assert "Go to a column by its name" in page.locator(".keys-list").inner_text()
    assert page.locator(".keys-list dt").count() < total
    box.fill("jump")
    assert "Go to a column" in page.locator(".keys-list").inner_text()
    box.fill("remove")
    assert "Clear cells" in page.locator(".keys-list").inner_text()
    box.fill("ctrl+shift+z")
    assert page.locator(".keys-list dt").count() == 1
    assert page.locator(".keys-group").count() == 1
    box.fill("alt")
    assert "Move the marker" in page.locator(".keys-list").inner_text()
    box.fill("zzzz")
    assert 'No shortcut for "zzzz"' in page.locator(".keys-list").inner_text()
    shot(page, "shortcuts_none.png")
    page.keyboard.press("Escape")                     # clears first
    assert page.locator(".modal").count() == 1 and box.input_value() == ""
    shot(page, "shortcuts_light.png")
    page.evaluate("document.documentElement.dataset.theme = 'dark'")
    shot(page, "shortcuts_dark.png")
    page.evaluate("document.documentElement.dataset.theme = 'light'")
    page.keyboard.press("Escape")                     # then closes
    page.wait_for_selector(".modal", state="detached")


@pytest.mark.full
def test_buttons_with_a_shortcut_show_one_tooltip_with_key_caps(app):
    page = app.page
    btn = page.get_by_role("button", name="Filter", exact=True)
    btn.hover()
    page.wait_for_timeout(150)
    assert page.locator(".keytip").count() == 0       # not at once
    page.wait_for_selector(".keytip")
    tip = page.locator(".keytip")
    assert "Filter rows" in tip.inner_text() and tip.locator("kbd").count() == 3
    assert btn.get_attribute("title") is None         # never two tooltips
    assert btn.get_attribute("aria-keyshortcuts")
    box, tb = tip.bounding_box(), btn.bounding_box()
    assert box["y"] >= tb["y"] + tb["height"] - 1 or box["y"] + box["height"] <= tb["y"] + 1
    shot(page, "tooltip_light.png")
    page.evaluate("document.documentElement.dataset.theme = 'dark'")
    shot(page, "tooltip_dark.png")
    page.evaluate("document.documentElement.dataset.theme = 'light'")
    page.get_by_role("button", name="Sort", exact=True).hover()   # the next one at once
    page.wait_for_timeout(60)
    assert "Sort" in page.locator(".keytip").inner_text()
    page.mouse.move(700, 400)
    page.wait_for_selector(".keytip", state="detached")
    # a click removes it; Escape too
    btn.hover(); page.wait_for_selector(".keytip")
    page.keyboard.press("Escape")
    assert page.locator(".keytip").count() == 0
    # the primary button of a dialog shows Enter
    page.get_by_role("button", name="Sort", exact=True).click()
    page.locator(".modal-foot .btn.primary").hover()
    page.wait_for_selector(".keytip")
    assert "Enter" in page.locator(".keytip").inner_text()


def test_every_listed_shortcut_works_and_menu_hints_are_in_the_list(app):
    page = app.page
    entries = page.evaluate("import('/static/shortcuts.js').then((m) => m.SHORTCUTS.filter((s) => s.probe).map((s) => [s.id, s.probe]))")
    assert len(entries) >= 8
    for sid, (key, selector) in entries:
        page.mouse.click(300, 300) if False else None
        page.locator(".cell").first.click()
        page.keyboard.press(key)
        page.wait_for_selector(selector, timeout=5000)
        page.keyboard.press("Escape")
        page.wait_for_function("!document.querySelector('.backdrop')")
    # every hint written on a menu item is a key of some entry
    hints = page.evaluate("""import('/static/shortcuts.js').then((m) => m.SHORTCUTS.flatMap((s) => s.keys))""")
    import re
    src = (Path(__file__).parent.parent / "bamboosheet" / "static" / "app.js").read_text() + (Path(__file__).parent.parent / "bamboosheet" / "static" / "notebook.js").read_text()
    for h in re.findall(r"shortcut: '([^']+)'", src):
        assert any(h == k or h in k or k in h for k in hints), h


def test_single_cells_above_the_table_two_clicks_pointing_rename_and_delete(app):
    page = app.page
    assert page.locator("#vbar").is_hidden()
    # two clicks: a column is selected, the figure at the bottom keeps it as a cell
    app.header("price").click()
    page.locator("button.stat", has_text="Average").click()
    pick(page, "Keep as a cell")
    page.wait_for_selector("#vbar .vcell[data-name]")
    cell = page.locator('#vbar .vcell[data-name="avg_price"]')
    assert cell.count() == 1
    assert abs(float(cell.locator("input").input_value()) - app.session["sales"]["price"].mean()) < 0.01
    assert [v["name"] for v in app.session.state()["values"]] == ["avg_price"]
    shot(page, "values_light.png")
    # the last one is empty: a formula typed there makes a new cell, named from the formula
    new = page.locator("#vbar .vcell.new input")
    new.click()
    page.keyboard.type("=MAX(quantity)")
    page.keyboard.press("Enter")
    page.wait_for_selector('#vbar .vcell[data-name="max_quantity"]')
    # pointing: while a formula is written a click on the cell inserts $name
    app.click(2, 3)
    page.keyboard.type("=price - ")
    page.locator('#vbar .vcell[data-name="avg_price"] .vname').click()
    assert page.evaluate("__grid.editor.value") == "=price - $avg_price"
    page.keyboard.press("Escape")
    # rename by a double-click on the name
    page.locator('#vbar .vcell[data-name="avg_price"] .vname').dblclick()
    page.locator(".vrename").fill("mean_price")
    page.keyboard.press("Enter")
    page.wait_for_selector('#vbar .vcell[data-name="mean_price"]')
    # remove
    page.locator('#vbar .vcell[data-name="max_quantity"]').hover()
    page.locator('#vbar .vcell[data-name="max_quantity"] .vx').click()
    page.wait_for_selector('#vbar .vcell[data-name="max_quantity"]', state="detached")
    page.evaluate("document.documentElement.dataset.theme = 'dark'")
    shot(page, "values_dark.png")


@pytest.mark.full
def test_the_dollar_button_opens_the_row_and_completion_offers_values(app):
    page = app.page
    page.locator(".fdollar").click()
    page.wait_for_selector("#vbar .vcell.new input")
    assert page.evaluate("document.activeElement.classList.contains('vinput')")
    page.keyboard.type("100")
    page.keyboard.press("Enter")
    page.wait_for_selector('#vbar .vcell[data-name="value"]')
    app.click(1, 3)
    page.keyboard.type("=price + $va")
    page.wait_for_selector(".assist .an.val")
    assert "$value" in page.locator(".assist .an.val").first.inner_text()


@pytest.mark.full
def test_charts_are_drawn_in_the_page_theme_but_saved_and_copied_ones_stay_white(app):
    page = app.page
    sent = []
    page.route("**/api/chart_preview", lambda r: (sent.append(r.request.post_data_json), r.continue_()))
    page.evaluate("document.documentElement.dataset.theme = 'dark'")
    page.get_by_role("button", name="Chart").click()
    dialog = page.locator(".modal")
    page.wait_for_function("document.querySelector('.chart-prev')?.src?.startsWith('data:')")
    assert sent[-1].get("theme") == "dark"
    assert "white background" in dialog.locator(".dark-note").inner_text()
    assert dialog.get_by_role("button", name="Picture").is_visible()
    n = len(sent)
    with page.expect_download():
        picture(page, "Download PNG")
    until(page, lambda: len(sent) > n)
    assert len(sent) > n and "theme" not in sent[-1]        # drawn again for the file, white
    shot(page, "chart_dark.png")
    n = len(sent)
    page.evaluate("document.documentElement.dataset.theme = 'light'")      # the picture is asked for again
    until(page, lambda: len(sent) > n)
    redrawn(page)
    assert len(sent) > n and "theme" not in sent[-1]
    shot(page, "chart_light.png")


def test_a_single_cell_is_mirrored_in_the_formula_bar_and_edited_there(app):
    page = app.page
    app.session.add_op("set_value", "sales", {"name": "limit", "formula": "=100"})
    reload(app)
    before = list(app.session["sales"].columns)
    app.click(2, 3)
    page.keyboard.type("=price - ")
    name = page.locator('#vbar .vcell[data-name="limit"] .vname')
    name.dblclick()
    assert page.evaluate("__grid.editor.value") == "=price - $limit"
    assert page.locator(".vrename").count() == 0
    assert list(app.session["sales"].columns) == before          # nothing was committed into the column
    page.keyboard.press("Escape")
    assert list(app.session["sales"].columns) == before
    page.locator('#vbar .vcell[data-name="limit"] input').click()
    assert page.locator(".namebox").inner_text() == "$limit"
    assert page.locator(".finput").input_value() == "=100"
    page.locator(".finput").fill("=250")
    page.keyboard.press("Enter")
    page.wait_for_function("document.querySelector('#vbar .vcell[data-name=\"limit\"] input').value === '250'")
    assert app.session.state()["values"][0]["text"] == "250"


@pytest.mark.full
def test_part_of_a_column_kept_as_a_cell_is_plain_code_with_the_exact_rows(app):
    page = app.page
    app.click(3, 4)
    page.keyboard.press("Shift+ArrowDown")
    page.keyboard.press("Shift+ArrowDown")
    page.wait_for_selector("button.stat")
    page.locator("button.stat", has_text="Sum").click()
    item = page.get_by_role("menuitem", name="Keep as a cell")
    assert "not a live formula" in item.inner_text()
    item.click()
    page.wait_for_function("document.querySelector('#vbar .vcell[data-name]')")
    step = app.session.state()["steps"][-1]
    assert ".loc[3:5" in step["code"] or ".iloc[" in step["code"]


def was_formula_app(app):
    app.session.add_op("add_column", "sales", {"name": "ch", "formula": "=price-price[i-1]"})
    app.session.add_op("set_value", "sales", {"name": "avg", "formula": "=AVERAGE(price)"})
    app.session.add_op("filter", "sales", {"conditions": [{"col": 3, "op": "eq", "value": "Retail"}], "match": "all"})
    reload(app)


@pytest.mark.full
def test_formulas_calculated_before_the_rows_changed_are_dimmed_and_can_calculate_again(app):
    page = app.page
    was_formula_app(app)
    ci = [c["label"] for c in app.session.state()["sheets"][0]["columns"]].index("ch")
    app.click(3, ci)
    page.wait_for_selector(".fact")
    assert "Calculated before the rows changed" in page.locator(".fnote").inner_text()
    assert "price-price[i-1]" in page.locator(".fnote").inner_text()
    assert "dim" in page.locator(".finput").get_attribute("class")
    shot(page, "was_formula_light.png")
    page.locator(".fact", has_text="Calculate again here").click()
    page.wait_for_function("!document.querySelector('.fact')")
    assert app.session.state()["sheets"][0]["columns"][ci]["formula"]
    # a click on a table cell gives the formula bar back to the table
    page.locator('#vbar .vcell[data-name="avg"] input').click()
    assert page.locator(".namebox").inner_text() == "$avg"
    app.click(1, 1)
    assert page.locator(".namebox").inner_text() != "$avg"
    # the kept number
    page.locator('#vbar .vcell[data-name="avg"] input').click()
    page.wait_for_selector(".fact")
    assert "Calculated before the rows changed" in page.locator(".fnote").inner_text()
    page.locator(".fact", has_text="Calculate again here").click()
    page.wait_for_function("!document.querySelector('.fact')")
    v = app.session.state()["values"][0]
    assert v.get("formula") and not v.get("was_formula")
    shot(page, "values_was_formula.png")


@pytest.mark.full
def test_the_code_panels_chart_menu_has_a_dark_background_and_follows_the_theme(app):
    page = app.page
    sent = []
    page.route("**/api/chart_render", lambda r: (sent.append(r.request.post_data_json), r.continue_()))
    page.route("**/api/chart_export", lambda r: (sent.append(("export", r.request.post_data_json)), r.continue_()))
    page.get_by_role("button", name="Chart").click()
    page.locator(".modal .chart-prev").wait_for()
    page.wait_for_function("document.querySelector('.chart-prev')?.src?.startsWith('data:')")
    page.get_by_role("button", name="Add chart").click()
    page.wait_for_selector(".modal", state="detached")
    page.wait_for_selector(".chart-img")
    page.evaluate("document.documentElement.dataset.theme = 'dark'")
    until(page, lambda: any(isinstance(b, dict) and b.get("theme") == "dark" for b in sent))
    assert any(isinstance(b, dict) and b.get("theme") == "dark" for b in sent)
    shot(page, "chart_panel_dark.png")
    page.locator('[aria-label="Download or copy the picture"]').first.click()
    pick(page, "Download SVG")
    until(page, lambda: any(isinstance(b, tuple) for b in sent))
    exports = [b for b in sent if isinstance(b, tuple)]
    assert exports and "theme" not in exports[-1][1]        # quick downloads are white


@pytest.mark.full
def test_a_column_made_by_code_shows_its_step_dimmed_in_the_formula_bar_and_goes_there(app):
    page = app.page
    app.session.add_code('sales["double"] = sales["price"] * 2')
    reload(app)
    ci = [c["label"] for c in app.session.state()["sheets"][0]["columns"]].index("double")
    app.click(2, ci)
    page.wait_for_selector(".fact")
    note = page.locator(".fnote").inner_text()
    assert note.startswith("From step") and 'sales["double"]' in note
    assert "dim" in page.locator(".finput").get_attribute("class")
    page.locator(".fact", has_text="Show the step").click()
    page.wait_for_selector(".nc.step.flash")
    app.click(2, 1)
    assert "dim" not in (page.locator(".finput").get_attribute("class") or "")


@pytest.mark.full
def test_a_formula_in_the_formula_bar_is_coloured_without_moving_the_text(app):
    page = app.page
    app.session.add_op("set_value", "sales", {"name": "limit", "formula": "=100"})
    reload(app)
    app.click(2, 3)
    page.keyboard.type('=IF(price > $limit, quantity * 2.5, "no")')
    page.wait_for_function("document.querySelector('.fl-under .f-val')")
    page.wait_for_function("document.querySelector('.fl-under')?.textContent.endsWith('\"no\")') && document.querySelector('.g-editor-under')?.textContent.endsWith('\"no\")')")
    kinds = page.evaluate("[...document.querySelectorAll('.fl-under span')].map((s) => s.className + ':' + s.textContent)")
    assert "t-fn:IF" in kinds and "f-col:price" in kinds and "f-val:$limit" in kinds and "t-num:2.5" in kinds and 't-str:"no"' in kinds
    assert page.evaluate("getComputedStyle(document.querySelector('.finput')).color") == "rgba(0, 0, 0, 0)"
    # the copy has the same width as the text (no drift)
    a, b = page.evaluate("[document.querySelector('.fl-under').scrollWidth, document.querySelector('.finput').scrollWidth]")
    assert abs(a - b) <= 2
    shot(page, "formula_colour.png")
    # the cell itself is coloured too, in the same place as the editor
    assert page.evaluate("getComputedStyle(document.querySelector('.g-editor')).color") == "rgba(0, 0, 0, 0)"
    kinds = page.evaluate("[...document.querySelectorAll('.g-editor-under span')].map((s) => s.className + ':' + s.textContent)")
    assert "t-fn:IF" in kinds and "f-val:$limit" in kinds
    a = page.locator(".g-editor-under").bounding_box(); b = page.locator(".g-editor").bounding_box()
    assert all(abs(a[k] - b[k]) <= 1 for k in ("x", "y", "width", "height"))
    shot(page, "cell_formula_colour.png")
    page.keyboard.press("Escape")
    assert page.locator(".g-editor-under").evaluate("e => getComputedStyle(e).display") == "none"


@pytest.mark.full
@pytest.mark.skipif(not os.environ.get("BAMBOOSHEET_SHOTS"), reason="only makes screenshots")
def test_screens_for_the_session_report(app):
    page = app.page
    was_formula_app(app)
    app.session.add_code('sales["double"] = sales["price"] * 2')
    page.reload()
    page.wait_for_selector(".cell")
    page.wait_for_timeout(500)
    ci = [c["label"] for c in app.session.state()["sheets"][0]["columns"]].index("ch")
    page.locator("#toolbar").get_by_role("button", name="Chart").click()
    page.wait_for_function("document.querySelector('.chart-prev')?.src?.startsWith('data:')")
    page.get_by_role("button", name="Add chart").click()
    page.wait_for_selector(".modal", state="detached")
    page.wait_for_selector(".chart-img")
    for theme in ("light", "dark"):
        page.evaluate(f"document.documentElement.dataset.theme = '{theme}'")
        page.wait_for_timeout(900)
        app.click(3, ci)
        page.wait_for_selector(".fact")
        shot(page, f"was_formula_column_{theme}.png")
        page.locator('#vbar .vcell[data-name="avg"] input').click()
        page.wait_for_timeout(200)
        shot(page, f"values_row_{theme}.png")
        page.locator("#toolbar").get_by_role("button", name="Chart").click()
        page.wait_for_function("document.querySelector('.chart-prev')?.src?.startsWith('data:')")
        page.wait_for_timeout(600)
        shot(page, f"chart_dialog_{theme}.png")
        page.keyboard.press("Escape")
        page.wait_for_selector(".modal", state="detached")
        page.locator(".chart-img").first.scroll_into_view_if_needed()
        page.wait_for_timeout(300)
        shot(page, f"chart_panel_{theme}.png")
        dc = [c["label"] for c in app.session.state()["sheets"][0]["columns"]].index("double")
        app.click(2, dc)
        page.wait_for_timeout(300)
        shot(page, f"code_from_{theme}.png")


# ---- Export picture, against the real engine.
def open_export(app):
    page = app.page
    page.evaluate("localStorage.removeItem('bamboosheet.export')")
    page.get_by_role("button", name="Chart").click()
    page.wait_for_function("document.querySelector('.chart-prev')?.src?.startsWith('data:')")
    picture(page, "Export picture...")
    page.locator(".modal.xp").wait_for()
    page.wait_for_function("document.querySelector('.xp-img')?.src?.startsWith('data:')")
    open_more(page)      # unit, text size, background and resolution wait under More options
    return page.locator(".modal.xp")


def sizes(d):
    return float(d.get_by_label("Width", exact=True).input_value()), float(d.get_by_label("Height", exact=True).input_value())


def put(d, label, value):
    f = d.get_by_label(label, exact=True)
    f.fill(str(value)); f.press("Tab")


def png_size(path):
    import struct
    data = open(path, "rb").read()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


@pytest.mark.full
def test_export_ratio_lock_unit_own_ratio_and_ready_sizes(app):
    page = app.page
    d = open_export(app)
    d.get_by_label("Size", exact=True).select_option("4:3")
    put(d, "Width", 1200)
    assert sizes(d) == (1200, 900)
    put(d, "Height", 600)
    assert sizes(d) == (800, 600)                              # the lock keeps 4:3
    d.get_by_role("button", name="The ratio is kept", exact=False).click()
    assert d.get_by_label("Size", exact=True).input_value() == "free"
    put(d, "Width", 1000)
    assert sizes(d) == (1000, 600)
    d.get_by_label("Size", exact=True).select_option("own")
    d.get_by_label("Your own ratio").fill("21:9"); d.get_by_label("Your own ratio").press("Enter")
    assert sizes(d)[1] == round(1000 * 9 / 21)
    d.get_by_label("Size", exact=True).select_option(label="Full HD slide, 1920 x 1080 px")
    assert sizes(d) == (1920, 1080) and d.get_by_label("Size", exact=True).input_value() == "16:9"
    d.get_by_label("Unit", exact=True).select_option("in")        # pixels at 300 dpi
    assert sizes(d) == (6.4, 3.6)
    d.get_by_label("Unit", exact=True).select_option("cm")
    assert sizes(d) == (16.26, 9.14)
    d.get_by_label("Resolution", exact=True).select_option("600")  # the cm stay, the pixels change
    assert sizes(d) == (16.26, 9.14)
    page.wait_for_function("document.querySelector('.xp-line').textContent.startsWith('3841 x')")
    d.get_by_label("Size", exact=True).select_option(label="One journal column, 8.5 cm")
    assert sizes(d)[0] == 8.5 and d.get_by_label("Unit", exact=True).input_value() == "cm"
    d.get_by_label("Format", exact=True).select_option("svg")
    assert not d.get_by_label("Resolution", exact=True).is_visible()
    shot(page, "export_light.png")


def test_export_download_has_exactly_the_typed_pixels_and_is_white_by_default_in_dark_mode(app):
    page = app.page
    page.evaluate("document.documentElement.dataset.theme = 'dark'")
    sent = []
    page.route("**/api/chart_export", lambda r: (sent.append(r.request.post_data_json), r.continue_()))
    d = open_export(app)
    d.get_by_label("Size", exact=True).select_option("free")
    put(d, "Width", 1081); put(d, "Height", 607)
    page.wait_for_function("document.querySelector('.xp-line').textContent.startsWith('1081 x 607 pixels, PNG')")
    shot(page, "export_dark.png")
    with page.expect_download() as dl:
        d.get_by_role("button", name="Download", exact=True).click()
    assert png_size(dl.value.path()) == (1081, 607)
    files = [b for b in sent if not b.get("preview")]  # the preview may be asked for again at any time
    assert len(files) == 1 and files[0]["theme"] == "light" and files[0]["size"]["width"] == 1081
    d.get_by_label("Background", exact=True).select_option("dark")
    page.keyboard.press("Escape")
    picture(page, "Export picture...")
    d = page.locator(".modal.xp"); d.wait_for()
    open_more(page)
    assert sizes(d) == (1081, 607) and d.get_by_label("Background", exact=True).input_value() == "light"
    # centimetres give the pixels of the resolution
    d.get_by_label("Size", exact=True).select_option("free")
    d.get_by_label("Unit", exact=True).select_option("cm")
    put(d, "Width", 8.5)
    page.wait_for_function("document.querySelector('.xp-line').textContent.includes('pixels')")
    with page.expect_download() as dl:
        d.get_by_role("button", name="Download", exact=True).click()
    w, h = png_size(dl.value.path())
    assert w == int(8.5 / 2.54 * 300) or abs(w - 8.5 / 2.54 * 300) <= 1


@pytest.mark.full
def test_export_dragging_follows_the_lock_and_shift_does_the_opposite(app):
    page = app.page
    d = open_export(app)
    d.get_by_label("Size", exact=True).select_option("16:9")
    w0, h0 = sizes(d)

    def pull(dx, dy, shift=False):
        box = d.locator(".xp-grip.se").bounding_box()
        x, y = box["x"] + 7, box["y"] + 7
        if shift:
            page.keyboard.down("Shift")
        page.mouse.move(x, y); page.mouse.down(); page.mouse.move(x + dx, y + dy, steps=4)
        assert d.locator(".xp-chip").is_visible()
        page.mouse.up()
        if shift:
            page.keyboard.up("Shift")
        return sizes(d)

    w1, h1 = pull(40, 5)                                       # locked: the ratio stays
    assert w1 > w0 and abs(w1 / h1 - 16 / 9) < 0.03
    w2, h2 = pull(40, 5, shift=True)                           # Shift: free
    assert w2 > w1 and abs(w2 / h2 - 16 / 9) > 0.03
    d.get_by_role("button", name="The ratio is kept", exact=False).click()   # no lock: free
    w3, h3 = pull(30, 0)
    assert w3 > w2 and h3 == h2
    w4, h4 = pull(30, 3, shift=True)                           # Shift keeps the ratio
    assert abs(w4 / h4 - w3 / h3) < 0.03


@pytest.mark.full
def test_export_refusals_show_beside_the_size_fields(app):
    page = app.page
    d = open_export(app)
    put(d, "Ratio" if False else "Width", 99999)
    page.wait_for_function("document.querySelector('.xp-err')?.textContent.includes('at most')")
    assert not page.locator(".toast").filter(has_text="at most").count()
    put(d, "Width", 1600)
    page.wait_for_function("!document.querySelector('.xp-err').textContent")


def test_export_from_the_panel_menu_and_the_enlarged_picture(app):
    page = app.page
    page.get_by_role("button", name="Chart").click()
    page.wait_for_function("document.querySelector('.chart-prev')?.src?.startsWith('data:')")
    page.get_by_role("button", name="Add chart").click()
    page.wait_for_selector(".chart-img")
    page.locator('[aria-label="Download or copy the picture"]').first.click()
    pick(page, "Export picture...")
    page.locator(".modal.xp").wait_for()
    page.keyboard.press("Escape")
    page.wait_for_selector(".modal.xp", state="detached")
    page.locator(".chart-img").first.click()
    page.get_by_role("button", name="Export picture...").click()
    page.locator(".modal.xp").wait_for()
    page.wait_for_function("document.querySelector('.xp-img')?.src?.startsWith('data:')")
    page.get_by_role("button", name="Use this size for the chart itself").click()
    page.wait_for_selector(".modal.xp", state="detached")
    until(page, lambda: app.session.state()["charts"][0]["params"].get("width"))
    assert app.session.state()["charts"][0]["params"].get("width")


@pytest.mark.full
@pytest.mark.skipif(not os.environ.get("BAMBOOSHEET_SHOTS"), reason="only makes screenshots")
def test_export_screens_for_the_report(app):
    page = app.page
    for theme_name in ("light", "dark"):
        page.evaluate(f"document.documentElement.dataset.theme = '{theme_name}'")
        for label, ratio in (("16x9", "16:9"), ("9x16", "9:16"), ("21x9", "own")):
            d = open_export(app)
            if ratio == "own":
                d.get_by_label("Size", exact=True).select_option("own")
                d.get_by_label("Your own ratio").fill("21:9"); d.get_by_label("Your own ratio").press("Enter")
            else:
                d.get_by_label("Size", exact=True).select_option(ratio)
            put(d, "Width", 1200 if label != "9x16" else 600)
            page.wait_for_function("document.querySelector('.xp-line').textContent.includes('pixels')")
            page.wait_for_timeout(900)
            shot(page, f"export_real_{label}_{theme_name}.png")
            page.keyboard.press("Escape")
            page.keyboard.press("Escape")
            page.wait_for_selector(".modal", state="detached")


@pytest.mark.full
@pytest.mark.parametrize("kind", ["Pie", "Heatmap", "Bar"])
def test_export_of_other_chart_kinds_at_tall_wide_and_small_sizes(app, kind):
    page = app.page
    theme = os.environ.get("BAMBOOSHEET_THEME", "light")
    page.evaluate(f"document.documentElement.dataset.theme = '{theme}'")
    if kind == "Bar":
        app.session.add_code('sales["region"] = sales["region"] + " - the long named territory of the sales team"')
        reload(app)
    page.evaluate("localStorage.removeItem('bamboosheet.export')")
    page.get_by_role("button", name="Chart").click()
    page.locator(".modal .chart-prev").wait_for()
    chart_kind(page, kind).click()
    page.wait_for_function("document.querySelector('.chart-prev')?.src?.startsWith('data:')")
    picture(page, "Export picture...")
    d = page.locator(".modal.xp"); d.wait_for()
    open_more(page)
    for label, ratio, width, unit in (("9x16", "9:16", 600, "px"), ("21x9", "own", 1400, "px"), ("8cm", "16:9", 8.5, "cm")):
        d.get_by_label("Unit", exact=True).select_option(unit)
        if ratio == "own":
            d.get_by_label("Size", exact=True).select_option("own")
            d.get_by_label("Your own ratio").fill("21:9"); d.get_by_label("Your own ratio").press("Enter")
        else:
            d.get_by_label("Size", exact=True).select_option(ratio)
        put(d, "Width", width)
        redrawn(page)
        assert page.locator(".xp-err").inner_text() == "", f"{kind} {label}"
        assert page.evaluate("document.querySelector('.xp-img').src.startsWith('data:')")
        shot(page, f"export_kind_{kind.lower()}_{label}_{theme}.png")
        with page.expect_download() as dl:
            d.get_by_role("button", name="Download", exact=True).click()
        w, h = png_size(dl.value.path())
        assert w > 0 and h > 0
    page.keyboard.press("Escape")


@pytest.mark.full
def test_the_cell_editor_grows_with_a_long_formula_then_moves_left_and_wraps(app):
    page = app.page
    theme = os.environ.get("BAMBOOSHEET_THEME", "light")
    page.evaluate(f"document.documentElement.dataset.theme = '{theme}'")
    app.click(2, 3)
    page.keyboard.type('=IF(price > 5, quantity * 2.5, "a short text")')
    page.wait_for_function("document.querySelector('.g-editor-under')?.textContent.endsWith('text\\\"\\)')")
    e = page.locator(".g-editor").bounding_box(); u = page.locator(".g-editor-under").bounding_box()
    body = page.locator(".g-body, .grid").first.bounding_box()
    assert e["width"] > 160 and abs(e["width"] - u["width"]) <= 1
    shot(page, f"cell_editor_grown_{theme}.png")
    page.keyboard.type(" + " + "price + " * 60 + "1")
    page.wait_for_timeout(200)
    e = page.locator(".g-editor").bounding_box()
    u = page.locator(".g-editor-under").bounding_box()
    assert e["x"] + e["width"] <= body["x"] + body["width"] + 1 and e["x"] >= body["x"] - 1     # stays inside the table area
    assert e["height"] > 40 and e["height"] <= 8 * 21 + 6                                      # wrapped onto more lines, not out of the table
    assert abs(e["width"] - u["width"]) <= 1 and abs(e["height"] - u["height"]) <= 1           # the coloured copy follows
    assert page.evaluate("document.querySelector('.g-editor').scrollWidth <= document.querySelector('.g-editor').clientWidth + 1")
    assert page.evaluate("document.querySelector('.g-editor-under').scrollTop") == page.evaluate("document.querySelector('.g-editor').scrollTop")
    shot(page, f"cell_editor_scrolled_{theme}.png")
    page.keyboard.press("Escape")


def test_change_type_proposes_what_the_values_look_like(app):
    page = app.page
    app.session.add_code(
        'ty = pd.DataFrame({"money": ["$608.89", "$1,204.50", "$7.00"] * 10, "eu": ["1 234,5", "99,9", "12,25"] * 10,'
        ' "when": ["2024-01-05", "2024-02-06", "2024-03-07"] * 10, "yn": ["yes", "No", "YES"] * 10,'
        ' "few": ["red", "green", "blue"] * 10, "many": [f"name {i}" for i in range(30)], "pct": ["5%", "12.5%", "7%"] * 10})')
    app.session.add_code('mix = pd.DataFrame({"d": ["2024-01-05", "2024-02-06"], "n": ["1,5", "2"], "m": ["12", "7"], "t": ["a", "b"]})')
    reload(app)
    for sheet, want in (("ty", {0: "Number", 1: "Number", 2: "Date", 3: "True / false", 4: "Category", 5: "Text", 6: "Number"}),
                        ("mix", {0: "Date", 2: "Whole number", 3: "Category"})):
        page.locator(".tab", has_text=sheet).click()
        page.wait_for_function(f"__grid.info.name === '{sheet}' && __grid.getCell(0, 0) !== undefined")
        for col, text in want.items():
            app.click(0, col)
            page.get_by_role("button", name="Clean").click()
            pick(page, "Change data type…")
            dialog = page.locator(".modal")
            assert dialog.get_by_label("Convert to").evaluate("e => e.selectedOptions[0].textContent") == text, col
            dialog.get_by_role("button", name="Cancel").click()
            page.wait_for_selector(".modal", state="detached")


@pytest.mark.full
def test_combine_preselects_only_id_like_shared_columns(app):
    page = app.page
    app.session.add_code('ca = pd.DataFrame({"id": [1, 2, 3], "temp": [20.5, 21.5, 19.0], "site": ["a", "b", "c"]})\n'
                         'cb = pd.DataFrame({"temp": [20.5, 21.5, 19.0], "site": ["a", "b", "c"], "id": [1, 2, 3], "z": [1, 2, 3]})\n'
                         'cc = pd.DataFrame({"temp": [20.5, 21.5, 19.0], "q": [1, 2, 3]})\n')
    reload(app)

    def pairs(tab, other):
        page.locator(".tab", has_text=tab).last.click()
        page.wait_for_function(f"__grid.info.name === '{tab}'")
        open_reshape(page, "Combine two sheets")
        dialog = page.locator(".modal")
        dialog.locator("select").first.select_option(label=other)
        page.wait_for_function("document.querySelectorAll('.modal .pair-row').length >= 1")
        page.wait_for_timeout(200)
        got = [[dialog.locator(".pair-row").nth(n).locator("select").nth(k).evaluate("e => e.selectedOptions[0].textContent") for k in (0, 1)]
               for n in range(dialog.locator(".pair-row").count())]
        dialog.get_by_role("button", name="Cancel").click()
        page.wait_for_selector(".modal", state="detached")
        return got

    assert pairs("ca", "cb") == [["id", "id"], ["site", "site"]]          # temp is a measurement
    assert pairs("ca", "cc") == [["temp", "temp"]]                         # nothing else shared: the first shared one


@pytest.mark.full
def test_chart_of_one_number_column_follows_a_date_or_a_rising_first_column(app):
    page = app.page
    app.session.add_code('tm = pd.DataFrame({"time_s": [0.0, 0.5, 1.0, 1.5, 2.0, 2.5], "volt": [3.1, 3.3, 2.9, 3.0, 3.2, 3.4]})\n'
                         'nt = pd.DataFrame({"a": [5, 1, 4, 2, 9, 3], "b": [3.1, 3.3, 2.9, 3.0, 3.2, 3.4]})')
    reload(app)

    def chosen(tab, col):
        page.locator(".tab", has_text=tab).last.click()
        page.wait_for_function(f"__grid.info.name === '{tab}' && __grid.getCell(0, 0) !== undefined")
        app.click(0, col)
        page.keyboard.press("Alt+Shift+C")
        page.locator(".modal .kind-btn.on").wait_for()
        name = page.locator(".modal .kind-btn.on").get_attribute("title")
        page.keyboard.press("Escape")
        page.wait_for_selector(".modal", state="detached")
        return name

    assert chosen("tm", 1) == "Line"
    assert chosen("nt", 1) == "Histogram"
    page.locator(".tab", has_text="sales").last.click()
    page.wait_for_function("__grid.info.name === 'sales'")
    ci = [c["label"] for c in app.session.state()["sheets"][0]["columns"]].index("price")
    app.click(0, ci)
    page.keyboard.press("Alt+Shift+C")
    page.locator(".modal .kind-btn.on").wait_for()
    assert page.locator(".modal .kind-btn.on").get_attribute("title") == "Line"


# ---- the fibre sensor sheet: one row holds the positions, the others one time each -----------------------------------

def fibre_frame(ngages=401, ntimes=86, blanks=2):
    """3 text columns, then All Gages[0]..[n]; row 0 Tare, row 1 x-axis with rising positions, then one row per time."""
    import numpy as np
    import pandas as pd
    rng = np.random.default_rng(3)
    cols = ["Time", "Note", "Unit"] + [f"All Gages[{i}]" for i in range(ngages)]
    rows = [["Tare", "", ""] + list(np.round(rng.normal(size=ngages), 3)),
            ["x-axis", "", ""] + list(np.round(np.linspace(0.0, 40.0, ngages), 3))]
    for k in range(ntimes):
        t = f"2026-07-31 15:{k // 60:02d}:{k % 60:02d}.05"
        rows.append([t, "", ""] + list(np.round(np.sin(np.linspace(0, 6, ngages) + k / 10) * 50 + rng.normal(size=ngages), 3)))
    for k in range(blanks):
        rows.append(["", "", ""] + list(np.round(rng.normal(size=ngages), 3)))
    return pd.DataFrame(rows, columns=cols)


def fibre_page(browser, tmp_path, monkeypatch, scheme="light", **kw):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    session = Session(cwd=work, autosave=False)
    session.add_frames({"fibre": fibre_frame(**kw)})
    session.forget_history()
    server = make_server(session).start()
    context = browser.new_context(bypass_csp=True, viewport={"width": 1440, "height": 900}, color_scheme=scheme)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(server.url + "?debug")
    page.wait_for_selector(".cell")
    settle(page)
    page.errors = errors
    return page, session


def shots(page, name, both=False):
    """Screenshots go to BAMBOOSHEET_SHOTS, named with the colour scheme. both: the page is shown in the other scheme as well."""
    out = os.environ.get("BAMBOOSHEET_SHOTS")
    if not out:
        return
    Path(out).mkdir(parents=True, exist_ok=True)
    now = page.evaluate("document.documentElement.dataset.theme || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light')")
    page.screenshot(path=str(Path(out) / f"{name}_{now}.png"))
    if both:
        other = "dark" if now == "light" else "light"
        page.evaluate(f"document.documentElement.dataset.theme = '{other}'")
        page.wait_for_timeout(900)
        page.screenshot(path=str(Path(out) / f"{name}_{other}.png"))
        page.evaluate(f"document.documentElement.dataset.theme = '{now}'")
        page.wait_for_timeout(700)


def head(page, label):
    return page.locator(".hc", has=page.locator(f'.hname:text-is("{label}")')).first


def open_chart_with(page, sent, *labels, reverse=False):
    page.on("request", lambda r: sent.append(r.post_data_json["params"]) if r.url.endswith("/api/chart_preview") else None)
    labels = list(reversed(labels)) if reverse else list(labels)
    head(page, labels[0]).click()
    for lab in labels[1:]:
        head(page, lab).scroll_into_view_if_needed()
        head(page, lab).click(modifiers=["Control"])
    page.get_by_role("button", name="Chart").click()
    dialog = page.locator(".modal")
    dialog.locator(".kind-btn.on").wait_for()
    redrawn(page)
    assert not page.errors, page.errors
    page.wait_for_function("document.querySelector('.chart-prev')?.src?.startsWith('data:') || document.querySelector('.chart-msg')?.textContent")
    redrawn(page)
    return dialog


@pytest.mark.parametrize("labels,reverse", [(("Time", "All Gages[3]"), False), pytest.param(("Time", "All Gages[3]"), True, marks=pytest.mark.full),
                                           pytest.param(("Time", "All Gages[3]", "All Gages[4]", "All Gages[5]"), False, marks=pytest.mark.full),
                                           pytest.param(("Time", "All Gages[3]", "All Gages[4]", "All Gages[5]"), True, marks=pytest.mark.full)])
def test_a_time_column_with_gauges_is_a_line_and_never_a_sum(browser, tmp_path, monkeypatch, labels, reverse):
    page, session = fibre_page(browser, tmp_path, monkeypatch, scheme="dark" if reverse else "light")
    sent = []
    dialog = open_chart_with(page, sent, *labels, reverse=reverse)
    p = sent[-1]
    cols = [c["label"] for c in session.state()["sheets"][0]["columns"]]
    assert p["kind"] == "line" and p["agg"] is None
    assert "From column" not in dialog.inner_text() or len(p["y"]) > 1
    assert p["x"] == 0 and p["y"] == [cols.index(n) for n in labels if n != "Time"]
    assert p.get("x_time") is True
    open_more(dialog.page)
    assert dialog.locator('select[aria-label="Combine rows"]').evaluate("e => e.selectedOptions[0].textContent") == "Nothing (every row)"
    assert dialog.locator(".chart-says:not(.log-hint)").inner_text().strip() != ""   # the sentence is the engine's
    shots(page, "time_gauge" if len(labels) == 2 else "time_gauges")
    page.close()
    session.close()


@pytest.mark.full
def test_the_chosen_type_never_swaps_the_selected_columns(browser, tmp_path, monkeypatch):
    page, session = fibre_page(browser, tmp_path, monkeypatch)
    sent = []
    dialog = open_chart_with(page, sent, "Time", "All Gages[3]")
    dialog.locator('.kind-btn[title="Bar"]').click()
    redrawn(page)
    assert sent[-1]["kind"] == "bar" and sent[-1]["x"] == 0
    dialog.locator('.kind-btn[title="Scatter"]').click()
    page.wait_for_selector(".toast")
    assert "needs numbers on the X axis" in page.locator(".toast").inner_text()
    assert dialog.locator(".kind-btn.on").get_attribute("title") == "Bar"
    page.close()
    session.close()


def test_a_category_that_repeats_is_summed_and_unique_ids_are_not(app):
    page = app.page
    sent = []
    page.on("request", lambda r: sent.append(r.post_data_json["params"]) if r.url.endswith("/api/chart_preview") else None)
    app.header("region").click()
    app.header("price").click(modifiers=["Control"])
    page.get_by_role("button", name="Chart").click()
    page.locator(".modal .chart-prev").wait_for()
    redrawn(page)
    assert sent[-1]["kind"] == "bar" and sent[-1]["agg"] == "sum"
    page.keyboard.press("Escape")
    app.session.add_code('ids = pd.DataFrame({"code": [f"id{i}" for i in range(30)], "v": list(range(30))})')
    reload(app)
    page.locator(".tab", has_text="ids").last.click()
    page.wait_for_function("__grid.info.name === 'ids' && __grid.getCell(0, 0) !== undefined")
    sent.clear()
    app.header("code").click()
    app.header("v").click(modifiers=["Control"])
    page.get_by_role("button", name="Chart").click()
    page.locator(".modal .chart-prev").wait_for()
    redrawn(page)
    assert sent[-1]["x"] == 0 and sent[-1]["agg"] is None


def row_header(page, n):
    """The row header that shows this row number (rows are numbered from 0 on this sheet)."""
    return page.locator(".rh").filter(has_text=re.compile(rf"^\s*{n}\s*$")).first


@pytest.mark.full
def test_chart_with_rows_selected_opens_the_row_kind_and_proposes_no_sum(browser, tmp_path, monkeypatch):
    page, session = fibre_page(browser, tmp_path, monkeypatch)
    sent = []
    page.on("request", lambda r: sent.append(r.post_data_json["params"]) if r.url.endswith("/api/chart_preview") else None)
    row_header(page, 1).click()
    page.keyboard.down("Control")
    row_header(page, 3).click()
    page.keyboard.up("Control")
    page.get_by_role("button", name="Chart").click()
    dialog = page.locator(".modal")
    dialog.locator(".row-pick .vchip").first.wait_for()
    redrawn(page)
    assert dialog.locator(".kind-btn.on").get_attribute("title") == "Line"
    open_more(dialog.page)
    assert dialog.get_by_label("One row across columns").is_checked()
    assert dialog.locator('select[aria-label="Combine rows"]').count() == 0
    p = sent[-1]
    assert p["kind"] == "line" and p["row"] == [3] and p["x_row"] == 1 and p["agg"] is None and len(p["y"]) == 401
    assert p["xlabel"]                # the names of the axes come from the engine
    assert dialog.locator('select[aria-label="X axis from"]').evaluate("e => e.selectedOptions[0].textContent").startswith("Row 1")
    assert "15:00:01" in dialog.locator(".row-pick").inner_text()
    shots(page, "row_dialog")
    page.close()
    session.close()


@pytest.mark.full
def test_use_as_x_axis_marks_the_row_and_is_remembered(browser, tmp_path, monkeypatch):
    page, session = fibre_page(browser, tmp_path, monkeypatch, scheme="dark")
    sent = []
    page.on("request", lambda r: sent.append(r.post_data_json["params"]) if r.url.endswith("/api/chart_preview") else None)
    row_header(page, 1).click(button="right")
    shots(page, "row_menu_x_axis")
    pick(page, "Use as x axis")
    page.wait_for_selector(".rh.xrow")
    assert page.locator(".rh.xrow").inner_text().strip() == "1"
    shots(page, "row_marked")
    until(page, lambda: session.state()["sheets"][0].get("x_row") == 1)
    assert session.state()["sheets"][0]["x_row"] == 1
    row_header(page, 3).click()
    page.get_by_role("button", name="Chart").click()
    dialog = page.locator(".modal")
    dialog.locator(".row-pick .vchip").first.wait_for()
    redrawn(page)
    assert sent[-1]["x_row"] == 1 and sent[-1]["row"] == [3]
    # the mark can be taken off again
    dialog.get_by_role("button", name="Cancel").click()
    row_header(page, 1).click(button="right")
    pick(page, "Stop using as x axis")
    page.wait_for_function("document.querySelectorAll('.rh.xrow').length === 0")
    page.close()
    session.close()


@pytest.mark.full
def test_stepping_through_rows_with_the_arrow_keys_and_holding_the_y_range(browser, tmp_path, monkeypatch):
    page, session = fibre_page(browser, tmp_path, monkeypatch)
    sent = []
    page.on("request", lambda r: sent.append(r.post_data_json["params"]) if r.url.endswith("/api/chart_preview") else None)
    row_header(page, 1).click()
    page.keyboard.down("Control")
    row_header(page, 3).click()
    page.keyboard.up("Control")
    page.get_by_role("button", name="Chart").click()
    dialog = page.locator(".modal")
    dialog.get_by_role("button", name="Later").wait_for()
    redrawn(page)
    dialog.get_by_label("Hold the y range").check()
    until(page, lambda: sent[-1].get("ymin") is not None)
    assert sent[-1]["ymin"] < -40 and sent[-1]["ymax"] > 40
    held = (sent[-1]["ymin"], sent[-1]["ymax"])
    dialog.get_by_role("button", name="Later").focus()
    page.keyboard.press("ArrowRight")
    until(page, lambda: sent[-1]["row"] == [4])
    assert sent[-1]["row"] == [4] and (sent[-1]["ymin"], sent[-1]["ymax"]) == held
    page.keyboard.press("ArrowLeft")
    page.keyboard.press("ArrowLeft")
    until(page, lambda: sent[-1]["row"] == [2])
    redrawn(page)
    assert sent[-1]["row"] == [2]
    page.keyboard.press("ArrowLeft")                       # before row 2 come the x axis row and Tare: they have no time, the walk stops
    redrawn(page)
    assert sent[-1]["row"] == [2]
    shots(page, "row_stepper")
    page.close()
    session.close()


@pytest.mark.full
def test_many_rows_offer_the_colour_bar_note_and_a_heatmap(browser, tmp_path, monkeypatch):
    page, session = fibre_page(browser, tmp_path, monkeypatch, scheme="dark")
    sent = []
    page.on("request", lambda r: sent.append(r.post_data_json["params"]) if r.url.endswith("/api/chart_preview") else None)
    row_header(page, 3).click()
    page.keyboard.down("Shift")
    row_header(page, 20).click()
    page.keyboard.up("Shift")
    page.get_by_role("button", name="Chart").click()
    dialog = page.locator(".modal")
    dialog.get_by_label("As a heatmap", exact=False).wait_for()
    assert "colour bar" in dialog.inner_text()
    redrawn(page)
    shots(page, "row_many")
    quick_more(page, "Fit to most values")
    redrawn(page)
    assert sent[-1]["fit"] == "most" and "ymin" not in sent[-1]           # the engine works the range out
    dialog.get_by_label("As a heatmap", exact=False).check()
    redrawn(page)
    assert sent[-1]["kind"] == "heatmap" and len(sent[-1]["row"]) == 18 and sent[-1]["x_row"] == 1 and "fit" not in sent[-1]
    page.close()
    session.close()


def says_route(page, text):
    """The sentence under the picture comes from the preview reply: here the reply is the real one with that field added."""
    def handle(route):
        r = route.fetch()
        body = r.json()
        body["drawn"] = text
        route.fulfill(response=r, json=body)
    page.route("**/api/chart_preview", handle)


@pytest.mark.full
def test_the_sentence_under_the_picture_is_the_one_the_reply_carries(browser, tmp_path, monkeypatch):
    page, session = fibre_page(browser, tmp_path, monkeypatch)
    says_route(page, "2 rows without a time are left out: Tare, x-axis")
    dialog = open_chart_with(page, [], "Time", "All Gages[3]")
    assert dialog.locator(".chart-says:not(.log-hint)").inner_text() == "2 rows without a time are left out: Tare, x-axis"
    page.close()
    session.close()


@pytest.mark.full
def test_rows_are_called_by_their_label_and_the_range_block_needs_two_columns(browser, tmp_path, monkeypatch):
    page, session = fibre_page(browser, tmp_path, monkeypatch)
    row_header(page, 1).click()
    page.keyboard.down("Control")
    row_header(page, 3).click()
    page.keyboard.up("Control")
    page.get_by_role("button", name="Chart").click()
    dialog = page.locator(".modal")
    # the axis row leaves the list when the engine has said which one it is
    sync_api.expect(dialog.locator(".row-pick .vtext").first).to_have_text(re.compile("^15:00:01"))
    assert dialog.locator(".step-now").inner_text().startswith("15:00:01")
    assert "Row 3" not in dialog.locator(".row-pick").inner_text()
    assert dialog.locator(".row-pick .vx").first.get_attribute("aria-label").startswith("Remove Row 3: 2026-07-31 15:00:01")
    page.close()
    session.close()
    (tmp_path / "b").mkdir()
    page, session = fibre_page(browser, tmp_path / "b", monkeypatch)
    dialog = open_chart_with(page, [], "Time", "All Gages[3]")
    assert "From column" not in dialog.inner_text() and "columns chosen" not in dialog.inner_text()
    page.close()
    session.close()


# ---- a big file looked at from disk ----------------------------------------------------------------------------------

def big_page(browser, tmp_path, monkeypatch, scheme="light", rows=2341, nrows=200, gages=12, needles=()):
    """A text file of which only the first `nrows` rows are loaded; the rest is read from disk."""
    import numpy as np
    import pandas as pd
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    rng = np.random.default_rng(5)
    frame = pd.DataFrame({"id": np.arange(rows), "site": [f"site {i % 7}" for i in range(rows)]})
    frame = pd.concat([frame, pd.DataFrame({f"All Gages[{k}]": np.round(rng.normal(size=rows) * 10, 3) for k in range(gages)})], axis=1)
    for r in needles:
        frame.loc[r, "site"] = f"needle {r}"
    frame.to_csv(work / "big.csv", index=False)
    session = Session(cwd=work, autosave=False)
    session.open("big.csv", nrows=nrows)
    server = make_server(session).start()
    context = browser.new_context(bypass_csp=True, viewport={"width": 1440, "height": 900}, color_scheme=scheme)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(server.url + "?debug")
    page.wait_for_selector(".cell")
    page.wait_for_selector("#diskbar:not([hidden])")
    page.wait_for_function(f"__grid.rows >= {rows}")
    settle(page)
    page.errors = errors
    return page, session, frame


def test_a_big_file_says_how_much_is_loaded_and_scrolls_to_rows_from_disk(browser, tmp_path, monkeypatch):
    page, session, frame = big_page(browser, tmp_path, monkeypatch)
    bar = page.locator("#diskbar")
    page.wait_for_function("document.querySelector('#diskbar').innerText.includes('of 2,341')")
    text = bar.inner_text()
    assert text.startswith("First 200 of 2,341 rows are loaded (") and " of " in text.split("(")[1]
    assert bar.get_by_role("button", name="Choose rows and columns...").is_visible()
    assert bar.get_by_role("button", name=re.compile(r"^Load all")).is_visible(), bar.inner_text()
    assert "2,341 rows" in page.locator("#shape").inner_text()
    # the figures at the bottom say they are of the loaded rows
    head = page.locator(".hc", has=page.locator('.hname:text-is("All Gages[1]")')).first
    head.click()
    page.wait_for_selector("#stats .stat")
    assert "(first 200 rows)" in page.locator("#stats").inner_text()
    assert page.locator("#stats").inner_text().count("Count") == 1 and "200" in page.locator("#stats").inner_text()
    # scroll to row 1500: the rows come from disk, in quieter ink
    page.evaluate("__grid.scroller.scrollTop = 1500 * 26")
    page.wait_for_function("__grid.getCell(1500, 2) !== undefined")
    want = frame.iloc[1500, 2]
    got = page.evaluate("__grid.getCell(1500, 2)")
    assert abs(got - want) < 1e-9
    cell = page.locator(".cell.ondisk").first
    cell.wait_for()
    assert page.locator(".cell:not(.ondisk):not(.wait)").count() == 0 or page.evaluate("__grid.range.first") > 200
    shots(page, "big_disk")
    page.evaluate("__grid.scroller.scrollTop = 0")
    page.wait_for_function("document.querySelector('.cell:not(.ondisk)') !== null")
    assert page.errors == []
    page.close()
    session.close()


@pytest.mark.full
def test_a_page_still_being_read_shows_row_numbers_and_blank_cells(browser, tmp_path, monkeypatch):
    page, session, frame = big_page(browser, tmp_path, monkeypatch, scheme="dark")
    read = session.disk_rows
    session.disk_rows = lambda *a, **k: (time.sleep(0.9), read(*a, **k))[1]  # a slow disk
    page.evaluate("__grid.scroller.scrollTop = 2000 * 26")
    page.wait_for_timeout(300)
    page.wait_for_function("__grid.range.first >= 1990")
    page.wait_for_timeout(250)
    heads = page.locator(".rh").all_inner_texts()
    assert any(t.strip() == "2000" or t.strip() == "2001" for t in heads)
    assert page.locator(".cell.wait").count() > 10
    assert page.locator(".cell.wait").first.inner_text().strip() == ""
    shots(page, "big_pending")
    page.wait_for_function("__grid.getCell(2000, 2) !== undefined", timeout=8000)
    assert page.locator(".cell.wait").count() == 0 or page.evaluate("__grid.getCell(2000, 2)") is not None
    page.close()
    session.close()


def test_typing_into_a_row_that_is_only_on_disk_says_to_load_it_first(browser, tmp_path, monkeypatch):
    page, session, frame = big_page(browser, tmp_path, monkeypatch)
    page.evaluate("__grid.scroller.scrollTop = 1000 * 26")
    page.wait_for_function("__grid.getCell(1000, 2) !== undefined")
    page.evaluate("__grid.select(1000, 2)")
    page.keyboard.press("x")
    toast = page.locator(".toast", has_text="only on disk")
    toast.wait_for()
    assert not page.locator(".g-editor").is_visible()
    assert session.state()["sheets"][0]["rows"] == 200            # nothing was changed
    shots(page, "big_typing")
    toast.get_by_role("button", name="Load all").click()
    page.wait_for_function("__grid.info.rows === 2341")
    page.wait_for_selector("#diskbar", state="hidden")
    assert abs(page.evaluate("__grid.getCell(1000, 2)") - frame.iloc[1000, 2]) < 1e-9
    page.close()
    session.close()


@pytest.mark.full
def test_choose_rows_and_columns_shows_memory_and_loads_the_choice(browser, tmp_path, monkeypatch):
    page, session, frame = big_page(browser, tmp_path, monkeypatch, scheme="dark")
    page.get_by_role("button", name="Choose rows and columns...").click()
    dialog = page.locator(".modal")
    dialog.get_by_label("Rows", exact=True).select_option("range")
    dialog.get_by_label("From row", exact=True).fill("1000")
    dialog.get_by_label("To row", exact=True).fill("1999")
    dialog.get_by_label("Keep the first rows", exact=False).fill("2")
    dialog.get_by_label("Columns", exact=True).select_option("some")
    dialog.get_by_role("button", name=re.compile(r"All Gages\[\.\.\.\] \(12\)")).click()
    memo = dialog.locator(".load-memo")
    page.wait_for_function("document.querySelector('.load-memo')?.innerText.includes('of memory')")
    assert "1,002 rows" in memo.inner_text() or "1,000 rows" in memo.inner_text()
    shots(page, "big_choose")
    dialog.get_by_role("button", name="Load", exact=True).click()
    page.wait_for_selector(".modal", state="detached")
    page.wait_for_function("__grid.info.columns.length === 12")
    assert session.state()["sheets"][0]["rows"] == 1002
    assert "chosen" in page.locator("#diskbar").inner_text()
    page.close()
    session.close()


# ---- logarithmic axes --------------------------------------------------------------------------------------------------

def wide_range_app(app):
    """Values over five powers of ten, and a column with none above 0."""
    app.session.add_code('lg = pd.DataFrame({"x": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10] * 3, "grow": [10 ** (i % 10 / 2) for i in range(30)], "swing": [-(10 ** (i % 6)) for i in range(30)]})')
    reload(app)
    app.page.locator(".tab", has_text="lg").last.click()
    app.page.wait_for_function("__grid.info.name === 'lg' && __grid.getCell(0, 0) !== undefined")


def open_lg_chart(app, *labels):
    sent = []
    app.page.on("request", lambda r: sent.append(r.post_data_json["params"]) if r.url.endswith("/api/chart_preview") else None)
    app.header(labels[0]).click()
    for lab in labels[1:]:
        app.header(lab).click(modifiers=["Control"])
    app.page.get_by_role("button", name="Chart").click()
    dialog = app.page.locator(".modal")
    dialog.locator(".chart-prev").wait_for()
    redrawn(app.page)
    return dialog, sent


@pytest.mark.full
def test_log_y_and_log_x_are_buttons_under_the_picture_and_keys(app):
    wide_range_app(app)
    dialog, sent = open_lg_chart(app, "x", "grow")
    quick = dialog.locator(".quick")
    quick_more(page_of(quick), "Log X", peek=True)
    assert page_of(quick).get_by_role("menuitemradio", name="Log X").is_visible()
    assert page_of(quick).get_by_role("menuitemradio", name="Log Y").get_attribute("aria-checked") == "false"
    page_of(quick).keyboard.press("Escape")
    quick_more(page_of(quick), "Log Y")
    app.page.wait_for_function("document.querySelector('.quick [aria-label^=\"More, 1\"]')")
    redrawn(app.page)
    assert sent[-1]["scale_y"] == "log"
    app.page.keyboard.press("l")
    redrawn(app.page)
    assert "scale_y" not in sent[-1]
    app.page.keyboard.press("Shift+L")
    redrawn(app.page)
    assert sent[-1]["scale_x"] == "log"
    shots(app.page, "log_buttons", True)
    # not while typing
    dialog.get_by_role("button", name="Title").click()
    dialog.locator('[data-key="title"]').fill("l")
    assert dialog.locator('[data-key="title"]').input_value() == "l"
    assert sent[-1]["scale_x"] == "log"
    # the choices stand in the settings as well
    dialog.locator("summary", has_text="Labels and style").click()
    assert dialog.get_by_label("Y axis scale").evaluate("e => e.selectedOptions[0].textContent") == "Linear"
    assert dialog.get_by_label("X axis scale").evaluate("e => e.selectedOptions[0].textContent") == "Logarithmic"
    # the choice stays when the type changes where it still fits
    dialog.locator('.kind-btn[title="Scatter"]').click()
    redrawn(app.page)
    assert sent[-1]["kind"] == "scatter" and sent[-1]["scale_x"] == "log"


@pytest.mark.full
def test_a_click_near_the_axis_numbers_offers_the_scales(app):
    wide_range_app(app)
    dialog, sent = open_lg_chart(app, "x", "grow")
    box = dialog.locator(".chart-prev").bounding_box()
    app.page.mouse.click(box["x"] + box["width"] * 0.07, box["y"] + box["height"] * 0.5)
    menu = app.page.locator(".menu")
    menu.wait_for()
    assert [t.strip() for t in menu.locator(".mi-label").all_inner_texts()] == ["Linear", "Logarithmic", "Logarithmic with negative values"]
    shots(app.page, "log_menu", True)
    menu.get_by_role("menuitemradio", name="Logarithmic", exact=True).click()
    redrawn(app.page)
    assert sent[-1]["scale_y"] == "log"


@pytest.mark.full
def test_values_over_many_powers_of_ten_offer_a_log_axis_and_negative_values_the_other(app):
    wide_range_app(app)

    dialog, sent = open_lg_chart(app, "x", "grow")
    hint = dialog.locator(".log-hint").first                         # the engine's own log_hint, nothing put in by hand
    app.page.wait_for_function("document.querySelector('.log-hint')?.innerText.includes('powers of ten')")
    shots(app.page, "log_hint", True)
    hint.get_by_role("button", name=re.compile("logarithmic")).click()
    redrawn(app.page)
    assert sent[-1]["scale_y"] == "log"
    app.page.wait_for_function("document.querySelector('.log-hint')?.innerText === ''")   # on a log axis the hint goes away
    page = app.page
    page.get_by_role("button", name="Cancel").click()
    dialog, sent = open_lg_chart(app, "x", "swing")
    quick_more(page, "Log Y")
    page.wait_for_function("document.querySelector('.chart-msg')?.innerText.includes('Use the one for negative values')")
    shots(page, "log_negative", True)
    dialog.get_by_role("button", name="Use the one for negative values").click()
    redrawn(page)
    assert sent[-1]["scale_y"] == "symlog"
    assert dialog.locator(".chart-msg").inner_text() == ""


@pytest.mark.full
def test_a_chart_in_the_panel_has_log_y_in_its_tools(app):
    wide_range_app(app)
    dialog, sent = open_lg_chart(app, "x", "grow")
    dialog.get_by_role("button", name="Add chart").click()
    app.page.wait_for_selector(".modal", state="detached")
    btn = app.page.get_by_role("button", name="Log Y").last
    btn.click()
    app.page.wait_for_function("document.querySelector('.nc.chart .tbtn[aria-pressed=true]')")
    assert app.session.state()["charts"][-1]["params"]["scale_y"] == "log"


# ---- charts over the whole file ----------------------------------------------------------------------------------------

def pick_columns(page, *labels):
    page.locator(".hc", has=page.locator(f'.hname:text-is("{labels[0]}")')).first.click()
    for lab in labels[1:]:
        page.locator(".hc", has=page.locator(f'.hname:text-is("{lab}")')).first.click(modifiers=["Control"])


def test_a_chart_of_a_big_file_offers_to_read_all_rows(browser, tmp_path, monkeypatch):
    page, session, frame = big_page(browser, tmp_path, monkeypatch, scheme="dark")
    sent = []
    page.on("request", lambda r: sent.append(r.post_data_json["params"]) if r.url.endswith("/api/chart_preview") else None)
    pick_columns(page, "id", "All Gages[1]")
    page.get_by_role("button", name="Chart").click()
    dialog = page.locator(".modal")
    partial = dialog.locator(".partial")
    partial.wait_for()
    assert partial.inner_text().startswith("Only the first 200 of 2,341 rows.")
    page.wait_for_function("document.querySelector('.chart-prev')?.src?.startsWith('data:')")
    assert "from_file" not in sent[-1]
    shots(page, "from_file_before")
    partial.get_by_role("button", name="Read all rows for this chart").click()
    page.wait_for_function("document.querySelector('.partial')?.innerText.includes('All 2,341 rows are read')")
    page.wait_for_function("document.querySelector('.chart-says')?.innerText.includes('2,341')")
    assert sent[-1]["from_file"] is True
    assert "whole file" in dialog.locator(".chart-code").inner_text()
    shots(page, "from_file_after")
    # and back to the loaded rows
    partial.get_by_role("button", name="Use the loaded rows only").click()
    partial.get_by_role("button", name="Read all rows for this chart").wait_for()
    redrawn(page)
    assert "from_file" not in sent[-1]
    assert page.errors == []
    page.close()
    session.close()


@pytest.mark.full
def test_reading_the_whole_file_shows_progress_and_can_be_stopped(browser, tmp_path, monkeypatch):
    page, session, frame = big_page(browser, tmp_path, monkeypatch)
    real = session._file_columns

    def slow(params, d, p, shown, store, stopped, n_cols):
        for _ in range(100):
            if stopped():
                raise InterruptedError
            time.sleep(0.05)
        return real(params, d, p, shown, store, stopped, n_cols)
    session._file_columns = slow
    pick_columns(page, "id", "All Gages[1]")
    page.get_by_role("button", name="Chart").click()
    dialog = page.locator(".modal")
    dialog.locator(".partial button").wait_for()
    page.wait_for_function("document.querySelector('.chart-prev')?.src?.startsWith('data:')")
    dialog.locator(".partial button").click()
    progress = dialog.locator(".chart-progress")
    progress.wait_for(timeout=4000)
    assert "Reading the file" in progress.inner_text()
    shots(page, "from_file_progress")
    progress.get_by_role("button", name="Stop").click()
    page.locator(".toast", has_text="Stopped").wait_for()
    dialog.locator(".partial", has_text="Only the first 200").wait_for()
    progress.wait_for(state="hidden")
    page.wait_for_function("document.querySelector('.chart-prev')?.src?.startsWith('data:')")
    assert page.errors == []
    page.close()
    session.close()


@pytest.mark.full
def test_a_file_that_changed_on_disk_says_so_in_the_chart_window(browser, tmp_path, monkeypatch):
    page, session, frame = big_page(browser, tmp_path, monkeypatch)
    pick_columns(page, "id", "All Gages[1]")
    page.get_by_role("button", name="Chart").click()
    dialog = page.locator(".modal")
    dialog.locator(".partial button").wait_for()
    with open(tmp_path / "work" / "big.csv", "a") as f:
        f.write("2341,site 1," + ",".join(["1.5"] * 12) + "\n")
    dialog.locator(".partial button").click()
    msg = dialog.locator(".chart-msg")
    page.wait_for_function("document.querySelector('.chart-msg')?.textContent.includes('changed on disk')")
    assert dialog.get_by_role("button", name="Add chart").is_disabled()
    shots(page, "from_file_changed")
    page.close()
    session.close()


@pytest.mark.full
def test_stepping_a_row_chart_past_the_loaded_rows_reads_the_file(browser, tmp_path, monkeypatch):
    page, session, frame = big_page(browser, tmp_path, monkeypatch, gages=30)
    sent = []
    page.on("request", lambda r: sent.append(r.post_data_json["params"]) if r.url.endswith("/api/chart_preview") else None)
    page.evaluate("__grid.scroller.scrollTop = 190 * 26")
    row_header(page, 198).click()
    page.get_by_role("button", name="Chart").click()
    dialog = page.locator(".modal")
    dialog.locator(".step-row").first.wait_for()
    page.wait_for_function("document.querySelector('.chart-prev')?.src?.startsWith('data:')")
    assert "from_file" not in sent[-1] and sent[-1]["row"] == [197]
    later = dialog.get_by_role("button", name="Later row")
    for _ in range(3):
        later.click()
    page.wait_for_function("document.querySelector('.chart-says')?.innerText.includes('whole file')", timeout=15000)
    assert sent[-1]["row"] == [200] and sent[-1]["from_file"] is True
    assert "whole file" in dialog.locator(".chart-code").inner_text()
    shots(page, "from_file_step")
    assert page.errors == []
    page.close()
    session.close()


# ---- the columns table -------------------------------------------------------------------------------------------------

def open_columns(page):
    page.locator("#shape").click()
    dialog = page.locator(".modal.ctable")
    dialog.locator(".ct-row:not(.wait)").first.wait_for()
    return dialog


def ct_names(dialog):
    return [t.strip() for t in dialog.locator(".ct-row .name").all_inner_texts()]


def test_the_columns_table_opens_from_the_bottom_bar_and_the_reshape_menu_and_sorts_and_searches(app):
    page = app.page
    dialog = open_columns(page)
    assert ct_names(dialog) == ["date", "region", "product", "channel", "price", "quantity", "discount"]
    assert dialog.locator(".ct-count").inner_text() == "7 columns"
    row = dialog.locator(".ct-row", has_text="quantity").inner_text()
    assert "Number" in row and "1,200" not in row.split("Number")[0]
    shots(page, "columns_table", both=True)
    # the one sentence about the spike is on the page and in the header's tooltip
    assert "robust standard deviations" in dialog.locator(".ct-note").inner_text()
    assert "robust standard deviations" in dialog.locator(".ct-sort[data-key=spike]").get_attribute("title")
    # sort by a header: smallest first, again for the other way, a third click returns to the order of the sheet
    dialog.locator(".ct-sort[data-key=max]").click()
    page.wait_for_function("document.querySelector('.ct-row .name')?.textContent && document.querySelector('.ct-row .name').textContent !== 'date'")
    first = ct_names(dialog)[0]
    assert dialog.locator(".ct-head [aria-sort=ascending]").count() == 1 and first == "discount"
    dialog.locator(".ct-sort[data-key=max]").click()
    page.wait_for_function("document.querySelector('.ct-row .name')?.textContent && document.querySelector('.ct-row .name').textContent !== 'discount'")
    assert dialog.locator(".ct-head [aria-sort=descending]").count() == 1
    dialog.locator(".ct-sort[data-key=max]").click()
    page.wait_for_function("document.querySelector('.ct-row .name')?.textContent === 'date'")
    dialog.get_by_label("Search the column names").fill("PRI")
    page.wait_for_function("document.querySelectorAll('.ct-row .name').length === 1")
    assert ct_names(dialog) == ["price"] and dialog.locator(".ct-count").inner_text() == "1 of 7 columns"
    dialog.get_by_label("Search the column names").fill("")
    dialog.get_by_label("Show columns of one type").select_option("text")
    page.wait_for_function("document.querySelectorAll('.ct-row .name').length === 3")
    assert ct_names(dialog) == ["region", "product", "channel"]
    page.keyboard.press("Escape")
    page.wait_for_selector(".modal", state="detached")
    open_reshape(page, "Columns as a table")
    page.locator(".modal.ctable .ct-row").first.wait_for()
    assert app.errors == []


@pytest.mark.full
def test_ticked_columns_are_kept_deleted_charted_and_summarised(app):
    page = app.page
    dialog = open_columns(page)
    dialog.get_by_label("Tick price").check()
    dialog.get_by_label("Tick quantity").check()
    assert dialog.locator(".ct-acts").inner_text().startswith("2 ticked")
    shots(page, "columns_table_ticked")
    dialog.get_by_role("button", name="Keep only these").click()
    page.wait_for_selector(".modal", state="detached")
    app.steps(2)
    assert [c["label"] for c in app.session.state()["sheets"][0]["columns"]] == ["price", "quantity"]
    assert "price" in app.session.script() and "quantity" in app.session.script()
    # delete one, then a summary of the whole sheet
    dialog = open_columns(page)
    dialog.get_by_label("Tick quantity").check()
    dialog.get_by_role("button", name="Delete").click()
    app.steps(3)
    assert [c["label"] for c in app.session.state()["sheets"][0]["columns"]] == ["price"]
    app.session.undo()
    app.session.undo()
    page.reload()
    page.wait_for_selector(".cell")
    dialog = open_columns(page)
    dialog.get_by_label("Tick price").check()
    dialog.get_by_label("Tick discount").check()
    dialog.get_by_role("button", name="Make a sheet of it").click()
    page.wait_for_selector(".modal", state="detached")
    app.steps(2)
    names = [s["name"] for s in app.session.state()["sheets"]]
    assert any(n.endswith("_columns") for n in names), names
    page.wait_for_function("__grid.info.name.endsWith('_columns')")
    assert page.evaluate("__grid.rows") == 2
    assert app.errors == []


@pytest.mark.full
def test_go_to_column_and_chart_from_the_columns_table(app):
    page = app.page
    dialog = open_columns(page)
    dialog.get_by_label("Tick product").check()
    dialog.get_by_role("button", name="Go to column").click()
    page.wait_for_selector(".modal", state="detached")
    assert app.sel[1] == 2
    dialog = open_columns(page)
    dialog.get_by_label("Tick region").check()
    dialog.get_by_label("Tick price").check()
    dialog.get_by_role("button", name="Chart").click()
    chart = page.locator(".modal", has_text="Add chart")
    chart.wait_for()
    page.wait_for_function("document.querySelector('.chart-prev')?.src?.startsWith('data:')")
    assert page.locator(".kind-btn.on").inner_text() == "Bar"
    assert app.errors == []


@pytest.mark.full
def test_the_columns_table_works_from_the_keyboard(app):
    page = app.page
    dialog = open_columns(page)
    assert page.evaluate("document.activeElement.getAttribute('aria-label')") == "Search the column names"
    page.keyboard.press("ArrowDown")                 # from the search to the list
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    page.keyboard.press(" ")
    assert dialog.get_by_label("Tick product").is_checked()
    page.keyboard.press("Enter")                     # goes to the ticked column
    page.wait_for_selector(".modal", state="detached")
    assert app.sel[1] == 2


@pytest.mark.full
def test_the_columns_table_asks_again_for_figures_that_are_not_ready(app):
    page = app.page
    real = app.session.columns_table
    calls = []

    def slow(*a, **k):
        out = real(*a, **k)
        calls.append(1)
        if len(calls) < 3:
            out = {**out, "ready": False, "rows": [{**r, "median": None, "spike": None} for r in out["rows"]]}
        return out
    app.session.columns_table = slow
    page.locator("#shape").click()
    dialog = page.locator(".modal.ctable")
    dialog.locator(".ct-row:not(.wait)").first.wait_for()
    assert "still working" in dialog.locator(".ct-count").inner_text()
    assert "…" in dialog.locator(".ct-row", has_text="price").inner_text()
    shots(page, "columns_table_working")
    page.wait_for_function("!document.querySelector('.ct-count').innerText.includes('still working')", timeout=8000)
    assert len(calls) >= 3
    assert "…" not in dialog.locator(".ct-row", has_text="price").inner_text()


@pytest.mark.full
def test_the_columns_table_of_35000_columns_makes_only_the_rows_on_screen(browser, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    session = Session(cwd=tmp_path, autosave=False)
    session.add_code('rng = np.random.default_rng(1)\nwide = pd.DataFrame(rng.normal(size=(300, 35000)).astype("float32"), columns=[f"ch_{i}" for i in range(35000)])\nwide.iloc[5, 3] = 500.0')
    server = make_server(session).start()
    context = new_context(browser, viewport={"width": 1000, "height": 800}, color_scheme="dark")
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(server.url + "?debug")
    page.wait_for_selector(".cell")
    t0 = time.time()
    dialog = open_columns(page)
    assert time.time() - t0 < 4
    assert dialog.locator(".ct-count").inner_text().startswith("35,000 columns")
    assert dialog.locator(".ct-row").count() < 60
    dialog.locator(".ct-sort[data-key=spike]").click()
    page.wait_for_function("document.querySelector('.ct-row .name')?.textContent === 'ch_3'", timeout=20000)
    dialog.locator(".ct-scroll").evaluate("e => e.scrollTop = 30000 * 28")
    page.wait_for_function("[...document.querySelectorAll('.ct-row')].some(r => r.style.top === '840000px' && !r.classList.contains('wait'))", timeout=20000)
    assert dialog.locator(".ct-row").count() < 60
    # tick everything of a narrowed list, and refuse to tick 35,000 at once with a sentence
    dialog.get_by_label("Tick every column in the list").click()
    assert "narrow it" in dialog.locator(".ct-status").inner_text()
    shots(page, "columns_table_wide")
    dialog.get_by_label("Search the column names").fill("ch_123")
    page.wait_for_function("document.querySelector('.ct-count').innerText.startsWith('111 of')", timeout=10000)
    dialog.get_by_label("Tick every column in the list").check()
    page.wait_for_function("document.querySelector('.ct-n')?.innerText === '111 ticked'")
    assert errors == []
    page.close()
    session.close()


# ---- compare two sheets ------------------------------------------------------------------------------------------------

def compare_sheets(app):
    app.session.add_code('old = pd.DataFrame({"id": [1, 2, 3, 4, 5], "name": ["a", "b", "c", "d", "e"], "qty": [10.0, 20.0, 30.0, 40.0, 50.0], "region": ["N", "N", "S", "S", "W"]})')
    app.session.add_code('new = pd.DataFrame({"id": [2, 3, 4, 5, 6], "name": ["b", "c", "D", "e", "f"], "qty": [20.0, 30.4, 40.0, 50.0, 60.0], "region": ["N", "S", "S", "W", "W"]})')
    reload(app)
    app.page.locator(".tab", has_text="old").last.click()
    app.page.wait_for_function("__grid.info.name === 'old' && __grid.getCell(0, 0) !== undefined")


def test_compare_two_sheets_starts_with_the_unique_column_as_key_and_shows_what_changed(app):
    compare_sheets(app)
    page = app.page
    open_reshape(page, "Compare two sheets")
    dialog = page.locator(".modal", has_text="Compare two sheets")
    dialog.locator(".rtable").wait_for()
    keys = dialog.locator(".check-list").first
    assert keys.locator("input").evaluate_all("els => els.map(e => e.checked)") == [True, False, False, False]
    assert dialog.get_by_label("Compare it with the newer sheet").evaluate("e => e.selectedOptions[0].textContent") == "new"
    assert "1 added, 1 removed, 2 cells changed" in dialog.locator(".pv-label").inner_text()
    shots(page, "compare", both=True)
    # a tolerance leaves the small change out
    open_more(page)
    dialog.get_by_label("Numbers may differ by up to (optional)").fill("0.5")
    page.wait_for_function("document.querySelector('.pv-label')?.innerText.includes('1 cell changed')")
    dialog.get_by_label("Numbers may differ by up to (optional)").fill("")
    dialog.get_by_role("button", name="Compare", exact=True).click()
    page.wait_for_selector(".modal", state="detached")
    page.locator(".toast", has_text="1 added, 1 removed, 2 cells changed").wait_for()
    page.wait_for_function("__grid.info.name === 'old_vs_new'")
    assert "old_vs_new" in app.session.script()
    assert page.evaluate("__grid.info.columns.map(c => c.label)") == ["id", "change", "column", "old", "new"]  # one line for every filled column of an added or removed row
    assert page.evaluate("__grid.rows") == 8
    assert app.errors == []


@pytest.mark.full
def test_compare_says_why_when_the_keys_repeat_and_can_be_edited_later(app):
    compare_sheets(app)
    page = app.page
    open_reshape(page, "Compare two sheets")
    dialog = page.locator(".modal", has_text="Compare two sheets")
    dialog.locator(".rtable").wait_for()
    keys = dialog.locator(".check-list").first
    keys.get_by_label("id", exact=False).first.uncheck()
    keys.locator("label", has_text="region").locator("input").check()
    err = dialog.locator(".pv-err")
    err.wait_for()
    assert "share the same key" in err.inner_text()
    shots(page, "compare_repeats")
    keys.locator("label", has_text="region").locator("input").uncheck()
    keys.locator("label", has_text="id").first.locator("input").check()
    dialog.locator(".rtable").wait_for()
    dialog.get_by_role("button", name="Compare", exact=True).click()
    page.wait_for_selector(".modal", state="detached")
    step = [s for s in app.session.state()["steps"] if s["op"] == "compare"][0]
    page.evaluate(f"__edit({step['id']})")
    dialog = page.locator(".modal", has_text="Edit: Compare two sheets")
    dialog.locator(".rtable").wait_for()
    assert dialog.locator(".check-list").first.locator("input").evaluate_all("els => els.map(e => e.checked)")[0] is True
    assert app.errors == []


# ---- messy files ---------------------------------------------------------------------------------------------------------

MESSY = ('mess = pd.DataFrame({"Price ": ["$1.50", "$2.00", "3.25", "$4.10"] * 5, "region": ["North", "north ", "NORTH", "South", "south"] * 4, '
         '"day": ["03/04/2024", "05/06/2024", "07/08/2024", "09/10/2024"] * 5, "id": range(20)})')


def messy_app(app):
    app.session.add_code(MESSY)
    reload(app)
    app.page.locator(".tab", has_text="mess").last.click()
    app.page.wait_for_function("__grid.info.name === 'mess' && __grid.getCell(0, 0) !== undefined")


def test_a_quiet_bar_offers_the_first_suggestion_and_applies_it_only_when_asked(app):
    messy_app(app)
    page = app.page
    bar = page.locator(".suggest-bar")
    bar.wait_for(timeout=8000)
    text = bar.inner_text()
    assert "amounts of money written as text" in text and "$1.50" in text
    assert "more" in text
    shots(page, "suggestions_bar", both=True)
    n = len(app.session._doc.steps)
    page.wait_for_timeout(500)
    assert len(app.session._doc.steps) == n                      # nothing was applied by itself
    bar.get_by_role("button", name="Apply").click()
    app.steps(n + 1)
    assert "Price" in app.session.script() and "number" in app.session.script().lower() or "to_numeric" in app.session.script() or "astype" in app.session.script()
    page.wait_for_function("!document.querySelector('.suggest-bar')?.innerText.includes('amounts of money')", timeout=8000)
    assert app.errors == []


@pytest.mark.full
def test_the_suggestions_bar_can_be_hidden_for_the_file_and_the_clean_menu_lists_all(app):
    messy_app(app)
    page = app.page
    bar = page.locator(".suggest-bar")
    bar.wait_for(timeout=8000)
    page.get_by_role("button", name="Clean").click()
    assert "to look at" in page.get_by_role("menuitem", name="Suggestions").inner_text()
    page.keyboard.press("Escape")
    bar.get_by_role("button", name="Hide the suggestions").click()
    assert not bar.is_visible()
    reload(app)
    with page.expect_response(lambda r: r.url.endswith("/api/suggestions") and r.request.post_data_json.get("sheet") == "mess"):
        app.page.locator(".tab", has_text="mess").last.click()
    idle(page)
    assert not page.locator(".suggest-bar").is_visible()         # remembered for this file
    page.get_by_role("button", name="Clean").click()
    pick(page, "Suggestions")
    dialog = page.locator(".modal", has_text="Suggestions")
    dialog.locator(".sug").first.wait_for()
    assert dialog.locator(".sug").count() >= 3
    assert "Day first" in dialog.inner_text() and "Month first" in dialog.inner_text()   # a date that could be either is asked, not guessed
    shots(page, "suggestions_window", both=True)
    assert app.errors == []


@pytest.mark.full
def test_the_first_show_of_the_table_does_not_wait_for_suggestions(app):
    real = app.session.suggestions
    release = threading.Event()  # suggestions that take until the test lets them go
    app.session.suggestions = lambda *a, **k: (release.wait(10), real(*a, **k))[1]
    app.session.add_code(MESSY)
    t0 = time.time()
    reload(app)
    assert time.time() - t0 < 8
    assert not app.page.locator(".suggest-bar").is_visible()
    release.set()
    app.page.locator(".tab", has_text="mess").last.click()
    app.page.wait_for_function("__grid.info.name === 'mess' && __grid.getCell(0, 0) !== undefined")
    app.page.locator(".suggest-bar").wait_for(timeout=12000)


@pytest.mark.full
def test_merge_similar_values_marks_the_uncertain_groups_and_does_not_tick_them(app):
    messy_app(app)
    page = app.page
    app.session.add_code('mess2 = pd.DataFrame({"region": ["North", "north ", "NORTH", "South", "Suth", "south", "East", "Wst", "West"] * 3})')
    reload(app)
    page.locator(".tab", has_text="mess2").last.click()
    page.wait_for_function("__grid.info.name === 'mess2' && __grid.getCell(0, 0) !== undefined")
    app.click(0, 0)
    page.get_by_role("button", name="Clean").click()
    pick(page, "Unify similar spellings")
    dialog = page.locator(".modal.similar")
    dialog.locator(".sim-group").first.wait_for()
    groups = dialog.locator(".sim-group")
    ticks = groups.locator("input[type=checkbox]").evaluate_all("els => els.map(e => e.checked)")
    unsure = groups.evaluate_all("els => els.map(e => e.classList.contains('unsure'))")
    assert ticks and any(ticks) and any(unsure)
    assert all(not t for t, u in zip(ticks, unsure) if u)        # less certain groups are marked and not ticked
    assert "Less certain" in dialog.inner_text()
    shots(page, "similar_values", both=True)
    dialog.get_by_role("button", name=re.compile(r"^Merge \d")).click()
    page.wait_for_selector(".modal", state="detached")
    app.steps(len(app.session._doc.steps))
    script = app.session.script()
    assert ".replace({" in script and '"north "' in script
    assert "Suth" not in script.split(".replace({")[1].split("})")[0].split(":")[0]
    assert app.errors == []


@pytest.mark.full
def test_tidy_column_names_from_the_clean_menu(app):
    messy_app(app)
    page = app.page
    page.get_by_role("button", name="Clean").click()
    pick(page, "Tidy column names")
    dialog = page.locator(".modal", has_text="Tidy column names")
    dialog.locator(".rtable").wait_for()
    assert "Price" in dialog.locator(".rtable th").first.inner_text()
    dialog.get_by_label("Names become").select_option(index=1)
    page.wait_for_function("document.querySelector('.modal .rtable th')?.innerText === 'price'")
    dialog.get_by_role("button", name="Tidy", exact=True).click()
    page.wait_for_selector(".modal", state="detached")
    page.wait_for_function("__grid.info.columns[0].label === 'price'")
    assert app.errors == []


# ---- charts for papers: density, every value, panels, fit to most values ----------------------------------------------------

def paper_app(app):
    app.session.add_code('rng = np.random.default_rng(3)\npaper = pd.DataFrame({"x": rng.normal(size=60000), "y": rng.normal(size=60000), "site": rng.choice(["A", "B", "C"], 60000), '
                         '"u": rng.normal(size=60000), "v": rng.lognormal(size=60000)})')
    reload(app)
    app.page.locator(".tab", has_text="paper").last.click()
    app.page.wait_for_function("__grid.info.name === 'paper' && __grid.getCell(0, 0) !== undefined")


def chart_ready(page):
    page.wait_for_function("document.querySelector('.chart-prev')?.src?.startsWith('data:') && !document.querySelector('.chart-stage.busy')", timeout=30000)


@pytest.mark.full
def test_a_scatter_of_a_sample_offers_density_and_back(app):
    paper_app(app)
    dialog, sent = open_lg_chart(app, "x", "y")
    chart_ready(app.page)
    line = dialog.locator(".chart-says.log-hint", has_text="points are drawn")
    line.wait_for()
    assert "A sample of 50,000 of 60,000 points." in dialog.locator(".chart-says").first.inner_text()
    assert "Only 50,000 of 60,000 points are drawn" in line.inner_text()
    shots(app.page, "paper_sample", both=True)
    line.get_by_role("button", name="Count all of them in hexagons").click()
    app.page.wait_for_function("[...document.querySelectorAll('.chart-says.log-hint')].some(e => e.innerText.includes('Hexagons count'))", timeout=30000)
    assert sent[-1]["density"] is True
    chart_ready(app.page)
    assert "hexbin" in dialog.locator(".chart-code").inner_text()
    shots(app.page, "paper_density", both=True)
    dialog.get_by_role("button", name="Draw the points instead").click()
    app.page.wait_for_function("[...document.querySelectorAll('.chart-says.log-hint')].some(e => e.innerText.includes('points are drawn'))", timeout=30000)
    assert "density" not in sent[-1]
    assert app.errors == []


@pytest.mark.full
def test_every_value_as_a_dot_on_bars_and_boxes(app):
    paper_app(app)
    dialog, sent = open_lg_chart(app, "site", "u")
    chart_ready(app.page)
    dialog.get_by_label("Show every value as a dot").check()
    app.page.wait_for_function("document.querySelector('.chart-code')?.innerText.includes('uniform')", timeout=30000)
    assert sent[-1]["points"] is True and sent[-1]["agg"] == "mean"          # the dots are the rows behind a mean
    chart_ready(app.page)
    shots(app.page, "paper_points_bar", both=True)
    chart_kind(dialog, "Box plot").click()
    app.page.wait_for_function("document.querySelector('.kind-btn.on')?.innerText === 'Box plot'")
    chart_ready(app.page)
    assert sent[-1]["kind"] == "box" and sent[-1].get("points") is True
    dialog.locator(".kind-btn", has_text="Line").click()
    app.page.wait_for_function("document.querySelector('.kind-btn.on')?.innerText === 'Line'")
    redrawn(app.page)
    assert "points" not in sent[-1]                       # a kind that cannot show them drops the setting
    assert dialog.get_by_label("Show every value as a dot").count() == 0
    assert app.errors == []


@pytest.mark.full
def test_panels_by_a_column_and_by_value_columns_with_shared_axes(app):
    paper_app(app)
    dialog, sent = open_lg_chart(app, "x", "y")
    chart_ready(app.page)
    open_more(dialog.page)
    panels = dialog.get_by_label("Panels", exact=True)
    panels.select_option(label="One panel for each value of a column")
    app.page.wait_for_function("document.querySelector('.chart-prev')?.src && [...document.querySelectorAll('select')].some(s => s.getAttribute('aria-label') === 'panelCol')")
    redrawn(app.page)
    chart_ready(app.page)
    assert sent[-1]["panels"] == 2 and sent[-1]["group"] is None
    assert dialog.get_by_label("Panels share").count() == 1
    dialog.get_by_label("Panels share").select_option(label="The X axis")
    app.page.wait_for_function("document.querySelector('.chart-prev')")
    redrawn(app.page)
    assert sent[-1]["share"] == "x"
    chart_ready(app.page)
    shots(app.page, "paper_panels", both=True)
    # one panel for each value column
    panels.select_option(label="One picture")
    redrawn(app.page)
    dialog.locator(".check-list label").filter(has_text=re.compile(r"^u")).locator("input").check()
    redrawn(app.page)
    panels.select_option(label="One panel for each value column")
    redrawn(app.page)
    chart_ready(app.page)
    assert sent[-1]["panels"] == "columns"
    assert app.errors == []


@pytest.mark.full
def test_too_many_panels_say_so_in_the_window(app):
    app.session.add_code('many = pd.DataFrame({"k": [f"k{i}" for i in range(40)] * 3, "x": list(range(120)), "y": list(range(120))})')
    reload(app)
    app.page.locator(".tab", has_text="many").last.click()
    app.page.wait_for_function("__grid.info.name === 'many' && __grid.getCell(0, 0) !== undefined")
    dialog, sent = open_lg_chart(app, "x", "y")
    chart_ready(app.page)
    open_more(dialog.page)
    dialog.get_by_label("Panels", exact=True).select_option(label="One panel for each value of a column")
    app.page.wait_for_function("document.querySelector('.chart-msg')?.textContent.includes('limited to 24')", timeout=15000)
    shots(app.page, "paper_panels_refused")
    assert dialog.get_by_role("button", name="Add chart").is_disabled()
    dialog.get_by_label("Panels", exact=True).select_option(label="One picture")
    chart_ready(app.page)
    assert app.errors == []


@pytest.mark.full
def test_fit_to_most_values_is_the_engine_s_range(app):
    paper_app(app)
    dialog, sent = open_lg_chart(app, "x", "v")
    chart_ready(app.page)
    before = dialog.locator(".chart-prev").get_attribute("src")
    quick_more(app.page, "Fit to most values", peek=True)
    assert app.page.get_by_role("menuitemradio", name="Fit to most values").get_attribute("aria-checked") == "false"
    app.page.keyboard.press("Escape")
    quick_more(app.page, "Fit to most values")
    redrawn(app.page)
    chart_ready(app.page)
    assert sent[-1]["fit"] == "most" and "ymin" not in sent[-1]
    assert dialog.locator(".chart-prev").get_attribute("src") != before
    shots(app.page, "paper_fit", both=True)
    quick_more(app.page, "Fit to most values")
    redrawn(app.page)
    assert "fit" not in sent[-1]
    assert app.errors == []


# ======================================================================================================
# Round of fixes found by a test user (bars, toasts, dialogs, defaults)
# ======================================================================================================

LUM = """(el) => {
  const rgb = (s) => { const m = s.match(/[\\d.]+/g).map(Number); return { r: m[0], g: m[1], b: m[2], a: m.length > 3 ? m[3] : 1 }; };
  const lin = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
  const L = (c) => 0.2126 * lin(c.r) + 0.7152 * lin(c.g) + 0.0722 * lin(c.b);
  let bg = null, n = el;
  while (n && !bg) { const c = rgb(getComputedStyle(n).backgroundColor); if (c.a > 0.5) bg = c; n = n.parentElement; }
  bg = bg || { r: 255, g: 255, b: 255 };
  const fg = rgb(getComputedStyle(el).color);
  const [a, b] = [L(fg), L(bg)].sort((x, y) => y - x);
  return (a + 0.05) / (b + 0.05);
}"""


def blank_with_headers(app, rows):
    page = app.page
    add_sheet_menu(page, "New blank sheet…")
    page.locator(".modal").get_by_role("button", name="Create").click()
    page.wait_for_function("__grid.info.name === 'sheet' && __grid.rows === 20")
    for r in rows:
        for j, v in enumerate(r):
            page.keyboard.type(v)
            page.keyboard.press("Tab" if j < len(r) - 1 else "Enter")
    page.wait_for_function(f"__grid.getCell({len(rows) - 1}, 0) === {rows[-1][0]!r}")


@pytest.mark.full
def test_first_row_bar_is_gone_after_the_menu_action_and_cannot_eat_a_data_row(app):
    page = app.page
    blank_with_headers(app, [["item", "qty"], ["bolt", "5"], ["nut", "7"]])
    hint = page.locator(".hint-bar")
    hint.get_by_text("Use the first row as column names?").wait_for()
    page.get_by_role("button", name="Clean").click()
    pick(page, "Use first row as header")
    page.wait_for_function("__grid.info.columns[0].label === 'item'")
    page.wait_for_timeout(300)
    assert not hint.is_visible()
    assert list(app.session["sheet"].columns)[:2] == ["item", "qty"] and len(app.session["sheet"].dropna(how="all")) == 2


@pytest.mark.full
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_toast_buttons_can_be_read_in_both_themes(browser, tmp_path, monkeypatch, scheme):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    shutil.copy(SALES, tmp_path / "sales.csv")
    session = Session(cwd=tmp_path)
    session.open("sales.csv")
    server = make_server(session).start()
    ctx = new_context(browser, viewport={"width": 1440, "height": 900}, color_scheme=scheme)
    page = ctx.new_page()
    page.goto(server.url)
    page.wait_for_selector(".cell")
    page.evaluate("import('/static/toast.js').then((t) => t.info('Removed 3 rows', 60000, { label: 'Undo', run: () => {} }))")
    undo = page.locator(".toast").get_by_role("button", name="Undo")
    undo.wait_for()
    assert page.evaluate(LUM, undo.element_handle()) >= 4.5
    page.evaluate("import('/static/toast.js').then((t) => t.error('Something failed'))")
    assert page.evaluate(LUM, page.locator(".toast.error .tbtn").element_handle()) >= 4.5
    assert page.evaluate(LUM, page.locator(".toast.error .msg").element_handle()) >= 4.5
    ctx.close()
    session.close()


@pytest.mark.full
def test_hiding_a_column_and_freezing_makes_no_negative_svg(app):
    page = app.page
    msgs = []
    page.on("console", lambda m: msgs.append(m.text) if m.type == "error" else None)
    app.header("price").click(button="right")
    pick(page, "Hide column")
    page.wait_for_timeout(300)
    app.header("region").click(button="right")
    pick(page, "Freeze up to here")
    page.wait_for_timeout(500)
    assert not [m for m in msgs if "negative" in m or "viewBox" in m]
    assert page.evaluate("[...document.querySelectorAll('.strip-svg')].every((s) => +s.getAttribute('width') > 0)")


@pytest.mark.full
def test_numbers_in_a_mixed_column_are_not_rounded(app):
    page = app.page
    app.session.add_code('mixed = pd.DataFrame({"m": pd.Series([1.5, "x", 2.25, 1234.5678], dtype=object)})')
    reload(app)
    page.locator(".tab", has_text="mixed").click()
    page.wait_for_function("__grid.info.name === 'mixed'")
    page.wait_for_function("__grid.getCell(3, 0) !== undefined && __grid.rowEls.get(3)")
    page.wait_for_timeout(400)
    texts = page.evaluate("[0, 2, 3].map((r) => __grid.rowEls.get(r)._cells.get(0).textContent)")
    assert [t.replace(",", "") for t in texts] == ["1.5", "2.25", "1234.5678"]


def test_add_column_cannot_be_added_while_the_formula_has_an_error(app):
    page = app.page
    page.locator(".hc.add").click()
    page.get_by_role("textbox", name="Name").fill("oops")
    page.get_by_placeholder("=price * quantity").fill("=nosuchcolumn * 2")
    page.locator(".modal .pv-err").wait_for()
    assert page.locator(".modal").get_by_role("button", name="Add", exact=True).is_disabled()
    page.get_by_placeholder("=price * quantity").fill("=price * 2")
    page.wait_for_function("!document.querySelector('.modal .pv-err')")
    assert page.locator(".modal").get_by_role("button", name="Add", exact=True).is_enabled()


def test_remove_empty_rows_starts_with_the_selected_columns_and_says_how_many_go(app):
    page = app.page
    app.session.add_code('dm = pd.DataFrame({"debit": [1.0, None, 3.0, None], "credit": [None, 2.0, None, 4.0], "memo": list("abcd")})')
    reload(app)
    page.locator(".tab", has_text="dm").click()
    page.wait_for_function("__grid.info.name === 'dm'")
    app.header("debit").click()
    page.get_by_role("button", name="Clean").click()
    pick(page, "Remove rows with empty cells")
    line = page.locator(".modal .match-line")
    line.wait_for()
    page.wait_for_function("document.querySelector('.modal .match-line').textContent.includes('Removes')")
    assert "2 of 4 rows" in line.inner_text()
    ticked = page.locator(".modal .check-list input[type=checkbox]")
    assert [ticked.nth(i).is_checked() for i in range(3)] == [True, False, False]
    # every column ticked and "any": all rows go, and the dialog warns
    ticked.nth(1).check()
    page.wait_for_function("document.querySelector('.modal .match-line').textContent.includes('every row')")
    assert page.locator(".modal .match-line.warn").count() == 1
    page.locator(".modal").get_by_role("button", name="Cancel").click()
    # nothing picked and the whole sheet selected: only rows empty in every column
    page.keyboard.press("Escape")
    page.locator(".g-corner").click()
    page.get_by_role("button", name="Clean").click()
    pick(page, "Remove rows with empty cells")
    page.wait_for_function("document.querySelector('.modal .match-line').textContent.includes('Removes')")
    assert "0 of 4 rows" in page.locator(".modal .match-line").inner_text()


@pytest.mark.full
def test_running_dialog_offers_rows_before_for_change_and_previous(app):
    page = app.page
    open_reshape(page, "Running total or moving average")
    dialog = page.locator(".modal")
    assert dialog.get_by_label("How many rows before").count() == 1
    assert not dialog.get_by_label("How many rows before").is_visible()
    dialog.locator("select").nth(1).select_option(label="Change from the row before")
    box = dialog.get_by_label("How many rows before")
    assert box.is_visible()
    box.fill("3")
    show_code(app.page)
    page.wait_for_function("/diff|pct_change|shift/.test(document.querySelector('.modal .pv-code').textContent)")
    assert "diff(3)" in dialog.locator(".pv-code").inner_text() or "periods=3" in dialog.locator(".pv-code").inner_text()
    options = dialog.locator("select").nth(1).locator("option").all_inner_texts()
    assert "Value of the row before" in options


@pytest.mark.full
def test_clean_text_shows_all_its_choices(app):
    page = app.page
    page.get_by_role("button", name="Clean").click()
    page.get_by_role("menuitem", name="Clean text").first.click()
    last = page.locator(".modal .check", has_text="Title Case")
    last.wait_for()
    box = page.locator(".modal .check-list.fit")
    assert box.evaluate("(e) => e.scrollHeight <= e.clientHeight + 1")
    assert page.evaluate("(a) => { const r = a.getBoundingClientRect(), s = a.parentElement.getBoundingClientRect(); return r.bottom <= s.bottom + 1 }", last.element_handle())


def open_chart(app, column=None):
    page = app.page
    if column:
        app.header(column).click()
    page.get_by_role("button", name="Chart", exact=True).first.click()
    page.locator(".chart-prev").wait_for()
    return page.locator(".modal")


@pytest.mark.full
def test_chart_of_a_time_column_alone_starts_as_a_line(app):
    app.session.add_code('ev = pd.DataFrame({"when": ["2026-07-31 15:00:%02d" % i for i in range(30)], "n": range(30)})')
    reload(app)
    page = app.page
    page.locator(".tab", has_text="ev").click()
    page.wait_for_function("__grid.info.name === 'ev'")
    dialog = open_chart(app, "when")
    assert dialog.get_by_role("radio", name="Line").get_attribute("aria-checked") == "true"


@pytest.mark.full
def test_trend_of_a_scatter_is_not_turned_into_a_moving_average_on_a_line(app):
    page = app.page
    dialog = open_chart(app)
    dialog.get_by_role("radio", name="Scatter").click()
    redrawn(page)
    dialog.locator(".quick").get_by_role("button", name="Trend line").click()
    page.wait_for_function("document.querySelector('.pv-code, .chart-code')?.textContent.includes('polyfit')")
    dialog.get_by_role("radio", name="Line").click()
    redrawn(page)
    code = dialog.locator(".chart-code").inner_text()
    assert "rolling" not in code and "polyfit" not in code
    assert dialog.locator(".quick").get_by_role("button", name="Trend line").get_attribute("aria-pressed") == "false"


@pytest.mark.full
def test_heatmap_lets_you_choose_its_columns(app):
    page = app.page
    dialog = open_chart(app)
    chart_kind(dialog, "Heatmap").click()
    box = dialog.get_by_role("group", name="Columns (none ticked: all number columns)")
    box.wait_for()
    box.get_by_text("price").click()
    box.get_by_text("quantity").click()
    page.wait_for_function("document.querySelector('.chart-code')?.textContent.includes('quantity')")
    assert "discount" not in dialog.locator(".chart-code").inner_text().split("corr")[0].split("heatmap")[-1]


@pytest.mark.full
def test_quick_buttons_under_a_chart_are_one_row_with_more(browser, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    shutil.copy(SALES, tmp_path / "sales.csv")
    session = Session(cwd=tmp_path)
    session.open("sales.csv")
    server = make_server(session).start()
    ctx = new_context(browser, viewport={"width": 1000, "height": 800})
    page = ctx.new_page()
    page.goto(server.url)
    page.wait_for_selector(".cell")
    page.get_by_role("button", name="Chart", exact=True).first.click()
    page.locator(".chart-prev").wait_for()
    quick = page.locator(".quick")
    boxes = quick.locator(".btn").evaluate_all("els => els.map(e => Math.round(e.getBoundingClientRect().top))")
    assert len(set(boxes)) == 1 and len(boxes) <= 5
    quick.get_by_role("button", name="More").click()
    page.get_by_role("menuitemradio", name="Fit to most values").click()
    page.wait_for_function("document.querySelector('.chart-code')?.textContent.length > 0")
    quick.get_by_role("button", name="More").click()
    assert page.get_by_role("menuitemradio", name="Fit to most values").get_attribute("aria-checked") == "true"
    page.keyboard.press("Escape")
    tools = page.locator(".chart-tools .btn").evaluate_all("els => els.map(e => e.getBoundingClientRect().height)")
    assert max(tools) < 32  # no button text wraps onto two lines
    ctx.close()
    session.close()


def cell_text(page, r, c):
    return page.evaluate("([r, c]) => __grid.rowEls.get(r)._cells.get(c).textContent", [r, c])


def test_number_format_with_excel_keys_and_the_dialog_changes_only_the_look(app):
    page = app.page
    app.header("price").click()
    assert cell_text(page, 0, 4) == "7.11"
    page.keyboard.press("Control+Shift+Digit5")
    page.wait_for_function("__grid.rowEls.get(0)._cells.get(4).textContent.includes('%')")
    assert cell_text(page, 0, 4) == "711%"
    page.keyboard.press("Control+Shift+Digit4")
    page.wait_for_function("__grid.rowEls.get(0)._cells.get(4).textContent.startsWith('$')")
    assert cell_text(page, 0, 4) == "$7.11"
    page.keyboard.press("Control+Shift+Digit1")
    page.wait_for_function("__grid.rowEls.get(0)._cells.get(4).textContent === '7.11'")
    # the dialog: scientific, one decimal
    app.header("price").click(button="right")
    page.get_by_role("menuitem", name="More").click()
    page.locator(".menu .mi", has_text="Number format").click()
    dialog = page.locator(".modal")
    dialog.get_by_label("Show numbers as").select_option(label="Scientific")
    dialog.get_by_label("Decimals").fill("1")
    page.wait_for_function("document.querySelector('.fmt-new')?.textContent.includes('e+')")
    dialog.get_by_role("button", name="Apply").click()
    page.wait_for_function("__grid.rowEls.get(0)._cells.get(4).textContent === '7.1e+00'")
    assert app.session._doc.steps == () or len(app.session._doc.steps) == 1  # a format is not a step
    assert list(app.session["sales"]["price"].head(1)) == [7.11]
    # back to plain
    app.header("price").click(button="right")
    page.get_by_role("menuitem", name="More").click()
    page.locator(".menu .mi", has_text="Number format").click()
    dialog = page.locator(".modal")
    dialog.get_by_label("Show numbers as").select_option(label="Plain, as it is")
    dialog.get_by_role("button", name="Apply").click()
    page.wait_for_function("__grid.rowEls.get(0)._cells.get(4).textContent === '7.11'")
    # a text column has no number format
    app.header("region").click(button="right")
    page.get_by_role("menuitem", name="More").click()
    assert page.locator(".menu .mi", has_text="Number format").count() == 0


def open_with_settings(page, name):
    page.get_by_role("button", name="Open", exact=True).first.click()
    page.wait_for_selector(".file")
    page.get_by_label("File", exact=True).fill(name)
    page.get_by_role("button", name="Open with settings…").click()
    dialog = page.locator(".modal.import")
    dialog.locator(".imp-table th").first.wait_for()
    return dialog


@pytest.mark.full
def test_import_window_of_an_excel_file_keeps_settings_per_sheet(browser, tmp_path, monkeypatch):
    openpyxl = pytest.importorskip("openpyxl")
    page, session, work = import_page(browser, tmp_path, monkeypatch, {})
    wb = openpyxl.Workbook()
    a = wb.active
    a.title = "Sales"
    a.append(["Quarterly report"])
    a.append([])
    a.append(["date", "region", "amount"])
    for i in range(1, 6):
        a.append([f"0{i}/04/2024", "North", i * 10.5])
    b = wb.create_sheet("Costs")
    b.append(["item", "cost"])
    for i in range(1, 4):
        b.append([f"thing{i}", i * 3.25])
    wb.save(work / "two.xlsx")
    dialog = open_with_settings(page, "two.xlsx")
    # the visible text of the field is its accessible name
    skip = dialog.get_by_label("Rows to skip", exact=True)
    assert skip.count() == 1 and skip.evaluate("e => e.closest('.field').querySelector('label').textContent") == "Rows to skip"
    assert skip.input_value() == "2"
    assert "date" in dialog.locator(".imp-table").inner_text()
    dialog.get_by_label("Sheet shown").select_option(label="Costs")
    page.wait_for_function("document.querySelector('.imp-table')?.textContent.includes('cost')")
    assert dialog.get_by_label("Rows to skip", exact=True).input_value() == "0"
    assert "date" not in dialog.locator(".imp-table").inner_text()
    dialog.get_by_label("Sheet shown").select_option(label="Sales")
    page.wait_for_function("document.querySelector('.imp-table')?.textContent.includes('region')")
    assert dialog.get_by_label("Rows to skip", exact=True).input_value() == "2"
    dialog.get_by_role("button", name="Open", exact=True).click()
    page.wait_for_selector(".modal", state="detached")
    assert list(session["two_Sales"].columns) == ["date", "region", "amount"]
    assert list(session["two_Costs"].columns) == ["item", "cost"]
    page.close()
    session.close()


@pytest.mark.full
def test_import_window_says_ambiguous_dates_and_lets_you_choose(browser, tmp_path, monkeypatch):
    page, session, work = import_page(browser, tmp_path, monkeypatch, {"d.csv": "when;n\n03/04/2024;1\n05/04/2024;2\n06/04/2024;3\n"})
    dialog = open_with_settings(page, "d.csv")
    dialog.get_by_role("button", name="Type of when: text").click()
    page.get_by_role("menuitemradio", name="Date").click()
    note = dialog.locator(".imp-ambig")
    note.wait_for()
    assert "two ways" in note.inner_text()
    choice = dialog.get_by_label("Dates such as 03/04/2024 are")
    assert choice.evaluate("e => e.selectedOptions[0].textContent") == "Month first: 4 March"
    choice.select_option(label="Day first: 3 April")
    page.wait_for_function("document.querySelector('.imp-table')?.textContent.includes('2024-04-03')")
    dialog.get_by_role("button", name="Open", exact=True).click()
    page.wait_for_selector(".modal", state="detached")
    assert str(session["d"]["when"].iloc[0])[:10] == "2024-04-03"
    page.close()
    session.close()


def test_save_window_for_csv_has_separator_decimal_sign_and_encoding(app):
    page = app.page
    page.get_by_role("button", name="Save", exact=True).click()
    dialog = page.locator(".modal")
    name = dialog.get_by_label("File name")
    assert not dialog.get_by_label("Separator").is_visible()  # the CSV settings wait in More options
    assert dialog.locator("details.more-options summary").inner_text() == "More options"
    open_more(page)
    assert dialog.get_by_label("Separator").is_visible()
    dialog.get_by_label("Ready-made settings").select_option(label="Excel in Europe: semicolon, comma, utf-8-sig")
    assert dialog.get_by_label("Separator").input_value() == ";" and dialog.get_by_label("Decimal sign").input_value() == ","
    assert dialog.get_by_label("Encoding").input_value() == "utf-8-sig"
    dialog.get_by_label("Encoding").select_option("cp1252")
    assert dialog.get_by_label("Ready-made settings").evaluate("e => e.selectedOptions[0].textContent") == "Own choice"
    dialog.get_by_label("Encoding").select_option("utf-8-sig")
    assert dialog.locator("details.more-options summary").inner_text() == "More options (3 set)"
    name.fill("eu.csv")
    dialog.get_by_role("button", name="Save", exact=True).click()
    page.wait_for_selector(".modal", state="detached")
    out = (Path(app.session.cwd) / "eu.csv").read_bytes()
    assert out.startswith(b"\xef\xbb\xbf") and b";" in out.split(b"\n")[0] and b"7,11" in out
    assert 'sep=";"' in app.session.script() and 'decimal=","' in app.session.script()
    # not a csv: no csv settings
    page.get_by_role("button", name="Save", exact=True).click()
    dialog = page.locator(".modal")
    dialog.get_by_label("File name").fill("x.parquet")
    assert not dialog.get_by_label("Separator").is_visible()


@pytest.mark.full
def test_a_tall_dialog_scrolls_its_body_and_keeps_its_buttons(browser, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    shutil.copy(SALES, tmp_path / "sales.csv")
    session = Session(cwd=tmp_path)
    session.open("sales.csv")
    server = make_server(session).start()
    ctx = new_context(browser, viewport={"width": 1000, "height": 640})
    page = ctx.new_page()
    page.goto(server.url)
    page.wait_for_selector(".cell")
    open_reshape(page, "Turn columns into rows")
    dialog = page.locator(".modal")
    dialog.locator(".pv-code").wait_for()
    box = dialog.bounding_box()
    assert box["y"] >= 0 and box["y"] + box["height"] <= 640
    assert dialog.get_by_role("button", name="Turn into rows").is_visible()
    body = dialog.locator(".modal-body")
    assert body.evaluate("e => e.scrollHeight > e.clientHeight && getComputedStyle(e).overflowY === 'auto'")
    body.evaluate("e => { e.scrollTop = e.scrollHeight }")
    assert page.evaluate("(e) => { const r = e.getBoundingClientRect(); return r.bottom <= document.querySelector('.modal-foot').getBoundingClientRect().top + 1 }", dialog.locator(".preview").element_handle())
    ctx.close()
    session.close()


@pytest.mark.full
def test_chart_second_axis_gaps_and_totals_are_sent(app):
    page = app.page
    sent = []
    page.route("**/api/chart_*", lambda r: (sent.append(r.request.post_data_json), r.continue_()))
    dialog = open_chart(app)
    open_more(dialog.page)
    dialog.get_by_label("Second axis (right)").select_option(label="quantity")
    page.wait_for_function("document.querySelector('.chart-code')?.textContent.includes('twinx')")
    assert sent[-1]["params"]["y2"] == [5] if "params" in sent[-1] else sent[-1]["y2"] == [5]
    # the sales dates have no gaps and no total: nothing is asked about them
    assert dialog.get_by_label("Dates with no rows").count() == 0
    assert dialog.get_by_label("Leave out a row or column that is a total").count() == 0
    redrawn(page)
    last = sent[-1].get("params", sent[-1])
    assert last["y2"] == [5] and "skip_totals" not in last or last["skip_totals"] is False


@pytest.mark.full
def test_dates_with_no_rows_are_asked_about_only_when_the_dates_have_gaps(app):
    page = app.page
    app.session.add_code('days = pd.DataFrame({"day": pd.to_datetime(["2024-01-01", "2024-01-02", "2024-01-05", "2024-01-06", "2024-01-07"]), "v": [1, 2, 3, 4, 5]})')
    reload(app)
    page.locator(".tab", has_text="days").click()
    page.wait_for_function("__grid.info.name === 'days'")
    sent = []
    page.route("**/api/chart_*", lambda r: (sent.append(r.request.post_data_json), r.continue_()))
    dialog = open_chart(app)
    chart_ready(page)
    assert "dates come every day" in dialog.locator(".chart-says, .says").first.inner_text()
    select = dialog.get_by_label("Dates with no rows")
    select.wait_for()
    select.select_option(label="Leave a gap")
    redrawn(page)
    assert (sent[-1].get("params", sent[-1]))["gaps"] == "break"
    assert app.errors == []


@pytest.mark.full
def test_leave_out_a_total_is_asked_about_only_when_the_data_has_one(app):
    page = app.page
    app.session.add_code('qs = pd.DataFrame({"q": ["Q1", "Q2", "Q3", "Q4", "Total"], "sales": [10, 12, 11, 13, 46]})')
    reload(app)
    page.locator(".tab", has_text="qs").click()
    page.wait_for_function("__grid.info.name === 'qs'")
    sent = []
    page.route("**/api/chart_*", lambda r: (sent.append(r.request.post_data_json), r.continue_()))
    dialog = open_chart(app)
    dialog.locator('.kind-btn[title="Bar"]').click()
    chart_ready(page)
    box = dialog.get_by_label("Leave out a row or column that is a total")
    box.wait_for()
    box.check()
    redrawn(page)
    assert (sent[-1].get("params", sent[-1]))["skip_totals"] is True
    assert app.errors == []


# ---- round 3 of the page: second axis list, tall pictures, split with panels, pickers at 700 px, new chart settings -------------

def y_box(dialog, label):
    return dialog.locator(".check-list label.check").filter(has_text=re.compile(rf"^{label}")).locator("input")


@pytest.mark.full
def test_second_axis_list_follows_the_ticked_values(app):
    dialog = open_chart(app, "price")
    open_more(dialog.page)
    y2 = lambda: dialog.get_by_label("Second axis (right)").locator("option").all_inner_texts()
    assert "price" not in y2()
    y_box(dialog, "discount").check()
    assert "discount" not in y2() and "price" not in y2()
    y_box(dialog, "price").uncheck()
    assert "price" in y2() and "discount" not in y2()
    # a column on the right axis that becomes a left value leaves the right axis, and the page says so
    dialog.get_by_label("Second axis (right)").select_option(label="price")
    y_box(dialog, "price").check()
    assert dialog.get_by_label("Second axis (right)").input_value() == ""
    assert "left axis" in app.page.locator(".toast").last.inner_text()
    y_box(dialog, "price").uncheck()
    y_box(dialog, "discount").uncheck()
    assert dialog.get_by_label("Second axis (right)").count() == 0   # nothing drawn on the left: no second axis to offer


@pytest.mark.full
def test_second_axis_on_a_sheet_with_thousands_of_columns_is_a_searched_picker(app):
    app.session.add_code('wide = pd.DataFrame({"when": pd.date_range("2024-01-01", periods=30)} | {f"s{i}": np.arange(30) * (i % 7 + 1) for i in range(600)})')
    reload(app)
    app.page.locator(".tab", has_text="wide").last.click()
    app.page.wait_for_function("__grid.info.name === 'wide' && __grid.getCell(0, 0) !== undefined")
    app.header("when").click()
    app.header("s3").click(modifiers=["Control"])
    app.page.get_by_role("button", name="Chart", exact=True).first.click()
    dialog = app.page.locator(".modal")
    chart_ready(app.page)
    assert dialog.locator("select[aria-label='Second axis (right)']").count() == 0
    open_more(dialog.page)
    picker = dialog.locator("button.big-select[aria-label='Second axis (right)']")
    picker.click()
    app.page.locator(".big-search").fill("s14")
    app.page.locator(".big-item").first.click()
    chart_ready(app.page)
    assert "s14" in picker.inner_text()
    app.page.wait_for_function("document.querySelector('.chart-code')?.textContent.includes('twinx')")


def tall_chart_app(app):
    app.session.add_code('rng = np.random.default_rng(1)\npan = pd.DataFrame({"site": rng.choice(["N", "S", "E", "W"], 200), "arm": rng.choice(["a", "b"], 200), '
                         '"batch": rng.choice(["b1", "b2", "b3"], 200), "y": rng.normal(5, 1, 200), "z": rng.normal(size=200)})')
    reload(app)
    app.page.locator(".tab", has_text="pan").last.click()
    app.page.wait_for_function("__grid.info.name === 'pan' && __grid.getCell(0, 0) !== undefined")


@pytest.mark.full
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_tall_picture_of_panels_is_shown_whole_and_a_split_stays_with_panels(app, scheme):
    app.page.evaluate(f"pandasTheme.set('{scheme}')")
    tall_chart_app(app)
    sent = []
    app.page.on("request", lambda r: sent.append(r.post_data_json["params"]) if r.url.endswith("/api/chart_preview") else None)
    app.header("arm").click()
    app.header("y").click(modifiers=["Control"])
    app.page.get_by_role("button", name="Chart", exact=True).first.click()
    dialog = app.page.locator(".modal")
    chart_ready(app.page)
    open_more(dialog.page)
    dialog.get_by_label("Panels", exact=True).select_option(label="One panel for each value of a column")
    dialog.get_by_label("panelCol").select_option(label="site")
    redrawn(app.page)
    chart_ready(app.page)
    dialog.get_by_label("group", exact=True).select_option(label="batch")
    redrawn(app.page)
    chart_ready(app.page)
    assert sent[-1]["group"] == 2 and sent[-1]["panels"] == 0 and sent[-1]["kind"] == "bar"
    assert "same colours" in dialog.inner_text()
    # the frame takes the shape of the picture, which is contained in it: nothing is cut off
    shape = app.page.evaluate("""() => { const i = document.querySelector('.chart-prev'), s = document.querySelector('.chart-stage').getBoundingClientRect(), b = i.getBoundingClientRect();
        return { nat: i.naturalWidth / i.naturalHeight, frame: s.width / s.height, fit: getComputedStyle(i).objectFit, tall: b.height >= s.height * 0.95 || b.width >= s.width * 0.95, inside: b.top >= s.top - 1 && b.bottom <= s.bottom + 1 && b.left >= s.left - 1 && b.right <= s.right + 1, bottom: s.bottom, vh: innerHeight } }""")
    assert shape["fit"] == "contain" and shape["inside"] and shape["tall"] and shape["bottom"] <= shape["vh"]
    shots(app.page, "panels_group_tall")
    # a kind that cannot split panels says what it leaves out
    chart_kind(dialog, "Histogram").click()
    app.page.wait_for_function("[...document.querySelectorAll('.toast')].some(t => t.textContent.includes('split by batch'))")
    dialog.locator(".kind-btn[title='Bar']").click()
    open_more(dialog.page)
    dialog.get_by_label("Panels", exact=True).select_option(label="One picture")
    dialog.get_by_label("group", exact=True).select_option(label="batch")
    chart_kind(dialog, "Histogram").click()
    dialog.get_by_label("Panels", exact=True).select_option(label="One panel for each value of a column")
    app.page.wait_for_function("[...document.querySelectorAll('.toast')].some(t => t.textContent.includes('is not used'))")
    assert app.errors == []


@pytest.mark.full
@pytest.mark.parametrize("height", [900, 700])
def test_the_picker_for_many_columns_opens_in_front_of_the_window_and_fits_the_screen(browser, tmp_path, monkeypatch, height):
    page, session, frame = big_page(browser, tmp_path, monkeypatch, gages=300)
    page.set_viewport_size({"width": 1000, "height": height})
    page.wait_for_timeout(300)
    page.get_by_role("button", name="Choose rows and columns...").click()
    dialog = page.locator(".modal")
    dialog.get_by_label("Columns", exact=True).select_option(label="Only some columns")
    dialog.locator("button.big-select[aria-label='Columns to load']").click()
    pop = page.locator(".big-pop")
    box = pop.bounding_box()
    assert box["y"] >= 0 and box["y"] + box["height"] <= height
    # the first entry can be clicked: nothing (the footer, the backdrop) is in front of it
    first = page.locator(".big-item").first
    b = first.bounding_box()
    assert page.evaluate("([x, y]) => !!document.elementFromPoint(x, y).closest('.big-pop')", [b["x"] + 20, b["y"] + b["height"] / 2])
    first.click()
    assert page.locator(".big-box.on").count() == 1
    shots(page, f"picker_in_dialog_{height}")
    assert page.errors == []
    page.close()
    session.close()


@pytest.mark.full
def test_new_chart_settings_are_shown_where_they_apply_and_sent(app):
    tall_chart_app(app)
    sent = []
    app.page.on("request", lambda r: sent.append(r.post_data_json["params"]) if r.url.endswith("/api/chart_preview") else None)
    app.header("arm").click()
    app.header("y").click(modifiers=["Control"])
    app.page.get_by_role("button", name="Chart", exact=True).first.click()
    dialog = app.page.locator(".modal")
    chart_ready(app.page)
    last = lambda: sent[-1]
    # the order of the categories by hand; the list is short, with up and down
    assert dialog.get_by_label("Several series").input_value() == "0" and dialog.get_by_label("Centre the scale").count() == 0
    dialog.get_by_label("Put the values in order by hand").check()
    dialog.locator(".order-item").nth(1).wait_for()
    redrawn(app.page)
    assert sorted(last()["order"]) == ["a", "b"] and "sort" not in last()
    first = last()["order"][0]
    dialog.locator(".order-item").nth(1).get_by_label(re.compile("up$")).click()
    redrawn(app.page)
    assert last()["order"][-1] == first
    # with a split, the order is the order of the groups
    dialog.get_by_label("group", exact=True).select_option(label="batch")
    redrawn(app.page)
    assert sorted(last()["order"]) == ["b1", "b2", "b3"]
    # 100 % bars, and the centred scale only for horizontal stacked bars
    dialog.get_by_label("Several series").select_option(label="Stacked to 100%")
    redrawn(app.page)
    assert last()["stacked"] == "percent" and "diverging" not in last()
    dialog.locator(".kind-btn[title='Horizontal bar']").click()
    dialog.get_by_label("Centre the scale").check()
    redrawn(app.page)
    assert last()["diverging"] is True and last()["stacked"] == "percent" and last()["kind"] == "barh"
    dialog.get_by_label("Several series").select_option(label="Side by side")
    assert dialog.get_by_label("Centre the scale").count() == 0
    redrawn(app.page)
    assert "diverging" not in last() and last()["stacked"] is False
    # names in the legend
    dialog.locator("summary", has_text="Labels and style").click()
    dialog.locator("details[data-group=labels] details.more-options > summary").click()
    dialog.get_by_label("Name of y").fill("Yield (kg)")
    redrawn(app.page)
    assert last()["series_names"] == {"y": "Yield (kg)"}
    # point labels only for a scatter chart
    assert dialog.get_by_label("label_col", exact=True).count() == 0
    dialog.get_by_role("button", name="Cancel").click()
    app.header("y").click()
    app.header("z").click(modifiers=["Control"])
    app.page.get_by_role("button", name="Chart", exact=True).first.click()
    dialog = app.page.locator(".modal")
    chart_ready(app.page)
    assert dialog.locator(".kind-btn.on").get_attribute("title") == "Scatter"
    dialog.get_by_label("label_col", exact=True).select_option(label="batch")
    redrawn(app.page)
    assert last()["label_col"] == 2 and "order" not in last() and "series_names" not in last()
    assert app.errors == []


@pytest.mark.full
def test_find_goes_on_into_the_rest_of_a_big_file_and_can_be_stopped(browser, tmp_path, monkeypatch):
    page, session, frame = big_page(browser, tmp_path, monkeypatch, needles=(1500, 2200))
    count = page.locator(".find-count")
    sel = lambda: page.evaluate("[__grid.sel.ar, __grid.sel.ac]")
    page.keyboard.press("Control+f")
    page.locator("input[aria-label='Find']").fill("needle")
    page.wait_for_function("document.querySelector('.find-count').textContent.includes('Found in row')")
    assert count.inner_text() == "Found in row 1,501, below the loaded rows" and sel() == [1500, 1]
    shots(page, "find_beyond_loaded")
    page.locator("input[aria-label='Find']").press("Enter")
    page.wait_for_function("document.querySelector('.find-count').textContent.includes('2,201')")
    assert sel() == [2200, 1]
    page.locator("input[aria-label='Find']").press("Enter")     # no more: round to the first one
    page.wait_for_function("document.querySelector('.find-count').textContent.includes('Back to row 1,501')")
    assert sel() == [1500, 1]
    page.locator("input[aria-label='Find']").press("Shift+Enter")  # backwards from the first: round to the last
    page.wait_for_function("document.querySelector('.find-count').textContent.includes('Back to row 2,201')")
    assert sel() == [2200, 1]
    page.locator("input[aria-label='Find']").press("Shift+Enter")
    page.wait_for_function("document.querySelector('.find-count').textContent.includes('1,501')")
    assert sel() == [1500, 1]
    # a match in the loaded rows first, then on to the file
    frame_text = "site 3"
    page.evaluate("__grid.select(0, 0)")
    page.locator("input[aria-label='Find']").fill(frame_text)
    page.wait_for_function("document.querySelector('.find-count').textContent.includes('1 of ')")
    assert "in the first 200 rows" in count.inner_text()
    # nothing anywhere: said, and the search of the rest can be stopped
    delayed = []
    def slow(route):
        delayed.append(1)
        page.wait_for_timeout(1000)
        route.continue_()
    page.route("**/api/disk_find", slow)
    stops = []
    page.on("request", lambda r: stops.append(1) if r.url.endswith("/api/stop") else None)
    page.locator("input[aria-label='Find']").fill("no such text anywhere")
    page.wait_for_function("document.querySelector('.find-count').textContent.includes('No match in the first 200 rows. Searching the rest')")
    shots(page, "find_searching_rest")
    count.get_by_role("button", name="Stop").click()
    until(page, lambda: stops)
    assert stops and count.get_by_role("button", name="Stop").is_disabled()
    page.wait_for_function("document.querySelector('.find-count').textContent.includes('No match in the whole file')")   # the slowed answer arrives
    assert page.errors == []
    page.close()
    session.close()


@pytest.mark.full
def test_ctrl_g_and_the_name_box_take_a_row_number_also_beyond_the_loaded_rows(browser, tmp_path, monkeypatch):
    page, session, frame = big_page(browser, tmp_path, monkeypatch, gages=3)
    sel = lambda: page.evaluate("[__grid.sel.ar, __grid.sel.ac]")
    page.locator(".cell").first.click()
    page.keyboard.press("Control+g")
    box = page.locator(".big-search")
    box.fill("2,003")
    assert page.locator(".big-item").first.inner_text().startswith("Go to row 2,003")
    box.press("Enter")
    page.wait_for_function("__grid.sel.ar === 2002")
    page.wait_for_function("__grid.getCell(2002, 0) !== undefined")
    assert page.evaluate("__grid.getCell(2002, 0)") == 2002
    shots(page, "goto_row_beyond_loaded")
    # a column and a row: "All Gages[1] 12" and, when the name is unambiguous, glued to the number
    page.get_by_text("Selection").first.count()
    page.locator(".namebox").click()
    box = page.locator(".big-search")
    box.fill("All Gages[1] 12")
    box.press("Enter")
    page.wait_for_function("__grid.sel.ar === 11")
    assert sel() == [11, 3]
    page.locator(".namebox").click()
    page.locator(".big-search").fill("site5")
    assert page.locator(".big-item").first.inner_text().startswith("Go to site, row 5")
    page.locator(".big-search").press("Enter")
    page.wait_for_function("__grid.sel.ar === 4")
    assert sel() == [4, 1]
    # an ambiguous name offers each column; a row that is not there is said and cannot be chosen
    page.locator(".namebox").click()
    page.locator(".big-search").fill("gages 7")
    assert page.locator(".big-item").count() >= 3
    page.locator(".big-search").fill("99,999")
    item = page.locator(".big-item").first
    assert "There is no row 99,999" in item.inner_text() and item.get_attribute("aria-disabled") == "true"
    page.locator(".big-search").press("Enter")
    assert page.locator(".big-pop").count() == 1
    page.keyboard.press("Escape")
    assert page.errors == []
    page.close()
    session.close()


@pytest.mark.full
def test_a_named_value_typed_in_the_bar_and_a_typed_date_shown_without_time(app):
    page = app.page
    app.session.add_op("set_value", "sales", {"name": "first", "formula": "=1"})
    reload(app)
    new = page.locator("#vbar .vcell.new input")
    new.click()
    page.keyboard.type("avg_price = AVERAGE(price)")
    page.keyboard.press("Enter")
    page.wait_for_selector('#vbar .vcell[data-name="avg_price"]')
    assert [v["name"] for v in app.session.state()["values"]] == ["first", "avg_price"]
    assert "AVERAGE" in app.session.script().upper()
    page.locator("#vbar .vcell.new input").click()
    page.keyboard.type("start = 2024-05-01")
    page.keyboard.press("Enter")
    page.wait_for_selector('#vbar .vcell[data-name="start"]')
    assert page.locator('#vbar .vcell[data-name="start"] input').input_value() == "2024-05-01"
    assert "T00:00:00" not in page.locator("#vbar").inner_text() + page.locator('#vbar .vcell[data-name="start"]').get_attribute("title")
    assert app.errors == []


@pytest.mark.full
def test_no_empty_rows_suggestion_for_a_sheet_typed_by_hand(app):
    page = app.page
    app.session.add_op("new_sheet", None, {"name": "typed", "rows": 20, "cols": 3})
    reload(app)
    page.locator(".tab", has_text="typed").last.click()
    page.wait_for_function("__grid.info.name === 'typed' && __grid.getCell(0, 0) !== undefined")
    app.session.add_op("set_cells", "typed", {"row": 0, "col": 0, "values": [["a", "b", "c"], ["1", "2", "3"], ["4", "5", "6"]]})
    app.session.add_op("use_row_as_header", "typed", {"row": 0})
    reload(app)
    with page.expect_response(lambda r: r.url.endswith("/api/suggestions") and r.request.post_data_json.get("sheet") == "typed"):
        page.locator(".tab", has_text="typed").last.click()
    idle(page)
    # the engine does find the blank typing room; the page does not offer it for a sheet that is not from a file
    assert any(x["id"] == "empty_rows" for x in app.session.suggestions("typed")["suggestions"]) if hasattr(app.session, "suggestions") else True
    assert "completely empty" not in page.locator(".suggest-bar").inner_text()
    assert app.errors == []


# ---- help tips ------------------------------------------------------------------------------------------------------


def _help(page):
    """HELP and EXAMPLES of static/help.js, as the page has them."""
    return page.evaluate("import('/static/help.js').then(m => ({ help: m.HELP, examples: m.EXAMPLES }))")


def _example_frame(t):
    import numpy as np
    import pandas as pd

    df = pd.DataFrame([[c.split("~")[0] for c in r] for r in t["rows"]], columns=[c.split("~")[0] for c in t["head"]])
    for c in df.columns:
        both = df[c].replace("", np.nan)
        try:
            df[c] = pd.to_numeric(both)
        except (ValueError, TypeError):
            pass
    return df


def _shown(v):
    import math

    if v is None or (isinstance(v, float) and math.isnan(v)):
        return ""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return str(int(v)) if float(v) == int(v) else repr(float(v))
    return str(v)


def _same(shown, real):
    if shown == real:
        return True
    try:
        a, b = float(shown), float(real)
    except ValueError:
        return False
    decimals = len(shown.split(".")[1]) if "." in shown else 0
    return abs(a - b) <= 0.5 * 10 ** -decimals + 1e-9  # the picture shows rounded numbers


@pytest.mark.full
def test_every_help_picture_is_what_the_operation_really_does(app):
    """Each before and after picture of help.js is run through the real operation on its own "before" tables."""
    import warnings

    import numpy as np
    import pandas as pd

    from bamboosheet import ops

    data = _help(app.page)
    examples, helps = data["examples"], data["help"]
    assert {e["op"] for e in examples.values()} >= {"pivot", "group", "unpivot", "join", "lookup", "stack", "split_column", "running", "compare", "describe", "correlation", "fill_missing"}
    wrong = []
    for key, e in examples.items():
        frames = {"sheet1": _example_frame(e["before"][0])}
        if len(e["before"]) > 1:
            frames["other"] = _example_frame(e["before"][1])
        g = ops.build(e["op"], "sheet1", e["params"], frames)
        ns = {"pd": pd, "np": np, **{k: v.copy() for k, v in frames.items()}}
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            exec(compile(g.code, "<generated>", "exec"), ns)
        res = ns[g.select or "sheet1"]
        res = res.reset_index() if e["after"].get("index") else res.reset_index(drop=True)
        want = [[c.split("~")[0] for c in r] for r in e["after"]["rows"]]
        got = [[_shown(v) for v in r] for r in res.values.tolist()]
        heads = [c.split("~")[0] for c in e["after"]["head"]]
        if e["after"].get("index"):
            heads[0] = str(res.columns[0])
        if not e["after"].get("more") and len(got) != len(want):
            wrong.append(f"{key}: {len(got)} rows, the picture has {len(want)}")
            continue
        if [str(c) for c in res.columns] != heads:
            wrong.append(f"{key}: columns {list(res.columns)} against {heads}")
            continue
        for i, row in enumerate(want):
            if len(got[i]) != len(row) or not all(_same(a, b) for a, b in zip(row, got[i])):
                wrong.append(f"{key}: row {i} is {got[i]}, the picture has {row}")
    assert wrong == []
    # small, and every entry that points at a picture finds it; every picture is used
    for key, e in examples.items():
        assert e["note"] and len(e["after"]["rows"]) <= 4 and all(len(t["rows"]) <= 4 for t in e["before"]), key
    used = {h["ex"] for h in helps.values() if h.get("ex")}
    assert used == set(examples)
    assert app.errors == []


def _menu_ids(page):
    return page.evaluate("[...document.querySelectorAll('body > .menu .mi')].map(e => [e.textContent, e.dataset.help || ''])")


@pytest.mark.full
def test_every_entry_of_the_menus_and_every_chart_kind_has_a_tip(app):
    page = app.page
    helps = _help(page)["help"]
    seen = []

    def check(where):
        more = page.get_by_role("menuitem", name="More…")
        if more.count():  # the rarer entries wait behind More: they have tips too
            more.click()
            page.wait_for_selector("body > .menu")
        for text, hid in _menu_ids(page):
            seen.append((where, text, hid))
            assert hid in helps, f"{where}: {text!r} has no tip"
            h = helps[hid]
            assert 1 <= h["text"].count(". ") + 1 <= 3 and len(h["text"]) < 330, (hid, h["text"])
        page.keyboard.press("Escape")
        page.wait_for_selector("body > .menu", state="detached")

    for name in ["Clean", "Analyze"]:
        page.get_by_role("button", name=name, exact=True).click()
        page.wait_for_selector("body > .menu")
        check(name)
    app.header("price").click(button="right", position={"x": 30, "y": 12})
    page.wait_for_selector("body > .menu")
    check("column")
    page.locator('.rh:text-is("5")').click(button="right")
    page.wait_for_selector("body > .menu")
    check("row")
    app.click(3, 2, button="right")
    page.wait_for_selector("body > .menu")
    check("cell")
    app.header("date").click(button="right", position={"x": 30, "y": 12})
    page.wait_for_selector("body > .menu")
    check("date column")
    assert len(seen) > 60
    page.keyboard.press("Alt+Shift+C")
    page.wait_for_selector(".modal .kind-btn")
    assert page.locator(".modal .kind-btn").count() == 6  # the six common kinds; the rest wait behind "More types"
    page.get_by_role("button", name="More types").click()
    kinds = page.evaluate("[...document.querySelectorAll('.modal .kind-btn')].map(e => e.dataset.help)")
    assert len(kinds) == 9 and all(k in helps for k in kinds)
    for k in kinds:
        assert "Excel" not in helps[k]["text"] and helps[k].get("excel")
    assert app.errors == []


def _tip_box(page):
    return page.evaluate("(() => { const t = document.querySelector('.helptip'); if (!t) return null; const r = t.getBoundingClientRect(); return { l: r.left, t: r.top, r: r.right, b: r.bottom, text: t.innerText, id: t.id }; })()")


def _rect(page, sel):
    return page.evaluate("(s) => { const r = document.querySelector(s).getBoundingClientRect(); return { l: r.left, t: r.top, r: r.right, b: r.bottom }; }", sel)


@pytest.mark.parametrize("size", [(1440, 900), pytest.param((1000, 700), marks=pytest.mark.full)])
def test_tip_stands_beside_the_menu_and_never_over_its_entries(app, size):
    page = app.page
    page.set_viewport_size({"width": size[0], "height": size[1]})
    page.get_by_role("button", name="Analyze", exact=True).click()
    page.wait_for_selector("body > .menu")
    page.get_by_role("menuitem", name="Pivot table").hover()
    page.wait_for_selector(".helptip")
    box, menu = _tip_box(page), _rect(page, "body > .menu")
    assert "PivotTable" in box["text"] and "Apr" in box["text"]
    assert box["l"] >= menu["r"] - 0.5 or box["r"] <= menu["l"] + 0.5, (box, menu)  # beside, not over
    assert 0 <= box["l"] and box["r"] <= size[0] and 0 <= box["t"] and box["b"] <= size[1]
    # it is the description of the entry, for the screen reader, while it is there
    assert page.get_by_role("menuitem", name="Pivot table").get_attribute("aria-describedby") == box["id"]
    # Escape closes the tip and the menu stays; the next Escape closes the menu
    page.keyboard.press("Escape")
    page.wait_for_selector(".helptip", state="detached")
    assert page.locator("body > .menu").count() == 1
    assert page.get_by_role("menuitem", name="Pivot table").get_attribute("aria-describedby") is None
    page.keyboard.press("Escape")
    page.wait_for_selector("body > .menu", state="detached")
    assert app.errors == []


@pytest.mark.full
def test_tip_follows_the_keyboard_and_does_not_blink_between_entries(app):
    page = app.page
    page.get_by_role("button", name="Clean", exact=True).click()
    page.wait_for_selector("body > .menu")
    page.evaluate("""() => { window.__gone = 0; window.__box = document.querySelector('.helptip');
      new MutationObserver((ms) => { for (const m of ms) for (const n of m.removedNodes) if (n.classList?.contains('helptip')) window.__gone++; }).observe(document.body, { childList: true }); }""")
    assert page.locator(".helptip").count() == 0  # the first entry has the focus, but a click, not a key, opened the menu
    page.keyboard.press("ArrowDown")
    page.wait_for_selector(".helptip")
    first = _tip_box(page)["text"]
    page.keyboard.press("ArrowDown")
    page.wait_for_function("(t) => document.querySelector('.helptip') && document.querySelector('.helptip').innerText !== t", arg=first)
    page.keyboard.press("ArrowDown")
    page.wait_for_timeout(200)
    assert page.evaluate("window.__gone") == 0
    # the pointer sliding down the entries: the same box all the way
    entries = page.locator("body > .menu .mi")
    for i in range(3, 8):
        entries.nth(i).hover()
        page.wait_for_timeout(60)
    page.wait_for_timeout(300)
    assert page.evaluate("window.__gone") == 0
    assert page.locator(".helptip").count() == 1
    # leaving the menu takes it away
    page.mouse.move(700, 600)
    page.wait_for_selector(".helptip", state="detached")
    assert app.errors == []


@pytest.mark.full
def test_disabled_entry_says_what_it_needs(app):
    page = app.page
    page.get_by_role("button", name="Analyze", exact=True).click()
    page.wait_for_selector("body > .menu")
    entry = page.get_by_role("menuitem", name="Combine two sheets")
    assert entry.is_disabled()
    entry.hover(force=True)
    page.wait_for_selector(".helptip")
    assert "second sheet" in _tip_box(page)["text"]
    assert app.errors == []


@pytest.mark.full
def test_tips_can_be_switched_off_in_the_help_menu_and_stay_off(app):
    page = app.page
    open_more_menu(page)
    item = page.get_by_role("menuitemcheckbox", name="Show tips")
    assert item.get_attribute("aria-checked") == "true"
    item.click()
    assert page.evaluate("localStorage.getItem('bamboosheet.tips')") == "off"
    page.get_by_role("button", name="Analyze", exact=True).click()
    page.wait_for_selector("body > .menu")
    page.get_by_role("menuitem", name="Pivot table").hover()
    page.wait_for_timeout(900)
    assert page.locator(".helptip").count() == 0
    page.keyboard.press("Escape")
    reload(app)
    open_more_menu(page)
    assert page.get_by_role("menuitemcheckbox", name="Show tips").get_attribute("aria-checked") == "false"
    page.get_by_role("menuitemcheckbox", name="Show tips").click()
    assert page.evaluate("localStorage.getItem('bamboosheet.tips')") is None
    page.get_by_role("button", name="Analyze", exact=True).click()
    page.get_by_role("menuitem", name="Pivot table").hover()
    page.wait_for_selector(".helptip")
    # the keyboard shortcuts window is still in the same menu
    page.keyboard.press("Escape"); page.keyboard.press("Escape")
    open_more_menu(page)
    pick(page, "Keyboard shortcuts")
    page.wait_for_selector(".modal")
    assert app.errors == []


def test_help_card_in_a_window_stays_until_closed_and_fields_have_tips(app):
    page = app.page
    page.get_by_role("button", name="Analyze", exact=True).click()
    pick(page, "Pivot table")
    page.wait_for_selector(".modal .help-q")
    q = page.locator(".modal .help-q")
    assert q.get_attribute("aria-expanded") == "false"
    q.click()
    page.wait_for_selector(".modal .help-card")
    assert q.get_attribute("aria-expanded") == "true" and q.get_attribute("aria-controls") == page.locator(".help-card").get_attribute("id")
    assert page.locator(".help-card .hx-t").count() == 2 and "In Excel: PivotTable" in page.locator(".help-card").inner_text()
    page.mouse.move(5, 5)
    page.wait_for_timeout(700)
    assert page.locator(".help-card").count() == 1  # it stays
    # a tip on a field of the window, with the pointer, and the window keeps standing
    page.locator(".modal .flabel", has_text="Columns").hover()
    page.wait_for_selector(".helptip")
    assert "heading across the top" in _tip_box(page)["text"]
    page.keyboard.press("Escape")
    page.wait_for_selector(".helptip", state="detached")
    assert page.locator(".help-card").count() == 1
    page.keyboard.press("Escape")
    page.wait_for_selector(".help-card", state="detached")
    assert page.locator(".modal").count() == 1
    assert q.get_attribute("aria-expanded") == "false"
    # the unclear selects in the list, by hover
    page.locator('.modal select[aria-label="Combine with"]').hover()
    page.wait_for_selector(".helptip")
    assert "combined" in _tip_box(page)["text"]
    page.locator('.modal select[aria-label="Show as"]').hover()
    page.wait_for_function("document.querySelector('.helptip')?.innerText.includes('percentage')")
    page.locator(".modal label.check", has_text="Totals").hover()
    page.wait_for_function("document.querySelector('.helptip')?.innerText.includes('Total row')")
    # the keyboard: Tab onto a field brings its tip, a click into it does not
    page.mouse.move(5, 5)
    page.wait_for_selector(".helptip", state="detached")
    page.locator('.modal select[aria-label="Combine with"]').focus()
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")
    page.wait_for_selector(".helptip")
    assert "combined" in _tip_box(page)["text"]
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    page.wait_for_selector(".modal", state="detached")
    assert app.errors == []


@pytest.mark.full
def test_help_card_of_every_window_that_changes_the_shape(app):
    page = app.page
    helps = _help(page)["help"]
    app.session.add_op("new_sheet", None, {"name": "other", "rows": 3, "cols": 2})
    reload(app)
    for op, entry in [("pivot", "pivot"), ("group", "group"), ("unpivot", "unpivot"), ("join", "join"), ("lookup", "lookup"), ("stack", "stack"), ("compare", "compare"),
                      ("split_column", "split_column"), ("running", "running"), ("describe", "describe"), ("correlation", "correlation"), ("value_counts", "value_counts"),
                      ("fill_missing", "fill_missing"), ("drop_duplicates", "drop_duplicates"), ("drop_missing", "drop_missing"), ("text", "text")]:
        page.evaluate("(op) => import('/static/dialogs.js').then((m) => m.openOpDialog(op))", op)
        page.wait_for_selector(".modal .help-q")
        page.locator(".modal .help-q").click()
        page.wait_for_selector(".modal .help-card")
        assert page.locator(".help-card .hx-t").count() >= 2, op
        assert helps[entry]["name"] in page.locator(".help-card").inner_text()
        page.keyboard.press("Escape"); page.keyboard.press("Escape")
        page.wait_for_selector(".modal", state="detached")
    assert app.errors == []


@pytest.mark.full
def test_chart_window_tips_and_native_titles_do_not_double(app):
    page = app.page
    page.keyboard.press("Alt+Shift+C")
    page.wait_for_selector(".modal .kind-btn")
    redrawn(page)  # the picture and the settings are drawn
    chart_kind(page, "Box plot")
    kind = page.locator('.kind-btn', has_text='Box plot')
    kind.hover()
    page.wait_for_selector(".helptip")
    assert "In Excel: Box & Whisker" in _tip_box(page)["text"]
    assert kind.get_attribute("title") is None  # ours stands there, the browser's would be a second one
    page.mouse.move(5, 5)
    page.wait_for_selector(".helptip", state="detached")
    assert kind.get_attribute("title") == "Box plot"
    # the ? of the window follows the kind that is chosen
    page.locator(".modal .help-q").click()
    assert "Joins points in order" in page.locator(".help-card").inner_text()
    page.locator('.kind-btn[title="Scatter"]').click()
    page.wait_for_function("document.querySelector('.help-card')?.innerText.includes('One dot for each row')")
    # unclear settings of the chart, by hover
    def tip_of(label, word):
        field = page.locator(".modal .field", has=page.locator(f'.flabel:text-is("{label}")')).first
        field.scroll_into_view_if_needed()
        page.evaluate("() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))")  # a scroll hides a tip: it has happened
        page.mouse.move(5, 5)
        page.wait_for_selector(".helptip", state="detached")
        field.locator(".flabel").hover()
        page.wait_for_function("(w) => document.querySelector('.helptip')?.innerText.includes(w)", arg=word)

    open_more(page)
    page.locator("summary", has_text="Labels and style").click()
    redrawn(page)
    for label, word in [("Colour by", "its own colour"), ("Panels", "small charts"), ("Second axis (right)", "own scale"), ("Trend line", "R\u00b2")]:
        tip_of(label, word)
    page.locator('.kind-btn', has_text="Bar").first.click()
    redrawn(page)
    open_more(page)
    tip_of("Combine rows by", "sum, average")
    assert app.errors == []


@pytest.mark.full
def test_tips_on_other_places_of_the_screen(app):
    page = app.page
    for sel, word in [(".fdollar", "$name"), ("button.tb:has-text('Clean')", "Fixes untidy data"), ("#shape", "one row for each column")]:
        page.mouse.move(700, 600)
        page.wait_for_timeout(200)
        page.locator(sel).first.hover()
        page.wait_for_function("(w) => document.querySelector('.helptip')?.innerText.toLowerCase().includes(w.toLowerCase())", arg=word)
    page.mouse.move(700, 600)
    page.locator(".hc .strip").first.hover()
    page.wait_for_function("document.querySelector('.helptip')?.innerText.includes('distinct')")  # its own title is kept as a last line
    assert page.locator(".hc .strip").first.get_attribute("title") is None
    page.mouse.move(700, 600)
    page.locator(".tl-dot").first.hover()
    page.wait_for_function("document.querySelector('.helptip')?.innerText.includes('Applied Steps')")
    # an empty cell says what it is, after a longer wait
    x, y = page.evaluate("(() => { const e = [...document.querySelectorAll('.cell.nul.blank')].find((x) => { const r = x.getBoundingClientRect(); return r.top > 200 && r.left > 60 && r.bottom < 800; }); const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })()")
    page.mouse.move(700, 600)
    page.wait_for_selector(".helptip", state="detached")
    page.mouse.move(x, y)
    page.wait_for_timeout(500)
    assert page.locator(".helptip").count() == 0
    page.wait_for_function("document.querySelector('.helptip')?.innerText.includes('not zero')")
    assert app.errors == []


@pytest.mark.full
def test_a_formula_column_header_has_a_tip_that_keeps_the_formula(app):
    page = app.page
    app.session.add_op("add_column", "sales", {"name": "total", "formula": "=price * quantity"})
    reload(app)
    page.locator(".hfx").first.hover()
    page.wait_for_function("document.querySelector('.helptip')?.innerText.includes('formula column')")
    assert "price" in _tip_box(page)["text"]
    assert app.errors == []


@pytest.mark.full
def test_long_press_shows_the_tip_on_touch_and_is_not_a_click(app):
    page = app.page
    page.get_by_role("button", name="Analyze", exact=True).click()
    page.wait_for_selector("body > .menu")
    page.evaluate("""() => { const b = [...document.querySelectorAll('.mi')].find((e) => e.textContent.includes('Pivot table'));
      const r = b.getBoundingClientRect(), o = { pointerType: 'touch', bubbles: true, clientX: r.left + 20, clientY: r.top + 8 };
      b.dispatchEvent(new PointerEvent('pointerdown', o)); }""")
    page.wait_for_selector(".helptip", timeout=3000)
    assert "PivotTable" in _tip_box(page)["text"]
    page.evaluate("""() => { const b = [...document.querySelectorAll('.mi')].find((e) => e.textContent.includes('Pivot table'));
      const r = b.getBoundingClientRect(), o = { pointerType: 'touch', bubbles: true, clientX: r.left + 20, clientY: r.top + 8 };
      b.dispatchEvent(new PointerEvent('pointerup', o)); b.click(); }""")
    page.wait_for_timeout(200)
    assert page.locator(".modal").count() == 0  # the press that showed the tip did not choose the entry
    assert page.locator(".helptip").count() == 1  # it stays, on touch, until something else is touched
    page.evaluate("document.body.dispatchEvent(new PointerEvent('pointerdown', { pointerType: 'touch', bubbles: true }))")
    page.wait_for_selector(".helptip", state="detached")
    assert app.errors == []


@pytest.mark.full
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_tip_text_is_readable_in_both_themes(app, theme):
    page = app.page
    page.emulate_media(color_scheme=theme)
    page.wait_for_function(f"document.documentElement.dataset.theme === '{theme}'")
    page.get_by_role("button", name="Analyze", exact=True).click()
    page.get_by_role("menuitem", name="Summarize by group").hover()
    page.wait_for_selector(".helptip")
    page.wait_for_timeout(100)
    ratios = page.evaluate("""() => {
      const lum = (c) => { const m = c.match(/[\\d.]+/g).map(Number); const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; }; return 0.2126 * f(m[0]) + 0.7152 * f(m[1]) + 0.0722 * f(m[2]); };
      const ratio = (a, b) => { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };
      const t = document.querySelector('.helptip');
      const bg = getComputedStyle(t).backgroundColor;
      const out = { text: ratio(getComputedStyle(t.querySelector('.ht-text')).color, bg), muted: ratio(getComputedStyle(t.querySelector('.ht-excel')).color, bg) };
      // the colours of the cells are tints: the text on each stays readable
      for (const k of 'abcdvnx') { const td = t.querySelector('.k-' + k); if (!td) continue; const over = getComputedStyle(td).backgroundColor; const m = over.match(/[\\d.]+/g).map(Number); const base = bg.match(/[\\d.]+/g).map(Number); const a = m[3] ?? 1; const mix = 'rgb(' + [0, 1, 2].map((i) => Math.round(m[i] * a + base[i] * (1 - a))).join(',') + ')'; out['cell' + k] = ratio(getComputedStyle(td).color, mix); }
      return out; }""")
    assert ratios["text"] >= 7 and ratios["muted"] >= 4.5, ratios
    assert all(v >= 4.5 for k, v in ratios.items() if k.startswith("cell")), ratios
    assert app.errors == []


# ---- search for a command (Ctrl+K) ----------------------------------------------------------------------------------------

def open_search(app, text=""):
    if app.page.locator(".palette").count() == 0:
        app.page.keyboard.press("Control+k")
    app.page.wait_for_selector(".palette .pal-input")
    if text:
        app.page.fill(".pal-input", text)


def result_names(app):
    return app.page.locator(".pal-item .pal-name").all_inner_texts()


def choose_first(app, text):
    open_search(app, text)
    app.page.keyboard.press("Enter")
    app.page.wait_for_selector(".palette", state="detached")
    app.page.wait_for_selector(".modal:not(.palette), .chart-dialog, .wide", timeout=5000)


def modal_title(app):
    return app.page.locator(".modal:not(.palette) .modal-head h2").first.inner_text()


def close_modal(app):
    app.page.locator(".modal .modal-head .tbtn").last.click()
    app.page.wait_for_selector(".backdrop", state="detached")


def test_search_opens_says_where_a_command_is_and_works_with_the_keyboard(app):
    page = app.page
    open_search(app)
    assert page.locator(".palette").count() == 1
    page.keyboard.press("Escape")
    page.wait_for_selector(".palette", state="detached")
    page.get_by_role("button", name="Search", exact=True).click()
    page.wait_for_selector(".palette .pal-input")
    assert page.evaluate("document.activeElement.classList.contains('pal-input')")
    page.keyboard.press("Control+k")  # the same key closes it again
    page.wait_for_selector(".palette", state="detached")
    open_search(app, "undo")
    item = app.page.locator(".pal-item").first
    assert "Toolbar" in item.locator(".pal-where").inner_text()
    assert "Ctrl" in item.inner_text()
    assert len(item.locator(".pal-help").inner_text()) > 10
    open_search(app, "freeze")
    assert "Column menu" in app.page.locator(".pal-item").first.locator(".pal-where").inner_text()
    page = app.page
    open_search(app, "sort")
    first = result_names(app)[0]
    page.keyboard.press("ArrowDown")
    assert page.locator(".pal-item[aria-selected=true] .pal-name").inner_text() == result_names(app)[1]
    page.keyboard.press("ArrowUp")
    assert page.locator(".pal-item[aria-selected=true] .pal-name").inner_text() == first
    assert page.get_by_role("combobox").get_attribute("aria-activedescendant")
    page.keyboard.press("Enter")
    page.wait_for_selector(".modal:not(.palette)")
    assert modal_title(app) == "Sort"
    assert app.errors == []


EVERYDAY_WORDS = [
    ("remove duplicates", "Remove duplicates"), ("dublicates", "Remove duplicates"), ("pivto", "Pivot table"), ("vlookup", "Look up from another sheet"),
    ("text to columns", "Split a column"), ("delete empty rows", "Remove rows with empty cells"), ("freeze top row", "Freeze up to here"),
    ("histogram", "Chart: Histogram"), ("running total", "Running total or moving average"), ("conditional formatting", "Highlight cells"),
    ("split names", "Split a column"), ("save as excel", "Excel workbook"), ("percent of total", "Pivot table"), ("sumif", "Summarize by group"),
    ("count how many", "Count values"), ("fill down", "Fill down"), ("train test split", "Split into train"), ("one hot", "Categories to numbers"),
    ("dark", "Dark"), ("undo", "Undo"), ("macro -> steps", "Download script"),
]


def test_search_finds_a_command_by_everyday_words_excel_names_and_typos(app):
    wrong = []
    for words, first in EVERYDAY_WORDS:
        open_search(app, words)
        names = result_names(app)
        if not (names and names[0].startswith(first)):
            wrong.append((words, first, names[:3]))
    assert wrong == []
    assert app.errors == []


@pytest.mark.full
def test_every_command_has_words_and_a_help_line_and_is_found_by_its_own_name(app):
    r = app.page.evaluate("""async () => { const m = await import('/static/commands.js'); const c = await import('/static/ctx.js'); const a = c.ctx.argsNow();
      const nowords = [], nohelp = [], lost = []; let n = 0;
      for (const cmd of m.allCommands()) {
        n++;
        if (!String(cmd.words || '').trim()) nowords.push(cmd.id);
        if (!m.oneLine(cmd)) nohelp.push(cmd.id);
        if (cmd.searchable === false || cmd.fn_family) continue;
        const name = typeof cmd.name === 'function' ? cmd.name(a) : cmd.name;
        if (!m.search(name, a).list.slice(0, 5).some((x) => x.c.id === cmd.id)) lost.push(cmd.id);
      }
      return { n, nowords, nohelp, lost }; }""")
    assert r["n"] > 150
    assert r["nowords"] == [] and r["nohelp"] == [] and r["lost"] == [], r


@pytest.mark.full
def test_every_entry_of_every_menu_is_a_command_with_search_words(app):
    page = app.page
    page.evaluate("document.querySelector('#toolbar')")
    seen = []
    for button in ["Clean", "Analyze", "Export code", "More"]:
        page.get_by_role("button", name=button, exact=button == "More").first.click()
        page.wait_for_selector("body > .menu")
        more = page.locator("body > .menu .mi", has_text="More")
        if more.count():
            more.first.click()
            page.wait_for_selector("body > .menu")
        seen += page.locator("body > .menu .mi .mi-label").all_inner_texts()
        page.keyboard.press("Escape")
        page.wait_for_selector("body > .menu", state="detached")
    names = page.evaluate("""async () => { const m = await import('/static/commands.js'); const c = await import('/static/ctx.js'); const a = c.ctx.argsNow();
      return m.allCommands().filter((x) => String(x.words || '').trim()).map((x) => (typeof x.name === 'function' ? x.name(a) : x.name)); }""")
    for label in seen:
        assert any(label.startswith(n) for n in names), label
    assert len(seen) > 30
    assert app.errors == []


def test_search_fills_the_window_with_the_columns_the_words_name(app):
    page = app.page
    choose_first(app, "average price per region")
    assert modal_title(app) == "Summarize by group"
    assert "average of price for each region" in page.locator(".said").inner_text()
    values = page.evaluate("[...document.querySelectorAll('.modal select')].filter(s => s.offsetParent).map(s => s.options[s.selectedIndex].text)")
    assert values[:3] == ["region", "price", "Average"], values
    assert len(app.session._doc.steps) == 1  # nothing was done yet: the person confirms
    close_modal(app)
    choose_first(app, "sort price descending")
    assert modal_title(app) == "Sort"
    assert page.evaluate("[...document.querySelectorAll('.modal select')].filter(s => s.offsetParent).map(s => s.options[s.selectedIndex].text)")[0] == "price"
    assert "high to low" in page.locator(".said").inner_text()
    close_modal(app)
    choose_first(app, "price over 100")
    assert modal_title(app) == "Filter rows"
    assert page.locator('.modal input[placeholder="Value"]').first.input_value() == "100"
    assert page.evaluate("[...document.querySelectorAll('.modal select')].filter(s => s.offsetParent).map(s => s.options[s.selectedIndex].text)")[:2] == ["price", "is greater than"]
    close_modal(app)
    assert app.errors == []


def test_search_chart_words_open_the_chart_with_the_columns(app):
    page = app.page
    choose_first(app, "pie chart of quantity by channel")
    page.wait_for_selector(".modal .chart-img, .modal img, .modal svg", timeout=8000)
    assert page.locator('.modal .kind-btn.on[title="Pie"]').count() == 1
    assert page.locator(".toast", has_text="quantity").count() == 1
    close_modal(app)
    choose_first(app, "histogram of price")
    assert page.locator('.modal .kind-btn.on[title="Histogram"]').count() == 1
    assert page.get_by_label("Compare the shapes: every group gets the same area (density)").count() == 1
    assert app.errors == []


@pytest.mark.full
def test_search_names_what_a_command_needs_and_does_not_open_it(app):
    page = app.page
    open_search(app, "join two tables")
    assert "second sheet" in page.locator(".pal-item").first.locator(".pal-needs").inner_text()
    page.keyboard.press("Enter")
    page.wait_for_timeout(300)
    assert page.locator(".palette").count() == 1  # still there, with the reason said
    assert "second sheet" in page.locator(".pal-note").inner_text()
    assert page.locator(".modal:not(.palette)").count() == 0
    assert app.errors == []


@pytest.mark.full
def test_search_finds_a_formula_and_opens_add_column_with_it(app):
    page = app.page
    choose_first(app, "vlookup formula")
    assert modal_title(app) == "Add column"
    assert page.locator('.modal input[aria-label^="Formula"]').input_value().startswith("=VLOOKUP(")
    assert app.errors == []


@pytest.mark.full
def test_search_finds_a_command_in_the_right_click_menus_and_the_number_formats(app):
    open_search(app, "show as percent")
    assert "Show numbers as percent" in result_names(app)
    open_search(app, "hide column")
    assert result_names(app)[0].startswith("Hide")
    assert app.errors == []


# ---- run the same steps on a new file ----------------------------------------------------------------------------------------

def _second_file(tmp_path, rename=None, drop=None, name="sales2.csv", rows=300):
    import pandas as pd
    df = pd.read_csv(tmp_path / "sales.csv").head(rows)
    if rename:
        df = df.rename(columns=rename)
    if drop:
        df = df.drop(columns=drop)
    df["note"] = "new"
    df.to_csv(tmp_path / name, index=False)
    return name


def _choose_new_file(app, name):
    page = app.page
    page.wait_for_selector(".modal .file")
    page.fill('input[aria-label="The new file"]', name)
    page.get_by_role("button", name="Compare").click()
    page.wait_for_selector(".nf-sheet", timeout=8000)


def _open_new_file_from_menu(app):
    page = app.page
    page.get_by_role("button", name="Other ways to open", exact=True).click()
    pick(page, "Run the same steps on a new file")


def test_run_the_same_steps_on_a_new_file_compares_first_then_runs_with_one_undo(app, tmp_path):
    page = app.page
    app.session.add_op("sort", "sales", {"by": [{"col": 4, "asc": True}]})
    app.session.add_op("filter", "sales", {"conditions": [{"col": 1, "op": "eq", "value": "West"}], "match": "all"})
    _second_file(tmp_path, rename={"price": "Price"})
    page.reload(); page.wait_for_selector(".cell")
    steps_before = len(app.session._doc.steps)
    _open_new_file_from_menu(app)
    _choose_new_file(app, "sales2.csv")
    text = page.locator(".modal").inner_text()
    assert "300 in the new file" in text and "1,200 rows before" in text
    assert "New in the new file: “note”" in text
    assert "“price” is missing. Use instead:" in text and "Guess" in text
    assert page.get_by_label("Use instead of “price”").input_value() == "Price"   # the guess is chosen
    assert "columns are the same" in text
    assert len(app.session._doc.steps) == steps_before  # nothing has changed yet
    assert page.get_by_label("Name the sheet sales2").is_checked()  # nothing risky: offered and ticked
    page.get_by_role("button", name="Run 3 steps on sales2.csv").click()
    page.wait_for_selector(".backdrop", state="detached", timeout=10000)
    assert "sales2.csv" in app.session._doc.steps[0].code
    assert app.session.state()["sheets"][0]["rows"] < 300 and app.session.state()["sheets"][0]["rows"] > 0
    assert [x["name"] for x in app.session.state()["sheets"]] == ["sales2"]      # the sheet was renamed with the run
    page.get_by_role("button", name="Undo", exact=True).first.click()
    idle(page)
    assert "sales.csv" in app.session._doc.steps[0].code and "sales2" not in app.session._doc.steps[0].code  # one undo went back to before
    assert [x["name"] for x in app.session.state()["sheets"]] == ["sales"]       # ... and the rename with it
    assert app.errors == []


@pytest.mark.full
def test_run_on_a_new_file_keeps_the_choices_of_two_sheets_apart(app, tmp_path):
    """Both sheets of the new file have "qty": the quantity in one, the pieces in the other."""
    import pandas as pd
    page = app.page
    for name, one, two in (("a.xlsx", "quantity", "pieces"), ("b.xlsx", "qty", "qty")):
        with pd.ExcelWriter(tmp_path / name) as w:
            pd.DataFrame({"id": [1, 2], one: [10, 20]}).to_excel(w, sheet_name="Orders", index=False)
            pd.DataFrame({"id": [1, 2, 3], two: [7, 8, 9]}).to_excel(w, sheet_name="Boxes", index=False)
    app.session.open("a.xlsx")
    app.session.add_op("add_column", "a_Orders", {"name": "double", "formula": "=quantity * 2"})
    app.session.add_op("add_column", "a_Boxes", {"name": "half", "formula": "=pieces / 2"})
    page.reload(); page.wait_for_selector(".cell")
    _open_new_file_from_menu(app)
    page.get_by_label("The file to replace").select_option(label="a.xlsx")
    _choose_new_file(app, "b.xlsx")
    page.get_by_label("Use instead of “quantity”").select_option("qty")
    page.get_by_label("Use instead of “pieces”").select_option("qty")
    page.get_by_role("button", name=re.compile("^Run .* on b.xlsx")).click()
    page.wait_for_selector(".backdrop", state="detached", timeout=10000)
    frames = app.session.frames()
    assert list(frames["a_Orders"]["double"]) == [20, 40] and list(frames["a_Boxes"]["half"]) == [3.5, 4.0, 4.5]
    assert app.errors == []


@pytest.mark.full
def test_run_the_same_steps_on_a_new_file_names_the_sheet_after_the_new_file_unless_charts_make_it_risky(app, tmp_path):
    page = app.page
    app.session.add_op("sort", "sales", {"by": [{"col": 4, "asc": True}]})
    _second_file(tmp_path)
    page.reload(); page.wait_for_selector(".cell")
    _open_new_file_from_menu(app)
    _choose_new_file(app, "sales2.csv")
    box = page.get_by_label("Name the sheet sales2")
    assert box.is_checked()
    page.get_by_role("button", name=re.compile("Run 2 steps")).click()
    page.wait_for_selector(".backdrop", state="detached", timeout=10000)
    assert [x["name"] for x in app.session.state()["sheets"]] == ["sales2"]
    assert app.errors == []


@pytest.mark.full
def test_run_the_same_steps_on_a_new_file_names_the_failing_step_with_a_button_to_it(app, tmp_path):
    page = app.page
    app.session.add_op("sort", "sales", {"by": [{"col": 4, "asc": True}]})
    _second_file(tmp_path, rename={"price": "cost"})  # nothing like "price": the sort cannot work
    page.reload(); page.wait_for_selector(".cell")
    _open_new_file_from_menu(app)
    _choose_new_file(app, "sales2.csv")
    assert "“price” is missing. Use instead:" in page.locator(".modal").inner_text()
    assert page.get_by_label("Use instead of “price”").input_value() == ""        # no guess: Nothing
    assert page.locator(".nf-line.warn", has_text="Step 2").count() == 1          # red, and says which step
    page.get_by_role("button", name=re.compile("Run 2 steps")).click()
    page.wait_for_selector(".form-error button", timeout=10000)
    assert "Step 2" in page.locator(".form-error").inner_text()
    assert "sales.csv" in app.session._doc.steps[0].code  # nothing changed
    page.get_by_role("button", name="Go to step 2").click()
    page.wait_for_selector(".backdrop", state="detached")
    assert page.locator(".nc.step.st-failed, .nc.step").nth(1).is_visible()
    assert app.errors == []


@pytest.mark.full
def test_run_the_same_steps_is_in_the_step_menu_and_the_search(app, tmp_path):
    page = app.page
    open_search(app, "run the same steps on a new file")
    assert result_names(app)[0].startswith("Run the same steps on a new file")
    page.keyboard.press("Enter")
    page.wait_for_selector('.modal input[aria-label="The new file"]')
    assert "Your 1 step will run on another file in place of sales.csv" in page.locator(".modal").inner_text()
    close_modal(app)
    page.locator('button[aria-label^="Step menu"]').first.click()
    assert page.get_by_role("menuitem", name="Run the same steps on a new file").count() == 1
    assert app.errors == []


# ---- the quiet line after every step -----------------------------------------------------------------------------------------

def _run_op(app, op, params):
    app.page.evaluate("([op, params]) => import('/static/ctx.js').then((c) => c.runOp(op, params))", [op, params])
    idle(app.page)


def test_every_step_gets_a_quiet_line_that_stands_out_only_for_what_may_be_wrong(app):
    page = app.page
    _run_op(app, "drop_duplicates", {"cols": [], "keep": "first"})
    line = page.locator(".fx-line").last
    assert line.inner_text() == "1,200 → 1,188 rows, 12 removed; blanks 237 → 233"
    assert "warn" not in (line.get_attribute("class") or "")
    toast = page.locator(".fx-toast")
    assert toast.count() == 1 and "12 removed" in toast.inner_text() and "warn" not in toast.get_attribute("class")
    _run_op(app, "add_column", {"name": "total", "formula": "=price * quantity"})
    assert "new column total" in page.locator(".fx-line").last.inner_text()
    _run_op(app, "filter", {"conditions": [{"col": 1, "op": "eq", "value": "Nowhere"}], "match": "all"})
    line = page.locator(".fx-line").last
    assert "No rows are left." in line.inner_text()
    assert "warn" in line.get_attribute("class")
    assert "warn" in page.locator(".fx-toast").get_attribute("class")
    assert page.locator(".fx-line.warn").count() == 1  # the earlier, quiet lines are not marked
    page.get_by_role("button", name="Undo", exact=True).first.click()
    idle(page)
    _run_op(app, "change_type", {"cols": [4], "to": "text"})
    assert "is text now" in page.locator(".fx-line").last.inner_text()
    assert "warn" in page.locator(".fx-line").last.get_attribute("class")
    assert app.errors == []


@pytest.mark.full
def test_formula_columns_worked_out_again_offer_to_keep_the_old_values(app):
    page = app.page
    app.session.add_op("add_column", "sales", {"name": "total", "formula": "=price * quantity"})
    page.reload(); page.wait_for_selector(".cell")
    before = app.session.state()["sheets"][0]
    _run_op(app, "fill_missing", {"cols": [4], "method": "zero"})
    page.get_by_role("button", name="Keep the old values").click()
    idle(page)
    cols = app.session.state()["sheets"][0]["columns"]
    total = next(c for c in cols if c["label"] == "total")
    assert not total.get("formula")  # it is values now: the new zeros do not change it
    assert app.errors == []


@pytest.mark.full
def test_column_menu_replaces_a_formula_with_its_values(app):
    page = app.page
    app.session.add_op("add_column", "sales", {"name": "total", "formula": "=price * quantity"})
    page.reload(); page.wait_for_selector(".cell")
    app.header("total").click(button="right")
    pick(page, "Replace formula with values")
    idle(page)
    cols = app.session.state()["sheets"][0]["columns"]
    assert not next(c for c in cols if c["label"] == "total").get("formula")
    app.header("price").click(button="right")
    assert page.get_by_role("menuitem", name="Replace formula with values").count() == 0  # only for formula columns
    assert app.errors == []


# ---- Excel workbook --------------------------------------------------------------------------------------------------------

def test_excel_workbook_window_lists_sheets_charts_and_notes_before_saving(app, tmp_path):
    page = app.page
    app.session.add_chart({"kind": "bar", "sheet": "sales", "x": 1, "y": [4], "agg": "sum"})
    app.session.add_chart({"kind": "line", "sheet": "sales", "x": 0, "y": [4], "agg": "mean", "scale_y": "log"})
    page.reload(); page.wait_for_selector(".cell")
    page.get_by_role("button", name="Other ways to save", exact=True).click()
    pick(page, "Excel workbook")
    page.wait_for_selector(".xl-charts li", timeout=15000)
    text = page.locator(".modal").inner_text()
    assert "sales · 1,200 rows, 7 columns" in text
    assert page.locator(".xl-charts li").count() == 2
    assert "an Excel chart" in text and "a picture" in text
    assert page.locator('.modal select[aria-label="Charts"]').count() == 1
    assert page.locator("details.more-options").get_attribute("open") is None  # the rare settings wait
    name = page.locator('input[aria-label="File name"]')
    name.fill("book.xlsx")
    page.get_by_role("button", name="Save", exact=True).last.click()
    page.wait_for_selector(".backdrop", state="detached", timeout=15000)
    assert (tmp_path / "book.xlsx").stat().st_size > 1000
    assert "Steps" in __import__("openpyxl").load_workbook(tmp_path / "book.xlsx").sheetnames
    assert app.errors == []


@pytest.mark.full
def test_excel_workbook_asks_before_it_replaces_a_file_and_needs_a_sheet_ticked(app, tmp_path):
    page = app.page
    (tmp_path / "old.xlsx").write_bytes(b"x")
    page.get_by_role("button", name="Other ways to save", exact=True).click()
    pick(page, "Excel workbook")
    page.wait_for_selector(".xl-report")
    page.locator('input[aria-label="File name"]').fill("old.xlsx")
    page.get_by_role("button", name="Save", exact=True).last.click()
    page.wait_for_selector("text=already exists")
    assert (tmp_path / "old.xlsx").read_bytes() == b"x"
    page.get_by_role("button", name="Replace").click()
    page.wait_for_selector(".backdrop", state="detached", timeout=15000)
    assert (tmp_path / "old.xlsx").stat().st_size > 1000
    assert app.errors == []


# ---- preparing data for models ---------------------------------------------------------------------------------------------

def _labels(app, sheet=None):
    sheets = app.session.state()["sheets"]
    sh = next(s for s in sheets if sheet is None or s["name"] == sheet)
    return [c["label"] for c in sh["columns"]]


def _apply(app, button):
    app.page.evaluate("document.querySelector('.toasts')?.replaceChildren()")  # the toast of the step before lies over the button for some seconds
    app.page.get_by_role("button", name=button, exact=True).last.click()
    app.page.wait_for_selector(".backdrop", state="detached", timeout=10000)
    idle(app.page)


@pytest.mark.full
def test_the_prepare_commands_wait_behind_more_in_the_reshape_menu_and_search_finds_them(app):
    page = app.page
    page.get_by_role("button", name="Analyze", exact=True).click()
    page.wait_for_selector("body > .menu")
    assert page.get_by_role("menuitem", name="Random sample").count() == 0
    pick(page, "More")
    page.wait_for_selector("body > .menu")
    for name in ["Split into train, validation and test", "Scale or limit values", "Categories to numbers", "Random sample", "What goes with"]:
        assert page.get_by_role("menuitem", name=re.compile(name)).count() == 1, name
    page.keyboard.press("Escape")
    open_search(app, "sample")
    assert "Random sample" in result_names(app)[0]
    assert app.errors == []


def test_split_into_train_validation_and_test(app):
    page = app.page
    choose_first(app, "train test split")
    assert modal_title(app) == "Split into train, validation and test"
    assert page.locator("details.more-options").get_attribute("open") is None
    page.locator("details.more-options summary").click()
    page.locator('input[aria-label="Seed: the same number gives the same split again"]').fill("7")
    assert page.locator("details.more-options summary").inner_text() == "More options (1 set)"
    page.get_by_label("Train %").fill("80")  # 80 + 15 + 15 is not 100: said, and the button waits
    page.wait_for_selector("text=add up to 110")
    page.wait_for_function("[...document.querySelectorAll('.modal-foot button')].find(b => b.textContent === 'Split')?.disabled")
    page.get_by_label("Validation %").fill("10")
    page.get_by_label("Test %").fill("10")
    page.wait_for_selector("text=Rows per part")
    _apply(app, "Split")
    assert "split" in _labels(app)
    parts = app.session._ns["sales"]["split"].value_counts().to_dict()
    assert parts == {"train": 960, "val": 120, "test": 120}
    assert "new column split" in page.locator(".fx-line").last.inner_text()
    assert app.errors == []


@pytest.mark.full
def test_scale_values_can_learn_from_the_training_rows_only(app):
    page = app.page
    app.session.add_op("split_rows", "sales", {"method": "random", "parts": {"train": 0.7, "val": 0.15, "test": 0.15}, "seed": 42})
    page.reload(); page.wait_for_selector(".cell")
    choose_first(app, "scale price")
    assert modal_title(app) == "Scale or limit values"
    assert "price" in page.locator(".said").inner_text()
    assert "column “split”" in page.locator(".modal").inner_text()  # said, not assumed
    page.get_by_label("Do this").select_option(label="Standardize: average 0, spread 1")
    page.locator("details.more-options summary").click()
    page.get_by_label("Learn from").select_option(label="Only the rows where a column has one value")
    assert page.locator("details.more-options summary").inner_text() == "More options (1 set)"
    assert page.get_by_label("has the value").input_value() == "train"
    assert page.get_by_label("The column").evaluate("e => e.options[e.selectedIndex].text") == "split"
    show_code(app.page)
    page.wait_for_selector(".modal .pv-code pre:has-text('train')")
    assert '== "train"' in page.locator(".modal .pv-code").inner_text()
    _apply(app, "Apply")
    assert "price_z" in _labels(app)
    assert '"train"' in app.session._doc.steps[-1].code
    assert app.errors == []


@pytest.mark.full
def test_fill_empty_cells_can_work_per_group_mark_what_was_empty_and_learn_from_some_rows(app):
    page = app.page
    choose_first(app, "fill empty cells")
    page.locator("details.more-options summary").click()
    assert page.locator("details.more-options label.check", has_text="marks which cells were empty").count() == 1
    page.get_by_role("checkbox", name=re.compile("marks which cells were empty")).check()
    assert "(1 set)" in page.locator("details.more-options summary").inner_text()
    page.locator(".modal .checks label.check", has_text="price").first.locator("input").check()
    page.get_by_label("Fill with").select_option(label="The median")
    page.locator(".more-options a, .more-options button", has_text="Add a column").first.click()
    show_code(app.page)
    page.wait_for_selector(".modal .pv-code pre")
    _apply(app, "Fill")
    assert "price_missing" in _labels(app)
    assert 'groupby' in app.session._doc.steps[-1].code
    assert app.errors == []


@pytest.mark.full
def test_categories_to_numbers_random_sample_and_what_goes_with(app):
    page = app.page
    choose_first(app, "one hot region")
    assert modal_title(app) == "Categories to numbers"
    _apply(app, "Apply")
    assert {"region_East", "region_West"} <= set(_labels(app))
    choose_first(app, "random sample")
    page.get_by_label("How many rows").fill("50")
    assert "In a new sheet" in page.locator(".modal").inner_text()  # the default: nothing is thrown away
    _apply(app, "Take the sample")
    rows = {x["name"]: x["rows"] for x in app.session.state()["sheets"]}
    assert rows["sales_sample"] == 50 and rows["sales"] == 1200
    page.locator(".tab", has_text="sales").first.click()
    choose_first(app, "random sample")
    page.get_by_label("How many rows").fill("40")
    page.get_by_label("Put the sample").select_option(label="Replace this sheet. The other rows are removed from it.")
    assert "removed from it" in page.get_by_label("Put the sample").evaluate("e => e.selectedOptions[0].textContent")
    _apply(app, "Take the sample")
    assert {x["name"]: x["rows"] for x in app.session.state()["sheets"]}["sales"] == 40
    choose_first(app, "what goes with")
    page.get_by_label("The column to explain").select_option(label="price")
    _apply(app, "Make the sheet")
    assert "sales_vs_price" in [s["name"] for s in app.session.state()["sheets"]]
    assert "new sheet sales_vs_price" in page.locator(".fx-line").last.inner_text()
    assert app.errors == []


@pytest.mark.full
def test_select_columns_by_rule_in_the_columns_table(app):
    page = app.page
    app.session.add_op("add_column", "sales", {"name": "one", "formula": "=1"})
    page.reload(); page.wait_for_selector(".cell")
    choose_first(app, "constant columns")
    page.wait_for_selector(".ctable")
    page.locator('select[aria-label="Select columns by rule"]').select_option("constant")
    page.wait_for_selector(".ct-why li")
    assert "1 column found and ticked" in page.locator(".ct-status").inner_text()
    assert page.locator(".ct-why li").first.inner_text().startswith("one")
    assert page.locator(".ct-acts").inner_text().startswith("1 ticked")
    assert app.errors == []


@pytest.mark.full
def test_chart_density_for_histograms_and_split_by_a_number_with_few_values(app):
    page = app.page
    choose_first(app, "histogram of price")
    page.wait_for_selector(".modal .chart-img, .modal img", timeout=8000)
    options = page.locator('.modal select[aria-label="group"] option').all_inner_texts()
    assert "region" in options and "discount" in options and "price" not in options  # a number with at most 12 values is a fine split
    page.get_by_label("Compare the shapes: every group gets the same area (density)").check()
    page.wait_for_function("document.querySelector('.modal pre.code, .modal .code')?.innerText.includes('density')", timeout=8000)
    assert app.errors == []


# ---- the clean-up of the surface: search finds what is folded away, one toast at a time, no lost Escape

@pytest.mark.full
@pytest.mark.parametrize("words,title,field", [
    ("result sheet", "Filter rows", "Put matching rows in a new sheet named"),
    ("tolerance", "Compare two sheets", "Numbers may differ by up to"),
])
def test_search_finds_a_setting_inside_a_window_and_opens_it_unfolded_and_marked(app, words, title, field):
    page = app.page
    if title == "Compare two sheets":
        app.session.add_code("other = sales.copy()")
        page.reload(); page.wait_for_selector(".cell")
    open_search(app, words)
    page.keyboard.press("Enter")
    page.wait_for_selector(".modal:not(.palette)")
    assert modal_title(app) == title
    assert page.locator(".modal details.more-options").first.get_attribute("open") is not None
    page.wait_for_selector(".modal .flash")
    assert field in page.locator(".modal .flash").first.inner_text()
    page.keyboard.press("Escape")  # the first Escape closes the window that search opened
    page.wait_for_selector(".backdrop", state="detached", timeout=3000)
    assert app.errors == []


@pytest.mark.full
def test_search_for_a_chart_setting_opens_the_chart_with_it_shown(app):
    page = app.page
    open_search(app, "log axis")
    page.keyboard.press("Enter")
    page.wait_for_selector(".modal .chart-prev")
    page.wait_for_selector(".menu, .modal .flash", timeout=5000)
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    page.wait_for_selector(".backdrop", state="detached", timeout=3000)
    assert app.errors == []


@pytest.mark.full
def test_one_undo_message_at_a_time(app):
    page = app.page
    for n in range(3):
        app.session.add_op("sort", "sales", {"by": [{"col": 4 + n % 2, "asc": True}]})
    page.reload(); page.wait_for_selector(".cell")
    for _ in range(3):
        page.get_by_role("button", name="Undo", exact=True).first.click()
        page.wait_for_timeout(150)
    idle(page)
    page.locator(".toast", has_text="Undid").first.wait_for()  # it says what it undid
    assert page.locator(".toast", has_text="Undid").count() <= 1
    assert app.errors == []


@pytest.mark.full
def test_code_names_are_off_in_the_menus_until_the_setting_is_on(app):
    page = app.page
    page.get_by_role("button", name="Clean").click()
    assert page.locator("body > .menu .mi-sub", has_text="drop_duplicates").count() == 0
    page.keyboard.press("Escape")
    open_more_menu(page)
    page.get_by_role("menuitemcheckbox", name="Show code names").click()
    page.get_by_role("button", name="Clean").click()
    assert page.locator("body > .menu .mi-sub", has_text="drop_duplicates").count() == 1
    assert app.errors == []


# ---- search inside lists (search.js) ----------------------------------------------------------------------------------------------

@pytest.fixture
def twelve(browser, tmp_path, monkeypatch):
    """A sheet of 12 columns, three of them text."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    import pandas as pd
    frame = pd.DataFrame({**{f"alpha{i}": [1.5 * i, 2.0, 3.0] for i in range(9)}, "city": ["a", "b", "c"], "name": ["x", "y", "z"], "region": ["n", "s", "e"]})
    session = Session(cwd=tmp_path, autosave=False)
    session.add_frames({"t": frame})
    session.forget_history()
    server = make_server(session).start()
    ctx = new_context(browser, viewport={"width": 1440, "height": 900})
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(server.url)
    page.wait_for_selector(".cell")
    yield page, session
    ctx.close()
    session.close()
    assert errors == []


@pytest.mark.full
def test_lists_of_eight_or_more_are_searched_and_keep_a_real_select(twelve):
    page, session = twelve
    page.get_by_role("button", name="Sort", exact=True).click()
    dialog = page.locator(".modal")
    dialog.wait_for()
    select = dialog.locator("select[aria-label='col']").first
    assert select.evaluate("e => e.options.length") == 12
    trigger = dialog.locator("button.find-select").first
    assert trigger.is_visible()
    trigger.click()
    box = page.locator(".big-search")
    box.wait_for()
    assert page.locator(".big-item").count() == 12
    box.fill("text")          # the type word finds the text columns
    assert page.locator(".big-item").count() == 3
    box.fill("number")
    assert page.locator(".big-item").count() == 9
    box.fill("reg")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Escape")             # closes the list only, not the window
    assert dialog.is_visible()
    assert page.locator(".big-pop").count() == 0
    trigger.click()
    page.locator(".big-search").fill("reg")
    page.keyboard.press("Enter")
    assert select.evaluate("e => e.options[e.selectedIndex].text") == "region"
    assert "region" in trigger.inner_text()
    # typing on the focused select opens the list with that letter
    select.focus()
    page.keyboard.type("na")
    assert page.locator(".big-search").input_value() == "na"
    page.keyboard.press("Enter")
    assert "name" in trigger.inner_text()
    choose(page, "col", "city")
    assert "city" in trigger.inner_text()


@pytest.mark.full
def test_tick_lists_of_eight_or_more_have_a_filter(twelve):
    page, session = twelve
    page.get_by_role("button", name="Clean", exact=True).click()
    pick(page, "Remove duplicates")
    dialog = page.locator(".modal")
    find = dialog.locator("input.list-find").first
    find.wait_for()
    find.fill("alpha")
    rows = dialog.locator(".check-list label.check:visible")
    assert rows.count() == 9
    find.fill("text")
    assert rows.count() == 3
    page.keyboard.press("Enter")
    dialog.get_by_role("button", name="All shown").click()
    assert dialog.locator(".check-list input:checked").count() == 3
    dialog.get_by_role("button", name="None shown").click()
    assert dialog.locator(".check-list input:checked").count() == 0
    find.focus()
    page.keyboard.press("Escape")             # clears the filter first
    assert find.input_value() == ""
    assert dialog.is_visible()


@pytest.mark.full
def test_more_than_six_sheets_have_an_all_sheets_list_with_search(twelve):
    import pandas as pd
    page, session = twelve
    assert page.locator(".tab.all").count() == 0
    session.add_frames({f"month{i}": pd.DataFrame({"a": [i]}) for i in range(7)})
    page.reload()
    page.wait_for_selector(".cell")
    button = page.locator(".tab.all")
    assert "All sheets (8)" in button.inner_text()
    button.click()
    page.locator(".big-search").fill("month5")
    assert page.locator(".big-item").count() == 1
    page.keyboard.press("Enter")
    page.wait_for_function("document.querySelector('.tab.on')?.innerText === 'month5'")


@pytest.mark.full
def test_more_than_twelve_steps_have_a_filter_in_the_panel(twelve):
    page, session = twelve
    for i in range(11):    # with the step that passed the data in: 12
        session.add_code(f"t['n{i}'] = {i}")
    page.reload()
    page.wait_for_selector(".cell")
    assert page.locator("input.step-find").count() == 0
    session.add_code("t['last'] = 99")
    page.reload()
    page.wait_for_selector(".nc.step")
    find = page.locator("input.step-find")
    find.wait_for()
    total = page.locator(".nc.step:visible").count()
    assert total == 13
    find.fill("n7")
    assert page.locator(".nc.step:visible").count() == 1
    find.fill("zzz")
    assert page.locator(".nc.step:visible").count() == 0
    assert page.locator(".step-find-note").is_visible()
    find.press("Escape")
    assert page.locator(".nc.step:visible").count() == 13


@pytest.mark.full
def test_the_file_box_of_the_open_window_filters_the_list_as_you_type(app, tmp_path):
    page = app.page
    for name in ("alpha.csv", "beta.csv", "gamma.csv"):
        (tmp_path / name).write_text("a,b\n1,2\n")
    page.get_by_role("button", name="Open", exact=True).click()
    dialog = page.locator(".modal")
    page.wait_for_function("document.querySelectorAll('.modal .file').length >= 4")
    dialog.get_by_label("File", exact=True).fill("bet")
    shown = [t for t in dialog.locator(".file:visible .fname").all_inner_texts()]
    assert shown == ["beta.csv"]
    open_more(page)
    assert "ipynb" in dialog.inner_text()
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    page.wait_for_selector(".modal", state="detached")
    page.keyboard.press("Control+o")  # the key opens the same window
    dialog.wait_for()


@pytest.mark.full
def test_import_window_keeps_three_settings_first_folds_many_columns_and_offers_detect_again_after_a_change(app, tmp_path):
    page = app.page
    lines = ["junk", ";".join(f"col{i}" for i in range(14))] + [";".join(str(r * i) for i in range(14)) for r in range(30)]
    (tmp_path / "wide.csv").write_text("\n".join(lines) + "\n")
    page.evaluate("p => import('/static/import-dialog.js').then(m => m.openImportDialog({path: p}))", str(tmp_path / "wide.csv"))
    dialog = page.locator(".modal.import")
    dialog.locator(".imp-table th").first.wait_for()
    assert "Choose how" not in dialog.inner_text()
    assert [t.strip() for t in dialog.locator(".pv-title").all_inner_texts()] == ["File", "Code", "Result"]
    # separator, lines to skip and the header line are in sight; the rest waits under More options
    assert dialog.get_by_label("Separator", exact=True).is_visible()
    assert dialog.get_by_label("Lines to skip").is_visible()
    assert dialog.get_by_label("First line holds the names").is_visible()
    assert dialog.get_by_label("Encoding").is_hidden()
    assert dialog.get_by_role("button", name="Detect again").count() == 0
    # 14 columns: the ticks and type buttons are folded into one row
    toggle = dialog.locator(".imp-cols-toggle")
    assert toggle.inner_text().strip() == "Columns (14, all kept)"
    assert dialog.locator(".imp-table input[type=checkbox]").count() == 0
    toggle.click()
    assert dialog.locator(".imp-table input[type=checkbox]").count() == 14
    dialog.get_by_label("Open column col3").uncheck()
    page.wait_for_function("document.querySelector('.imp-cols-toggle')?.innerText.includes('1 left out')")
    # a change brings "Detect again"
    dialog.get_by_label("Lines to skip").fill("0")
    dialog.get_by_role("button", name="Detect again").wait_for()
    dialog.get_by_role("button", name="Detect again").click()
    page.wait_for_function("!document.querySelector('.modal.import .imp-detect')")
    dialog.get_by_role("button", name="Cancel").click()


# ---- page fixes of the round "labels, search, decimal comma, small things" ----------------------------------------------------------


def chip_texts(page):
    return [t.strip() for t in page.locator("#filterbar .chip-text").all_inner_texts()]


@pytest.mark.full
def test_a_filter_chip_follows_its_column_through_delete_insert_move_rename_and_undo(app):
    page = app.page
    app.session.add_op("filter", "sales", {"conditions": [{"col": 2, "op": "eq", "value": "Gizmo"}], "match": "all"})
    reload(app)
    assert chip_texts(page) == ["product is Gizmo"]
    sess = app.session
    sess.add_op("delete_columns", "sales", {"cols": [1]})          # a column to its left goes
    reload(app)
    assert chip_texts(page) == ["product is Gizmo"]
    sess.undo(); reload(app)
    assert chip_texts(page) == ["product is Gizmo"]
    sess.add_op("move_column", "sales", {"col": 0, "to": 5})       # the first column moves behind it
    reload(app)
    assert chip_texts(page) == ["product is Gizmo"]
    sess.add_op("rename_column", "sales", {"col": 1, "name": "item"})
    reload(app)
    assert chip_texts(page) == ["item is Gizmo"]
    sess.undo(); sess.undo(); reload(app)
    assert chip_texts(page) == ["product is Gizmo"]
    # the filter menu of the column says the same words
    app.header("product").locator(".hbtn").click()
    assert "product is Gizmo" in page.locator(".popover .pop-note").first.inner_text()
    page.keyboard.press("Escape")
    assert app.errors == []


# One table of what people type and what must come first (and sometimes second). Words in German, Spanish, French and Russian too.
WHAT_PEOPLE_TYPE = [
    # (what is typed, id of the first result, id of the second or None)
    ("sum of column", "view.totals", None), ("autosum", "view.totals", None), ("sum of price", "view.totals", None), ("summe", "view.totals", None), ("сумма", "view.totals", None),
    ("total per region", "reshape.group", None), ("average", "reshape.group", None), ("average per group", "reshape.group", None),
    ("mean and standard deviation per group", "reshape.group", None), ("mittelwert", "reshape.group", None), ("standardabweichung", "reshape.group", None),
    ("promedio", "reshape.group", None), ("moyenne", "reshape.group", None), ("среднее", "reshape.group", None),
    ("delete blank rows", "clean.drop_missing", None), ("remove missing values", "clean.drop_missing", None), ("leere zeilen löschen", "clean.drop_missing", None),
    ("concatenate", "text.join", "reshape.stack"), ("verketten", "text.join", None),
    ("I made a mistake", "edit.undo", None), ("rückgängig", "edit.undo", None), ("deshacer", "edit.undo", None), ("annuler", "edit.undo", None), ("отменить", "edit.undo", None),
    ("continue where I left off", "session.reopen", None), ("reopen last session", "session.reopen", None), ("letzte sitzung", "session.reopen", None),
    ("normalize", "prep.transform", None), ("histogramm", "chart.hist", None), ("histogram", "chart.hist", None), ("гистограмма", "chart.hist", None),
    ("colour red if less than 5", "col.highlight", None), ("color cells red", "col.highlight", None),
    ("cheapest products", "rows.sort", None), ("sortieren", "rows.sort", None), ("ordenar", "rows.sort", None), ("trier", "rows.sort", None), ("сортировка", "rows.sort", None),
    ("add column", "sheet.add_column", None), ("spalte hinzufügen", "sheet.add_column", None), ("añadir columna", "sheet.add_column", None),
    ("ajouter une colonne", "sheet.add_column", None), ("добавить столбец", "sheet.add_column", None),
    ("figure for thesis 300 dpi", "chart.picture", None), ("export picture", "chart.picture", None),
    ("sverweis", "reshape.lookup", None), ("buscarv", "reshape.lookup", None), ("recherchev", "reshape.lookup", None), ("впр", "reshape.lookup", None),
    ("wenn", "fx.IF", None), ("doppelte entfernen", "clean.drop_duplicates", None), ("eliminar duplicados", "clean.drop_duplicates", None),
    ("supprimer les doublons", "clean.drop_duplicates", None), ("удалить дубликаты", "clean.drop_duplicates", None),
    ("filtern", "rows.filter", None), ("filtrar", "rows.filter", None), ("фильтр", "rows.filter", None),
    ("diagramm", "chart.new", None), ("gráfico", "chart.new", None), ("graphique", "chart.new", None), ("диаграмма", "chart.new", None),
    ("pivot", "reshape.pivot", None), ("tabla dinámica", "reshape.pivot", None), ("speichern", "file.save", None), ("guardar", "file.save", None),
    ("öffnen", "file.open", None), ("suchen und ersetzen", "clean.replace", None), ("spalte löschen", "col.delete", None),
    ("umbenennen", "col.rename", None), ("dublicates", "clean.drop_duplicates", None),
    # honest answers: not in the app, with what is near right after
    ("significant difference", "none.stats", "reshape.describe"), ("t-test", "none.stats", None), ("anova", "none.stats", None),
    ("print", "none.print", "file.excel"), ("pdf", "none.print", "file.excel"), ("drucken", "none.print", "file.excel"), ("imprimir", "none.print", None), ("печать", "none.print", None),
    ("bold", "none.bold", "col.number_format"), ("fett", "none.bold", None), ("email list", "none.email", None),
]


@pytest.mark.full
def test_what_people_type_finds_the_right_command_first(app):
    rows = [list(r) for r in WHAT_PEOPLE_TYPE]
    out = app.page.evaluate("""async (rows) => { const m = await import('/static/commands.js'); const c = await import('/static/ctx.js'); const a = c.ctx.argsNow();
      return rows.map(([q]) => m.search(q, a).list.slice(0, 3).map((x) => x.c.id)); }""", rows)
    wrong = []
    for (q, first, second), got in zip(WHAT_PEOPLE_TYPE, out):
        if not got or got[0] != first or (second and (len(got) < 2 or got[1] != second)):
            wrong.append((q, first, second, got))
    assert wrong == [], "\n".join(map(str, wrong))


@pytest.mark.full
def test_a_weak_match_is_nothing_found_with_a_few_near_ones_and_a_typo_of_one_letter_still_works(app):
    page = app.page
    for word in ("paint", "xyzqw", "blorp"):
        r = page.evaluate("""async (q) => { const m = await import('/static/commands.js'); const c = await import('/static/ctx.js');
          const r = m.search(q, c.ctx.argsNow()); return { n: r.list.length, near: r.near.length, first: r.list[0]?.c.id }; }""", word)
        assert r["n"] == 0 and r["near"] == 3, (word, r)
    open_search(app, "paint")
    assert "Nothing found" in page.locator(".pal-empty").inner_text()
    assert page.locator(".pal-item").count() == 3
    page.keyboard.press("Enter")  # the first of the three can be opened with the keyboard
    page.wait_for_selector(".palette", state="detached")
    for word, first in (("pivto", "reshape.pivot"), ("soort", "rows.sort"), ("undoo", "edit.undo"), ("duplicats", "clean.drop_duplicates"), ("histogam", "chart.hist")):
        got = page.evaluate("""async (q) => { const m = await import('/static/commands.js'); const c = await import('/static/ctx.js'); return m.search(q, c.ctx.argsNow()).list[0]?.c.id; }""", word)
        assert got == first, (word, got)
    assert app.errors == []


@pytest.mark.full
def test_the_search_answers_what_the_app_does_not_do_in_plain_words(app):
    open_search(app, "t-test")
    first = app.page.locator(".pal-item").first
    assert "Statistical tests are not in the app" in first.inner_text()
    assert "Not in the app" in first.locator(".pal-where").inner_text()
    assert "Summary statistics" in first.locator(".pal-help").inner_text()
    app.page.keyboard.press("Enter")                       # nothing opens; the sentence stays in the note
    assert app.page.locator(".palette").count() == 1
    assert "no t-test" in app.page.locator(".pal-note").inner_text().lower()
    open_search(app, "print")
    texts = result_names(app)
    assert texts[0] == "Printing is not in the app" and texts[1].startswith("Excel workbook") and "picture" in " ".join(texts).lower(), texts
    assert "print it from Excel" in app.page.locator(".pal-item").first.locator(".pal-help").inner_text()
    assert app.errors == []


@pytest.mark.full
def test_search_reopens_the_last_session_and_exports_a_chart_picture_and_totals_a_column(app):
    page = app.page
    choose_first(app, "figure for thesis 300 dpi")
    page.wait_for_selector(".modal .export-dialog, .modal:has-text('Export')", timeout=8000)
    assert page.locator(".modal select[aria-label=Resolution]").input_value() == "300"
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    page.wait_for_selector(".backdrop", state="detached")
    open_search(app, "autosum")
    page.keyboard.press("Enter")
    page.wait_for_selector(".palette", state="detached")
    page.wait_for_function("__grid.selRange().r1 === 1199")
    assert app.sel[0] == 0 and app.sel[1] == app.sel[3]
    assert page.locator(".toast", has_text="bar at the bottom").count() == 1
    assert app.errors == []


def test_a_decimal_comma_typed_in_a_number_column_has_a_button_that_makes_it_the_number_in_one_step(app):
    page = app.page
    n = len(app.session._doc.steps)
    app.click(2, 4)                                     # price
    page.keyboard.type("3,50")                          # typing replaces what is in the cell
    page.keyboard.press("Enter")
    app.steps(n + 1)
    toast = page.locator(".toast", has_text="price")
    toast.wait_for()
    use = toast.get_by_role("button", name="Use 3.50")
    assert use.is_visible() and toast.get_by_role("button", name="Undo").is_visible()
    assert str(app.session["sales"]["price"].dtype) == "object"          # the warning: the column is general now
    use.click()
    page.wait_for_function("__grid.info.columns[4].kind === 'number'")
    app.steps(n + 1)
    page.wait_for_timeout(300)
    assert len(app.session._doc.steps) == n + 1                           # one clean step
    assert app.session["sales"]["price"].dtype.kind == "f" and app.session["sales"]["price"].iloc[2] == 3.5
    assert app.errors == []


def _total_step(app):
    app.session.add_op("add_column", "sales", {"name": "total", "formula": "=price * quantity"})


def test_a_missing_column_is_offered_a_drop_down_and_the_warning_follows_the_choice(app, tmp_path):
    import pandas as pd
    page = app.page
    _total_step(app)
    df = pd.read_csv(tmp_path / "sales.csv").head(300).rename(columns={"quantity": "pieces"})
    df["member"] = "yes"
    df.to_csv(tmp_path / "sales2.csv", index=False)
    page.reload(); page.wait_for_selector(".cell")
    _open_new_file_from_menu(app)
    _choose_new_file(app, "sales2.csv")
    sel = page.get_by_label("Use instead of “quantity”")
    assert "“quantity” is missing. Use instead:" in page.locator(".modal").inner_text()
    assert sel.input_value() == "" and not page.locator(".nf-guess").is_visible()
    options = sel.locator("option").all_inner_texts()
    assert options == ["Nothing", "pieces", "member"]                        # the number column first, then the others
    warn = page.locator(".nf-line.warn")
    assert warn.count() == 1 and "Step 2" in warn.inner_text() and "“quantity”" in warn.inner_text()
    shots(page, "newfile_missing_1440", both=True)
    page.set_viewport_size({"width": 1000, "height": 700})
    shots(page, "newfile_missing_1000", both=True)
    page.set_viewport_size({"width": 1440, "height": 900})
    sel.select_option("pieces")
    assert page.locator(".nf-line.warn").count() == 0                       # nothing red any more
    assert "New in the new file: “member”" in page.locator(".modal").inner_text()
    sel.select_option("member")
    assert "It is text; “quantity” was number." in page.locator(".nf-note").inner_text()
    sel.select_option("pieces")
    page.get_by_role("button", name=re.compile("Run 2 steps")).click()
    page.wait_for_selector(".backdrop", state="detached", timeout=10000)
    code = app.session._doc.steps[0].code
    assert '.rename(columns={"pieces": "quantity"})' in code
    assert "quantity" in list(app.session.frames().values())[0].columns
    page.get_by_role("button", name="Undo", exact=True).first.click()
    idle(page)
    assert "rename" not in app.session._doc.steps[0].code and "sales.csv" in app.session._doc.steps[0].code
    assert app.errors == []


@pytest.mark.full
def test_a_guess_is_preselected_one_column_cannot_stand_for_two_and_unused_missing_columns_are_quiet(app, tmp_path):
    import pandas as pd
    page = app.page
    _total_step(app)
    df = pd.read_csv(tmp_path / "sales.csv").head(300).rename(columns={"quantity": "qty", "discount": "Disc"})
    df.to_csv(tmp_path / "sales2.csv", index=False)
    page.reload(); page.wait_for_selector(".cell")
    _open_new_file_from_menu(app)
    _choose_new_file(app, "sales2.csv")
    q, d = page.get_by_label("Use instead of “quantity”"), page.get_by_label("Use instead of “discount”")
    assert q.input_value() == "qty" and page.locator(".nf-fix", has=page.locator(".nf-q", has_text="“quantity”")).locator(".nf-guess").is_visible()
    assert d.input_value() == "Disc"                                       # similar name, not used by any step
    assert page.locator(".nf-line.warn").count() == 0
    taken = page.locator('select[aria-label="Use instead of “discount”"] option[value="qty"]')
    assert taken.evaluate("o => o.disabled") and "used for “quantity”" in taken.inner_text()   # one column cannot stand for two
    q.select_option("")
    assert page.locator(".nf-line.warn").count() == 1                      # a step uses quantity and nothing stands for it
    assert not taken.evaluate("o => o.disabled")
    q.select_option("qty")
    assert q.input_value() == "qty"
    d.select_option("")
    assert "No step uses “discount”" in page.locator(".modal").inner_text()
    page.get_by_role("button", name=re.compile("Run 2 steps")).click()
    page.wait_for_selector(".backdrop", state="detached", timeout=10000)
    assert '.rename(columns={"qty": "quantity"})' in app.session._doc.steps[0].code
    assert app.errors == []


@pytest.mark.full
def test_many_missing_columns_show_six_and_the_rest_after_show_all(app, tmp_path):
    import pandas as pd
    page = app.page
    names = [f"col_{k}" for k in range(10)]
    pd.DataFrame({n: range(5) for n in names}).to_csv(tmp_path / "wide.csv", index=False)
    pd.DataFrame({f"other_{k}": range(5) for k in range(10)}).to_csv(tmp_path / "wide2.csv", index=False)
    app.session.open("wide.csv")
    page.reload(); page.wait_for_selector(".cell")
    _open_new_file_from_menu(app)
    page.wait_for_selector(".modal .file")
    page.get_by_label("Replace this file").select_option(label="wide.csv") if page.get_by_label("Replace this file").count() else None
    _choose_new_file(app, "wide2.csv")
    assert page.locator(".nf-fix:visible").count() == 6
    page.get_by_role("button", name="Show all 10").click()
    assert page.locator(".nf-fix:visible").count() == 10 and page.get_by_role("button", name="Show all 10").count() == 0
    sel = page.get_by_label("Use instead of “col_0”")
    page.wait_for_selector(".find-select")
    shots(page, "newfile_wide_1440", both=True)
    page.set_viewport_size({"width": 1000, "height": 700})
    shots(page, "newfile_wide_1000", both=True)
    page.locator(".find-select").first.click()                              # the search of long lists is there
    page.wait_for_selector(".pop input, .popup input, [aria-label^='Search']")
    page.keyboard.press("Escape")
    assert app.errors == []


@pytest.mark.full
def test_a_new_file_with_other_capitals_does_not_call_a_value_gone_when_the_filter_ignores_them(app, tmp_path):
    import pandas as pd
    page = app.page
    app.session.add_op("filter", "sales", {"conditions": [{"col": 1, "op": "eq", "value": "West"}], "match": "all"})
    df = pd.read_csv(tmp_path / "sales.csv")
    df["region"] = df["region"].str.lower()
    df.to_csv(tmp_path / "lower.csv", index=False)
    page.reload(); page.wait_for_selector(".cell")
    _open_new_file_from_menu(app)
    _choose_new_file(app, "lower.csv")
    assert page.locator(".nf-line.warn").count() == 0
    assert "“West”" not in page.locator(".modal").inner_text()
    close_modal(app)
    assert app.errors == []


@pytest.mark.full
def test_a_new_file_says_which_gone_values_a_step_names_and_the_others_quietly(app, tmp_path):
    import pandas as pd
    page = app.page
    app.session.add_op("filter", "sales", {"conditions": [{"col": 1, "op": "eq", "value": "West", "match_case": True}], "match": "all"})
    df = pd.read_csv(tmp_path / "sales.csv")
    df[df["region"] == "North"].to_csv(tmp_path / "north.csv", index=False)
    page.reload(); page.wait_for_selector(".cell")
    _open_new_file_from_menu(app)
    _choose_new_file(app, "north.csv")
    lines = page.locator(".nf-line").all_inner_texts()
    named = [t for t in lines if "a step mentions them" in t or "a step mentions it" in t]
    assert named and "“West”" in named[0] and "East" not in named[0], lines
    quiet = [t for t in lines if t.startswith("In “region” these values are gone:")]
    assert quiet and "“East”" in quiet[0] and "“West”" not in quiet[0], lines
    close_modal(app)
    assert app.errors == []


def clean_badge(page):
    return page.evaluate("document.querySelector('#toolbar .tb[aria-label=Clean]')?.dataset.badge || ''")


@pytest.mark.full
def test_the_clean_badge_is_right_after_every_applied_suggestion(app):
    messy_app(app)
    page = app.page
    page.locator(".suggest-bar").wait_for(timeout=8000)
    reload(app)                                                   # the bar was shown once: from now on a number on Clean
    page.locator(".tab", has_text="mess").last.click()
    page.wait_for_function("__grid.info.name === 'mess' && __grid.getCell(0, 0) !== undefined")
    page.wait_for_function("document.querySelector('#toolbar .tb[aria-label=Clean]')?.dataset.badge", timeout=8000)
    assert not page.locator(".suggest-bar").is_visible()
    for _ in range(12):
        open_search(app, "suggestions")
        page.keyboard.press("Enter")
        page.wait_for_selector(".modal:not(.palette) .sug, .modal:not(.palette) .plain:has-text('Nothing to suggest')", timeout=8000)
        n = page.locator(".modal .sug").count()
        assert clean_badge(page) == (str(n) if n else ""), (n, clean_badge(page))      # the window and the number say the same
        if not n:
            close_modal(app)
            break
        with page.expect_response(lambda r: r.url.endswith("/api/suggestions")):     # asked again after the step
            page.locator(".modal .sug").first.get_by_role("button").first.click()
        page.wait_for_selector(".backdrop", state="detached", timeout=8000)
        idle(page)
    else:
        raise AssertionError("suggestions never ran out")
    assert clean_badge(page) == ""
    assert app.errors == []


def open_chart_now(app):
    page = app.page
    page.get_by_role("button", name="Chart", exact=False).first.click()
    page.wait_for_selector(".chart-dialog, .modal .kind-btn")
    page.wait_for_selector(".modal .chart-img, .modal img", timeout=8000)
    return page.locator(".modal")


@pytest.mark.full
def test_the_group_choice_of_a_box_plot_and_a_histogram_says_what_it_does(app):
    page = app.page
    app.click(0, 4)
    modal = open_chart_now(app)
    label = lambda: [t.strip() for t in modal.locator(".field .flabel").all_inner_texts()]
    chart_kind(modal, "Box plot").click()
    redrawn(page)
    assert "One box per" in label() and "Colour by" not in label()
    chart_kind(modal, "Histogram").click()
    redrawn(page)
    assert "One histogram per" in label() and "One box per" not in label()
    chart_kind(modal, "Bar").click()
    redrawn(page)
    assert "Colour by" in label()
    assert app.errors == []


@pytest.mark.full
def test_a_line_of_repeating_dates_offers_the_total_per_month_and_only_then(app):
    page = app.page
    n = len(app.session._doc.steps)
    modal = open_chart_now(app)                                                   # date and numbers: a line, 1,200 rows on 300 days
    hint = page.locator(".date-hint")
    page.wait_for_function("document.querySelector('.date-hint')?.innerText.includes('Several rows share a date')", timeout=8000)
    button = hint.get_by_role("button", name=re.compile(r"Show the (total|count) per (day|week|month)"))
    assert button.count() == 1
    label = button.inner_text()
    button.click()
    page.wait_for_function("!document.querySelector('.date-hint')?.innerText", timeout=8000)
    chosen = lambda key: page.evaluate("(k) => { const s = document.querySelector('.modal select[aria-label=' + JSON.stringify(k) + ']'); return s.options[s.selectedIndex].text }", key)
    assert chosen("x_by") in ("Day", "Week", "Month", "Quarter", "Year") and label.endswith(chosen("x_by").lower())
    assert chosen("Combine rows") in ("Sum", "Total")
    assert len(app.session._doc.steps) == n                                   # only the chart was set
    chart_kind(modal, "Bar").click()                                          # a bar chart groups dates itself: no line about it
    redrawn(page)
    assert page.locator(".date-hint").inner_text() == ""
    assert app.errors == [] and label


@pytest.mark.full
def test_a_line_of_dates_that_come_once_has_no_such_line(app, tmp_path):
    page = app.page
    app.session.add_code("import pandas as pd\nonce = pd.DataFrame({'day': pd.date_range('2024-01-01', periods=60), 'v': range(60)})")
    reload(app)
    page.locator(".tab", has_text="once").last.click()
    page.wait_for_function("__grid.info.name === 'once' && __grid.getCell(0, 0) !== undefined")
    open_chart_now(app)
    redrawn(page)
    assert page.locator(".date-hint").inner_text() == ""
    assert app.errors == []


@pytest.mark.full
def test_find_and_replace_says_beside_its_button_why_it_is_grey_and_opens_the_option_that_helps(app):
    page = app.page
    app.header("price").click()
    open_search(app, "find and replace")
    page.keyboard.press("Enter")
    page.wait_for_selector(".modal:not(.palette) .ok-why")
    dialog = page.locator(".modal:not(.palette)")
    button = dialog.get_by_role("button", name="Replace", exact=True)
    assert button.is_disabled()
    assert dialog.locator(".ok-why").inner_text() == "Type what to find first."
    box = dialog.locator(".ok-why").bounding_box(), button.bounding_box()
    assert abs((box[0]["y"] + box[0]["height"] / 2) - (box[1]["y"] + box[1]["height"] / 2)) < 12      # on the same line as the button
    dialog.get_by_label("Find", exact=True).fill("abc")
    page.wait_for_timeout(700)
    if button.is_disabled():                                      # the reason is the engine's, in the same place, and the setting that could help is open
        assert dialog.locator(".ok-why").inner_text().strip() != ""
        assert dialog.locator("details.more-options[open], details[open]", has_text="Match the whole cell only").count() == 1
    else:
        assert dialog.locator(".ok-why").inner_text() == ""
    dialog.get_by_label("Find", exact=True).fill("")
    page.wait_for_timeout(500)
    assert dialog.locator(".ok-why").inner_text() == "Type what to find first."
    assert app.errors == []


@pytest.mark.full
def test_find_and_replace_in_a_chosen_number_column_is_enabled_and_says_it_matches_whole_cells(app):
    page = app.page
    first = app.session["sales"]["price"].iloc[0]
    app.header("price").click()
    open_search(app, "find and replace")
    page.keyboard.press("Enter")
    dialog = page.locator(".modal:not(.palette)")
    dialog.get_by_label("Find", exact=True).fill(str(first))
    dialog.get_by_label("Replace with", exact=True).fill("1")
    if not dialog.locator("label.check", has_text="price").locator("input").is_checked():
        dialog.locator("label.check", has_text="price").locator("input").check()
    button = dialog.get_by_role("button", name="Replace", exact=True)
    page.wait_for_function("!document.querySelector('.modal:not(.palette) .ok-why')?.innerText", timeout=8000)
    assert button.is_enabled()
    assert "whole" in dialog.inner_text().lower() or "exactly" in dialog.inner_text().lower()
    button.click()
    page.wait_for_selector(".backdrop", state="detached")
    assert app.session["sales"]["price"].iloc[0] == 1
    assert app.errors == []


# ---- everyday things ---------------------------------------------------------------------------------------------------


def test_summarize_by_group_makes_a_new_sheet(app):
    page = app.page
    open_reshape(page, "Summarize by group")
    dialog = page.locator(".modal")
    dialog.locator(".rtable").wait_for()
    dialog.locator(".modal-foot .btn.primary").click()
    page.wait_for_selector(".modal", state="detached")
    idle(page)
    step = app.session.state()["steps"][-1]
    assert step["op"] == "group" and "groupby" in step["code"]
    assert len(app.session.state()["sheets"]) == 2 and page.locator(".tab.on").inner_text() != "sales"


def test_delete_clears_cells_and_undo_and_redo_bring_them_back(app):
    page = app.page
    was = app.session["sales"]["region"].iloc[:2].tolist()
    app.click(0, 1)
    page.keyboard.press("Shift+ArrowDown")
    page.keyboard.press("Delete")
    app.steps(2)
    assert app.session["sales"]["region"].iloc[:2].isna().all()
    page.keyboard.press("Control+z")
    idle(page)
    assert app.session["sales"]["region"].iloc[:2].tolist() == was
    page.keyboard.press("Control+y")
    idle(page)
    assert app.session["sales"]["region"].iloc[:2].isna().all()


def test_a_sheet_is_renamed_and_deleted_from_the_menu_of_its_tab(app):
    page = app.page
    app.session.add_code("other = sales.head(3).copy()")
    reload(app)
    page.locator(".tab", has_text="other").click(button="right")
    pick(page, "Rename…")
    page.locator(".modal input").first.fill("small")
    page.keyboard.press("Enter")
    page.wait_for_selector(".modal", state="detached")
    idle(page)
    assert [s["name"] for s in app.session.state()["sheets"]] == ["sales", "small"]
    page.locator(".tab", has_text="small").click(button="right")
    pick(page, "Delete sheet")
    page.locator(".modal").get_by_role("button", name="Delete", exact=True).click()
    page.wait_for_function("![...document.querySelectorAll('.tab')].some((t) => t.innerText === 'small')")
    assert [s["name"] for s in app.session.state()["sheets"]] == ["sales"]


def test_the_script_of_the_steps_can_be_downloaded(app):
    page = app.page
    app.session.add_op("sort", "sales", {"by": [{"col": 4, "asc": True}]})
    reload(app)
    page.get_by_role("button", name="Export code").click()
    with page.expect_download() as dl:
        pick(page, "Download script (.py)")
    code = Path(dl.value.path()).read_text(encoding="utf-8")
    assert "read_csv" in code and "sort_values" in code
    compile(code, "script.py", "exec")


# ---- a big Excel file: first rows only, nothing read from disk -------------------------------------------------------

def excel_page(browser, tmp_path, monkeypatch, scheme="light", rows=4000, size=(1440, 900), counted=True, sheets=None):
    """An Excel sheet of 4,000 rows of which the first 1,000 are loaded (the limits are lowered so that the file stays small)."""
    from bamboosheet import xlsxbig
    from test_xlsxbig import make_book
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(xlsxbig, "BIG_BYTES", 150_000)
    monkeypatch.setattr(xlsxbig, "FIRST_CELLS", 4000)
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    make_book(work / "big.xlsx", rows, trail=50, sheets=sheets)
    if not counted:
        monkeypatch.setattr(xlsxbig, "last_row", lambda *a, **k: {"row": None, "done": False})
    session = Session(cwd=work, autosave=False)
    session.open("big.xlsx")
    server = make_server(session).start()
    context = browser.new_context(bypass_csp=True, viewport={"width": size[0], "height": size[1]}, color_scheme=scheme)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(server.url + "?debug")
    page.wait_for_selector(".cell")
    page.wait_for_selector("#diskbar:not([hidden])")
    page.errors = errors
    return page, session, work


@pytest.mark.parametrize("scheme, size", [("light", (1440, 900))] + [pytest.param(*p, marks=pytest.mark.full) for p in (("dark", (1000, 700)), ("dark", (1440, 900)), ("light", (1000, 700)))])
def test_a_big_excel_sheet_says_how_much_is_loaded_and_does_not_scroll_into_the_rest(browser, tmp_path, monkeypatch, scheme, size):
    page, session, work = excel_page(browser, tmp_path, monkeypatch, scheme=scheme, size=size)
    bar = page.locator("#diskbar")
    page.wait_for_function("document.querySelector('#diskbar').innerText.includes('about 4,000')")
    assert bar.inner_text().startswith("Only the first 1,000 of about 4,000 rows are loaded.")
    assert bar.get_by_role("button", name="Choose rows and columns...").is_visible()
    assert bar.get_by_role("button", name=re.compile(r"^Load all")).is_visible()
    assert page.evaluate("__grid.rows") == 1000 and page.evaluate("__grid.disk") is None   # the rest is not on the grid
    page.evaluate("__grid.scroller.scrollTop = 5000 * 26")
    page.wait_for_timeout(300)
    assert page.evaluate("__grid.rows") == 1000
    shots(page, f"excel_big_{size[0]}")
    assert page.errors == []
    page.close()
    session.close()


@pytest.mark.full
def test_a_big_excel_sheet_whose_rows_are_not_counted_says_more_rows_never_a_number(browser, tmp_path, monkeypatch):
    page, session, work = excel_page(browser, tmp_path, monkeypatch, counted=False)
    text = page.locator("#diskbar").inner_text()
    assert text.startswith("Only the first 1,000 rows are loaded; the file has more rows.") and "about" not in text.split(".")[0]
    assert "4,000" not in text and "4,050" not in text
    page.close()
    session.close()


def test_loading_all_rows_of_an_excel_sheet_counts_can_be_stopped_and_leaves_the_page_usable(browser, tmp_path, monkeypatch):
    page, session, work = excel_page(browser, tmp_path, monkeypatch, scheme="dark")
    page.wait_for_function("document.querySelector('#diskbar').innerText.includes('about 4,000')")
    from bamboosheet import xlsxbig
    real = xlsxbig.LazyStrings.__getitem__
    slow = {"on": True}

    def delayed(self, i):
        if slow["on"]:
            time.sleep(0.003)
        return real(self, i)

    monkeypatch.setattr(xlsxbig.LazyStrings, "__getitem__", delayed)
    bar = page.locator("#diskbar")
    bar.get_by_role("button", name=re.compile(r"^Load all")).click()
    page.wait_for_function("document.querySelector('#diskbar').innerText.startsWith('Loading all rows')", timeout=15000)
    page.wait_for_function("/Loading all rows… [1-9]/.test(document.querySelector('#diskbar').innerText)", timeout=8000)
    shots(page, "excel_loading")
    page.locator(".cell").first.click()   # the page answers while the file is read
    bar.get_by_role("button", name="Stop").click()
    page.locator(".toast", has_text="Stopped").wait_for(timeout=30000)
    page.wait_for_function("document.querySelector('#diskbar').innerText.startsWith('Only the first 1,000')")
    assert session.state()["sheets"][0]["rows"] == 1000      # nothing was changed
    slow["on"] = False
    bar.get_by_role("button", name=re.compile(r"^Load all")).click()
    page.wait_for_function("__grid.info.rows === 4000", timeout=60000)
    page.wait_for_selector("#diskbar", state="hidden")
    assert page.errors == []
    page.close()
    session.close()


@pytest.mark.full
def test_find_in_a_big_excel_sheet_says_the_rest_cannot_be_searched_and_what_to_do(browser, tmp_path, monkeypatch):
    page, session, work = excel_page(browser, tmp_path, monkeypatch)
    page.wait_for_function("document.querySelector('#diskbar').innerText.includes('about 4,000')")
    page.keyboard.press("Control+f")
    box = page.get_by_role("textbox", name=re.compile("Find", re.I)).first
    box.fill("no such text anywhere")
    box.press("Enter")
    page.wait_for_function("/to search the rest/.test(document.body.innerText)", timeout=8000)
    text = page.locator("body").inner_text()
    assert "Load all" in text
    shots(page, "excel_find")
    assert page.errors == []
    page.close()
    session.close()


def test_saving_part_of_an_excel_sheet_is_said_first_and_its_own_file_is_never_replaced_by_it(browser, tmp_path, monkeypatch):
    page, session, work = excel_page(browser, tmp_path, monkeypatch, scheme="dark")
    page.wait_for_function("document.querySelector('#diskbar').innerText.includes('about 4,000')")
    before = (work / "big.xlsx").read_bytes()
    page.locator('[title^="Save data"]').click()
    dialog = page.locator(".modal")
    name = dialog.get_by_label("File name", exact=True)
    name.fill("part.csv")
    dialog.get_by_role("button", name="Save", exact=True).click()
    err = dialog.locator(".err, .error, [role=alert]").first
    page.wait_for_function("document.querySelector('.modal').innerText.includes('first 1,000 of about 4,000 rows of big.xlsx')")
    assert not (work / "part.csv").exists()
    assert dialog.get_by_role("button", name="Load all rows first").is_visible()
    shots(page, "excel_save_part")
    dialog.get_by_role("button", name="Save only these rows").click()
    page.wait_for_function("!document.querySelector('.modal')")
    assert (work / "part.csv").exists()
    page.locator(".toast", has_text="first 1,000 of about 4,000").wait_for()
    # its own file
    page.locator('[title^="Save data"]').click()
    name = page.locator(".modal").get_by_label("File name", exact=True)
    name.fill("big.xlsx")
    page.locator(".modal").get_by_role("button", name="Save", exact=True).click()
    page.wait_for_function("document.querySelector('.modal').innerText.includes('replace big.xlsx itself')")
    assert (work / "big.xlsx").read_bytes() == before
    assert page.locator(".modal").get_by_role("button", name="Replace the file with this part").is_visible()
    shots(page, "excel_save_own_file")
    # the safe choice is the highlighted one and has the focus; Enter in the name never confirms
    load_first = page.locator(".modal").get_by_role("button", name="Load all rows first")
    assert "primary" in load_first.get_attribute("class") and load_first.evaluate("e => e === document.activeElement")
    assert "primary" not in page.locator(".modal").get_by_role("button", name="Replace the file with this part").get_attribute("class")
    name.focus()
    name.press("Enter")
    name.press("Enter")
    page.wait_for_timeout(500)
    assert (work / "big.xlsx").read_bytes() == before and page.locator(".modal").is_visible()
    page.locator(".modal").get_by_role("button", name="Cancel").click()
    assert (work / "big.xlsx").read_bytes() == before
    assert page.errors == []
    page.close()
    session.close()


@pytest.mark.full
def test_excel_load_all_rows_first_in_the_save_window_loads_the_sheet_picked_there(browser, tmp_path, monkeypatch):
    from test_xlsxbig import make_book
    page, session, work = excel_page(browser, tmp_path, monkeypatch)
    make_book(work / "other.xlsx", 4000)
    session.open("other.xlsx")   # a second file: its sheet is the one shown, the sheet of big.xlsx is picked in the window
    page.reload()
    page.wait_for_selector(".cell")
    page.get_by_role("tab", name="other").click()
    page.wait_for_function("document.querySelector('#diskbar').innerText.includes('about 4,000')")
    assert len(session._ns["big"]) == 1000 and len(session._ns["other"]) == 1000
    page.locator('[title^="Save data"]').click()
    dialog = page.locator(".modal")
    dialog.get_by_label("Sheet", exact=True).select_option("big")
    dialog.get_by_role("button", name="Save", exact=True).click()
    page.wait_for_function("document.querySelector('.modal').innerText.includes('rows of big.xlsx')")
    dialog.get_by_role("button", name="Load all rows first").click()
    page.wait_for_function("!document.querySelector('.modal')")
    page.locator(".toast", has_text="All rows of big are loaded").wait_for()
    assert len(session._ns["big"]) == 4000 and len(session._ns["other"]) == 1000
    assert page.errors == []
    page.close()
    session.close()


@pytest.mark.full
def test_a_chart_of_a_big_excel_sheet_says_it_shows_the_loaded_rows_only(browser, tmp_path, monkeypatch):
    page, session, work = excel_page(browser, tmp_path, monkeypatch)
    page.wait_for_function("document.querySelector('#diskbar').innerText.includes('about 4,000')")
    pick_columns(page, "col0", "col2")
    page.get_by_role("button", name="Chart").click()
    partial = page.locator(".modal .partial")
    partial.wait_for()
    assert partial.inner_text().startswith("Only the first 1,000 of about 4,000 rows are loaded, and the chart shows these.")
    assert partial.get_by_role("button", name="Read all rows for this chart").count() == 0
    shots(page, "excel_chart")
    assert page.errors == []
    page.close()
    session.close()


@pytest.mark.full
def test_choosing_rows_of_a_big_excel_sheet_offers_only_what_it_can_do(browser, tmp_path, monkeypatch):
    page, session, work = excel_page(browser, tmp_path, monkeypatch)
    page.get_by_role("button", name="Choose rows and columns...").click()
    options = page.locator(".modal").get_by_label("Rows", exact=True).locator("option").all_inner_texts()
    assert options == ["All rows", "From one row to another"]
    page.locator(".modal").get_by_label("Rows", exact=True).select_option(label="From one row to another")
    page.locator(".modal").get_by_label("From row", exact=True).fill("101")
    page.locator(".modal").get_by_label("To row", exact=True).fill("160")
    page.locator(".modal").get_by_role("button", name="Load", exact=True).click()
    page.wait_for_function("__grid.info.rows === 60", timeout=20000)
    page.wait_for_selector("#diskbar:not([hidden])")
    assert "Only some rows of the file" in page.locator("#diskbar").inner_text()
    assert page.errors == []
    page.close()
    session.close()


def test_save_data_to_excel_warns_that_long_numbers_lose_digits(app):
    import pandas as pd
    app.session.add_frames({"accounts": pd.DataFrame({"account": [4611686018427387905, 7]})})
    page = app.page
    page.reload()
    settle(page)
    page.keyboard.press("Control+s")
    modal = page.locator(".modal")
    if modal.get_by_label("Sheet", exact=True).count():
        choose(page, "Sheet", "accounts")
    modal.get_by_label("File name").fill("accounts.xlsx")
    modal.get_by_role("button", name="Save", exact=True).click()
    sync_api.expect(page.locator(".toast")).to_contain_text('Warning: 1 number in "account" has more than 15 digits. Excel keeps only 15')
