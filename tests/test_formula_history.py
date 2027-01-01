"""Tests for collapsing repeated consecutive formula edits into an expandable history step."""
from test_browser import app, browser, idle, until  # noqa: F401 (app and browser are fixtures)


def _set_col_formula(app, col_index, formula):
    app.session.add_op("set_column", "sales", {"col": col_index, "formula": formula})


def _col_index(app, name):
    return [c["name"] for c in app.session.state()["sheets"][0]["columns"]].index(name)


def test_consecutive_formula_edits_collapse_and_expand(app):
    page = app.page
    app.session.add_op("add_column", "sales", {"name": "total", "formula": "=price * quantity"})
    col_i = _col_index(app, "total")
    _set_col_formula(app, col_i, "=price * quantity * 1.1")
    _set_col_formula(app, col_i, "=price * quantity * 1.2")
    page.reload()
    idle(page)

    steps = app.session.state()["steps"]
    assert len(steps) == 4  # load + 3 formula steps

    # Only 2 step cards should be visible in the Steps list: load + collapsed total card.
    cards = page.locator(".nc.step")
    assert cards.count() == 2
    latest = cards.nth(1)
    assert "1.2" in latest.locator("pre.code").first.inner_text()

    toggle = latest.locator(".fx-hist-toggle")
    assert toggle.is_visible()
    assert toggle.get_attribute("aria-expanded") == "false"
    assert "History (3)" in toggle.inner_text()
    assert "2 earlier" in toggle.inner_text()
    assert latest.locator(".fx-hist-list").count() == 0

    # Expand history and verify earlier versions are shown newest-to-oldest (#2 then #1).
    toggle.click()
    assert toggle.get_attribute("aria-expanded") == "true"
    items = latest.locator(".fx-hist-item")
    assert items.count() == 2
    assert "#2" in items.nth(0).locator(".fx-hist-ver").inner_text()
    assert "1.1" in items.nth(0).locator(".fx-hist-formula").inner_text()
    assert "#1" in items.nth(1).locator(".fx-hist-ver").inner_text()
    assert "price * quantity" in items.nth(1).locator(".fx-hist-formula").inner_text()

    # Adding another consecutive edit through the UI preserves expanded state across re-render.
    nb_input = page.locator("textarea.nb-input")
    nb_input.fill('# fx sales "total" =price * quantity * 1.3\nsales["total"] = sales["price"] * sales["quantity"] * 1.3')
    nb_input.press("Shift+Enter")
    until(page, lambda: page.locator(".nc.step .fx-hist-toggle").count() == 1
          and "History (4)" in page.locator(".nc.step .fx-hist-toggle").inner_text())
    assert page.locator(".nc.step .fx-hist-toggle").get_attribute("aria-expanded") == "true"
    assert page.locator(".nc.step .fx-hist-item").count() == 3


def test_jump_to_earlier_version_auto_expands_and_shows_cursor(app):
    page = app.page
    app.session.add_op("add_column", "sales", {"name": "total", "formula": "=price * quantity"})
    col_i = _col_index(app, "total")
    _set_col_formula(app, col_i, "=price * quantity * 1.1")
    _set_col_formula(app, col_i, "=price * quantity * 1.2")
    page.reload()
    idle(page)

    toggle = page.locator(".fx-hist-toggle")
    toggle.click()
    # Jump to version #1 (step index 1 -> cursor 2).
    page.locator(".fx-hist-item").nth(1).get_by_role("button", name="Jump").click()
    until(page, lambda: app.session.state()["cursor"] == 2)

    # Marker must still be visible and group stays expanded with current version highlighted.
    assert page.locator(".tl-marker").count() == 1
    assert page.locator(".tl-marker").is_visible()
    assert page.locator(".fx-hist-toggle").get_attribute("aria-expanded") == "true"
    cur = page.locator(".fx-hist-item.is-current")
    assert cur.count() == 1
    assert "#1" in cur.locator(".fx-hist-ver").inner_text()
    assert "Current" in cur.inner_text()

    # Even after a full reload while cursor is inside the group, it auto-expands.
    page.reload()
    idle(page)
    assert page.locator(".fx-hist-toggle").get_attribute("aria-expanded") == "true"
    assert page.locator(".fx-hist-item.is-current").count() == 1
    assert page.locator(".tl-marker").is_visible()


def test_non_consecutive_and_switched_off_steps_not_collapsed(app):
    page = app.page
    app.session.add_op("add_column", "sales", {"name": "total", "formula": "=price * quantity"})
    col_i = _col_index(app, "total")
    # Interrupting step between formula edits prevents collapsing across it.
    app.session.add_code("note = 1")
    _set_col_formula(app, col_i, "=price * quantity * 2")
    _set_col_formula(app, col_i, "=price * quantity * 3")
    page.reload()
    idle(page)

    # Cards: load, add total, note=1, collapsed (total*2, total*3) -> 4 cards.
    assert page.locator(".nc.step").count() == 4
    assert page.locator(".fx-hist-toggle").count() == 1
    assert "History (2)" in page.locator(".fx-hist-toggle").inner_text()

    # Switching off one of the steps in the run breaks collapsing so it stays visible.
    steps = app.session.state()["steps"]
    app.session.step_off(steps[-2]["id"], off=True)
    page.reload()
    idle(page)
    assert page.locator(".fx-hist-toggle").count() == 0
    assert page.locator(".nc.step").count() == 5


def test_value_formulas_collapse_and_dark_theme_renders(app):
    page = app.page
    # Two consecutive value formula steps on the same value.
    app.session.add_op("set_value", "sales", {"name": "avg_p", "formula": "=AVERAGE(price)"})
    app.session.add_op("set_value", "sales", {"name": "avg_p", "formula": "=MEDIAN(price)"})
    page.reload()
    idle(page)

    assert page.locator(".nc.step").count() == 2
    toggle = page.locator(".fx-hist-toggle")
    assert "History (2)" in toggle.inner_text()
    assert toggle.get_attribute("aria-expanded") == "false"

    # Triggering dark theme keeps toggle visible and readable.
    page.evaluate("document.documentElement.dataset.theme = 'dark'")
    assert toggle.is_visible()
    toggle.click()
    earlier_id = app.session.state()["steps"][1]["id"]
    item = page.locator(f'.fx-hist-item[data-id="{earlier_id}"]')
    assert item.is_visible()
    assert "AVERAGE(price)" in item.locator(".fx-hist-formula").inner_text()
    page.evaluate("document.documentElement.dataset.theme = 'light'")


def test_filter_matches_earlier_version_in_collapsed_group(app):
    page = app.page
    # Need > 12 steps for the step filter input to appear.
    for i in range(11):
        app.session.add_code(f"x_{i} = {i}")
    app.session.add_op("add_column", "sales", {"name": "total", "formula": "=price * quantity"})
    col_i = _col_index(app, "total")
    _set_col_formula(app, col_i, "=price * 777")
    _set_col_formula(app, col_i, "=price * 888")
    page.reload()
    idle(page)

    f = page.locator(".step-find")
    f.wait_for()
    f.fill("777")
    # The collapsed card for total must remain visible because an earlier version contains "777".
    visible_cards = page.locator(".nc.step:not([hidden])")
    assert visible_cards.count() == 1
    assert "888" in visible_cards.first.locator("pre.code").first.inner_text()
