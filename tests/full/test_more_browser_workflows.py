"""More workflows across the grid, sheets, dialogs, the code panel and files."""
import pytest

from test_browser import app, browser, idle, paste, pick, settle, until  # noqa: F401
from test_more_browser import add_blank_sheet, tab


def steps(app):
    idle(app.page)
    return [s["label"] for s in app.session.state()["steps"]][1:]


def closed(app):
    app.page.locator(".modal").wait_for(state="detached")
    idle(app.page)


@pytest.mark.parametrize("delay", [0, 80])
def test_the_formula_bar_is_kept_too_and_the_view_switches(app, delay):
    add_blank_sheet(app)
    tab(app, "sales").click()
    app.click(0, 1)
    app.page.locator(".finput").click()
    app.page.locator(".finput").fill("FromBar")
    tab(app, "sheet").click(delay=delay)
    idle(app.page)
    assert app.session["sales"].iloc[0, 1] == "FromBar"
    assert tab(app, "sheet").get_attribute("aria-selected") is not None
    assert app.page.evaluate("__grid.info.name") == "sheet"


def test_escape_still_cancels_before_switching_sheets(app):
    add_blank_sheet(app)
    app.click(0, 0)
    app.page.keyboard.type("no")
    app.page.keyboard.press("Escape")
    tab(app, "sales").click()
    assert len(steps(app)) == 1  # only the new sheet


def test_ctrl_s_and_ctrl_o_from_the_find_box_and_over_a_dialog(app):
    page = app.page
    page.evaluate("""() => { window.__left = [];
      window.addEventListener('keydown', (e) => { if (e.ctrlKey && 'so'.includes(e.key)) setTimeout(() => __left.push(e.defaultPrevented)) }, true) }""")
    for key, title in (("Control+s", "Save data"), ("Control+o", "Open")):
        page.keyboard.press("Control+f")
        page.keyboard.press(key)
        page.locator(".modal h2", has_text=title).wait_for()
        page.keyboard.press(key)  # again, over the dialog: nothing more, and not the browser's own
        assert page.locator(".modal").count() == 1
        page.keyboard.press("Escape")
        page.keyboard.press("Escape")
    until(page, lambda: page.evaluate("__left.length") == 4)
    assert page.evaluate("__left") == [True] * 4


@pytest.mark.parametrize("where", ["the box below the steps", "a new step in the list"])
def test_shift_enter_pressed_twice_runs_the_code_once(app, where):
    page = app.page
    if where == "a new step in the list":
        page.get_by_role("button", name="Step menu: ", exact=False).first.click()
        pick(page, "Insert after")
        box = page.locator(".nb-inline-input")
    else:
        box = page.locator(".nb-input")
    box.fill("sales = sales.iloc[1:]")
    box.press("Shift+Enter")
    page.keyboard.press("Shift+Enter")
    idle(page)
    assert len(app.session["sales"]) == 1199


def test_a_held_enter_does_not_overwrite_a_file(app, tmp_path):
    page = app.page
    (tmp_path / "out.csv").write_text("precious")
    page.keyboard.press("Control+s")
    name = page.locator(".modal").get_by_label("File name", exact=True)
    name.fill("out.csv")
    page.keyboard.down("Enter")
    page.locator(".modal .form-error", has_text="already exists").wait_for()
    for _ in range(3):
        page.keyboard.down("Enter")  # key repeat
    page.keyboard.up("Enter")
    idle(page)
    assert (tmp_path / "out.csv").read_text() == "precious"
    page.locator(".modal").get_by_role("button", name="Replace").click()
    closed(app)
    assert (tmp_path / "out.csv").read_text().startswith("date,region")


def test_enter_twice_in_the_open_dialog_opens_the_file_once(app, tmp_path):
    (tmp_path / "other.csv").write_text("a,b\n1,2\n")
    app.page.keyboard.press("Control+o")
    name = app.page.locator(".modal").get_by_label("File", exact=True)
    name.fill("other.csv")
    name.press("Enter")
    app.page.keyboard.press("Enter")
    closed(app)
    assert [s["name"] for s in app.session.state()["sheets"]] == ["sales", "other"]


def test_the_find_count_of_one_sheet_is_not_shown_for_another(app):
    page = app.page
    add_blank_sheet(app)
    tab(app, "sales").click()
    app.click(0, 0)
    page.keyboard.press("Control+f")
    page.keyboard.type("North")
    page.locator(".find-count", has_text=" of ").wait_for()
    tab(app, "sheet").click()
    assert page.locator(".find-count").inner_text() == ""
    page.locator(".find-input").press("Enter")
    page.locator(".find-count", has_text="No matches").wait_for()


