"""Everyday workflows that went wrong once: typing and switching, dialogs, shortcuts while typing, pasting. The variants are in
full/test_more_browser_workflows.py."""
from test_browser import app, browser, idle, paste, pick, until  # noqa: F401 (app and browser are fixtures)

# The buttons of the open window that a message lies over
COVERED = """() => { const all = (q) => [...document.querySelectorAll(q)];
  const hit = (a, b) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
  return all('.modal-foot .btn, .modal-head .tbtn').filter((el) => all('.toasts > *').some((t) => hit(el.getBoundingClientRect(), t.getBoundingClientRect()))).map((el) => el.textContent || el.ariaLabel) }"""


def add_blank_sheet(app):
    """A second, blank sheet called "sheet"; it is the one shown afterwards."""
    app.page.get_by_role("button", name="Add a sheet").click()
    pick(app.page, "New blank sheet")
    modal = app.page.locator(".modal")
    modal.locator(".modal-foot .primary").click()
    modal.wait_for(state="detached")
    idle(app.page)


def tab(app, name):
    return app.page.get_by_role("tab", name=name, exact=True)


def test_messages_do_not_cover_the_buttons_of_a_dialog(app):
    page = app.page
    for r in (0, 1):  # two steps: the line about the step, and the message about the second
        app.click(r, 4)
        page.keyboard.press("Delete")
        idle(page)
    page.keyboard.press("Control+z")
    page.locator(".toast").wait_for()
    for entry, title in (("Random sample", "Random sample"), ("Pivot", "Pivot table")):
        page.get_by_role("button", name="Analyze", exact=True).click()
        pick(page, entry)
        page.locator(".modal h2", has_text=title).wait_for()
        page.locator(".modal .pv-code *").first.wait_for()  # the preview makes the window grow
        assert page.locator(".toasts > *").count() >= 1
        assert page.evaluate(COVERED) == [], title
        page.keyboard.press("Escape")


def test_what_was_typed_is_kept_when_another_sheet_tab_is_clicked(app):
    add_blank_sheet(app)
    app.click(0, 0)
    app.page.keyboard.type("kept")
    tab(app, "sales").click()  # press and release at once, as a tap on a touchpad does
    idle(app.page)
    assert app.session["sheet"].iloc[0, 0] == "kept"
    assert tab(app, "sales").get_attribute("aria-selected") is not None


def test_enter_pressed_twice_in_a_dialog_applies_it_once(app):
    page = app.page
    page.get_by_role("button", name="Analyze", exact=True).click()
    pick(page, "Random sample")
    page.locator(".modal .pv-code *").first.wait_for()
    page.keyboard.press("Enter")
    page.keyboard.press("Enter")
    page.locator(".modal").wait_for(state="detached")
    app.steps(2)
    assert len(app.session.state()["steps"]) == 2  # the file and one sample


def test_ctrl_s_while_typing_in_a_cell_saves_what_was_typed(app, tmp_path):
    page = app.page
    app.click(0, 1)
    page.keyboard.type("Typed")
    page.keyboard.press("Control+s")
    name = page.locator(".modal").get_by_label("File name", exact=True)
    name.fill("out.csv")
    name.press("Enter")
    page.locator(".modal").wait_for(state="detached")
    assert (tmp_path / "out.csv").read_text().splitlines()[1].split(",")[1] == "Typed"


def test_pasting_more_columns_than_fit_says_that_some_were_left_out(app):
    app.click(0, 6)  # the last column
    paste(app.page, "0.5\ttoo\twide\n0.25\ttoo\twide")
    app.page.get_by_role("alert").filter(has_text="2 columns did not fit").wait_for()
    assert list(app.session["sales"]["discount"][:2]) == [0.5, 0.25]


def test_enter_in_the_save_dialog_waits_for_the_folder(app, tmp_path):
    page = app.page
    held = []
    page.route("**/api/ls", held.append)  # a slow drive: the listing is not back yet
    page.keyboard.press("Control+s")
    name = page.locator(".modal").get_by_label("File name", exact=True)
    name.fill("out.csv")
    until(page, lambda: held)
    name.press("Enter")
    for route in held:
        route.continue_()
    page.unroute("**/api/ls")
    page.locator(".modal").wait_for(state="detached")
    assert (tmp_path / "out.csv").exists()
