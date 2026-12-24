"""Full suite only: commands of the menus that no other browser test carries out."""

from test_browser import app, browser, idle, open_reshape, pick, reload  # noqa: F401  (app and browser are fixtures)


def _apply_dialog(app):
    app.page.locator(".modal-foot .btn.primary").click()
    app.page.wait_for_selector(".modal", state="detached")
    idle(app.page)


def test_split_a_column_from_the_clean_menu(app):
    page = app.page
    app.session.add_code('people = pd.DataFrame({"name": ["Ada Lovelace", "Alan Turing", "Grace Hopper"]})')
    reload(app)
    page.locator(".tab", has_text="people").click()
    page.wait_for_function("__grid.info.name === 'people' && __grid.getCell(0, 0) !== undefined")
    app.click(0, 0)
    page.get_by_role("button", name="Clean").click()
    pick(page, "Split a column")
    page.locator(".modal").get_by_label("Separator").fill(" ")
    page.locator(".modal .rtable").wait_for()
    _apply_dialog(app)
    assert app.session.state()["steps"][-1]["op"] == "split_column"
    words = app.session["people"].astype(str).values.tolist()
    assert any("Ada" in r and "Lovelace" in r for r in words), words


def test_count_values_makes_a_sheet_of_the_counts(app):
    page = app.page
    app.header("region").click()
    open_reshape(page, "Count values")
    _apply_dialog(app)
    step = app.session.state()["steps"][-1]
    assert step["op"] == "value_counts" and len(app.session.state()["sheets"]) == 2
    counts = app.session[app.session.state()["sheets"][-1]["name"]]
    assert counts.select_dtypes("number").iloc[:, 0].sum() == len(app.session["sales"])  # the blanks are counted too


def test_fill_down_copies_the_top_cell_of_the_selection(app):
    page = app.page
    app.click(0, 1)
    page.keyboard.press("Shift+ArrowDown")
    page.keyboard.press("Shift+ArrowDown")
    app.click(2, 1, button="right")
    pick(page, "Fill down")
    app.steps(2)
    assert app.session["sales"]["region"].iloc[:3].nunique() == 1


def test_duplicate_a_column_from_its_menu(app):
    page = app.page
    app.header("price").click(button="right")
    pick(page, "Duplicate")
    app.steps(2)
    df = app.session["sales"]
    assert len(df.columns) == 8 and df.iloc[:, 4].equals(df.iloc[:, 5])