def test_a_cell_with_quotes_and_a_line_break_survives_copy_and_cut(app):
    page = app.page
    app.click(0, 1)
    page.keyboard.type('a "q"')
    page.keyboard.press("Alt+Enter")
    page.keyboard.type("b")
    page.keyboard.press("Enter")
    page.wait_for_function("(v) => __grid.rawValue(0, 1) === v", arg='a "q"\nb')  # the grid shows the new value
    app.click(0, 1)
    page.keyboard.press("Control+x")
    idle(page)
    app.click(3, 1)
    page.keyboard.press("Control+v")
    idle(page)
    region = app.session["sales"]["region"]
    assert region.isna()[0] and region[3] == 'a "q"\nb' and len(region) == 1200


def test_a_paste_below_the_last_row_adds_rows(app):
    app.click(0, 0)
    app.page.keyboard.press("Control+End")
    app.page.keyboard.press("Home")
    paste(app.page, "2025-01-01\tA\n2025-01-02\tB\n2025-01-03\tC")
    app.page.wait_for_function("() => __grid.rows === 1202")
    idle(app.page)
    assert list(app.session["sales"]["region"][-3:]) == ["A", "B", "C"]
    assert app.sel == (1199, 0, 1201, 1)


def test_an_edit_at_an_earlier_step_goes_in_there_and_undoes_alone(app):
    page = app.page
    app.click(0, 1)
    page.keyboard.type("First")
    page.keyboard.press("Enter")
    app.steps(2)
    page.keyboard.press("Alt+Shift+S")
    page.locator(".modal .pv-code *").first.wait_for()
    page.locator(".modal-foot .primary").click()
    closed(app)
    page.keyboard.press("Alt+ArrowLeft")
    page.locator(".tl-bar", has_text="New steps are inserted here").wait_for()
    idle(page)
    app.click(1, 1)
    page.keyboard.type("Middle")
    page.keyboard.press("Enter")
    app.steps(4)
    assert [s.split()[0] for s in steps(app)] == ["Edit", "Edit", "Sort"]
    page.keyboard.press("Control+z")
    idle(page)
    assert [s.split()[0] for s in steps(app)] == ["Edit", "Sort"]
    page.keyboard.press("Control+y")
    idle(page)
    assert [s.split()[0] for s in steps(app)] == ["Edit", "Edit", "Sort"]
    assert "Middle" in set(app.session["sales"]["region"]) or app.session.state()["at_end"] is False


def test_an_edit_in_a_filtered_sheet_stays_when_the_filter_is_removed(app):
    page = app.page
    app.click(0, 1)
    page.keyboard.press("Alt+ArrowDown")
    page.locator(".popover").get_by_text("North", exact=True).click()
    page.locator(".popover").get_by_role("button", name="Apply").click()
    page.locator("#filterbar", has_text="region").wait_for()
    idle(page)
    app.click(0, 1)
    page.keyboard.type("Edited")
    page.keyboard.press("Enter")
    idle(page)
    page.locator(".chip-x").click()
    idle(page)
    region = app.session["sales"]["region"]
    assert len(region) == 1200 and (region == "Edited").sum() == 1 and (region == "North").sum() == 406


def test_duplicating_a_sheet_and_undoing_it_keeps_the_tabs_right(app):
    page = app.page
    tab(app, "sales").click(button="right")
    pick(page, "Duplicate")
    page.locator(".modal-foot .primary").click()
    closed(app)
    names = lambda: [s["name"] for s in app.session.state()["sheets"]]
    assert len(names()) == 2 and tab(app, names()[1]).get_attribute("aria-selected") is not None
    page.keyboard.press("Control+z")
    idle(page)
    assert names() == ["sales"] and tab(app, "sales").get_attribute("aria-selected") is not None
    page.keyboard.press("Control+y")
    idle(page)
    assert len(names()) == 2


def test_renaming_to_a_taken_name_says_so_and_escape_leaves_it(app):
    page = app.page
    app.header("region").dblclick()
    page.keyboard.type("price")
    page.keyboard.press("Enter")
    page.get_by_role("alert").filter(has_text="already a column").wait_for()
    app.header("region").dblclick()
    page.keyboard.type("zzz")
    page.keyboard.press("Escape")
    assert list(app.session["sales"].columns)[1] == "region" and steps(app) == []
