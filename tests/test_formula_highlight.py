"""Formula syntax highlighting in the formula bar, cell editor, and `# fx` step lines."""

from test_browser import app, browser, idle, reload  # noqa: F401 (fixtures)


def _tokens(page, expr, opts=None):
    return page.evaluate(
        """async ([expr, opts]) => {
            const { highlightFormula } = await import('/static/formula.js');
            const frag = highlightFormula(expr, opts === null ? undefined : opts);
            const out = [];
            for (const node of frag.childNodes) {
                if (node.nodeType === 1) out.push(node.className + ':' + node.textContent);
                else out.push('plain:' + node.textContent);
            }
            return out;
        }""",
        [expr, opts],
    )


def _nb_tokens(page, code):
    return page.evaluate(
        """async (code) => {
            const { highlight } = await import('/static/notebook.js');
            const frag = highlight(code);
            const out = [];
            for (const node of frag.childNodes) {
                if (node.nodeType === 1) {
                    if (node.className === 't-fx-formula') {
                        const inner = [...node.childNodes].map((c) => (c.nodeType === 1 ? c.className : 'plain') + ':' + c.textContent);
                        out.push(['t-fx-formula', inner]);
                    } else {
                        out.push(node.className + ':' + node.textContent);
                    }
                } else {
                    out.push('plain:' + node.textContent);
                }
            }
            return out;
        }""",
        code,
    )


def test_highlight_formula_tokens(app):
    page = app.page

    # Strings with escaped quotes, $values, bracketed & bare columns, numbers (int, float, scientific), functions, booleans, operators
    toks = _tokens(
        page,
        '=IF(price >= $limit, [unit price] * 2.5e-2, "say ""hi""")',
        ["price", "unit price"],
    )
    assert "f-op:=" in toks
    assert "t-fn:IF" in toks
    assert "f-op:(" in toks
    assert "f-col:price" in toks
    assert "f-op:>=" in toks
    assert "f-val:$limit" in toks
    assert "f-op:," in toks
    assert "f-col:[unit price]" in toks
    assert "f-op:*" in toks
    assert "t-num:2.5e-2" in toks
    assert 't-str:"say ""hi"""' in toks
    assert "f-op:)" in toks

    # Sheet-qualified references: bracketed and dotted
    toks = _tokens(page, "=sales[price] + other.tax", [])
    assert "f-sheet:sales" in toks
    assert "f-col:[price]" in toks
    assert "f-op:+" in toks
    assert "f-sheet:other" in toks
    assert "f-op:." in toks
    assert "f-col:tax" in toks

    # Booleans (case-insensitive) as keywords, unless followed by '('
    toks = _tokens(page, "=IF(TRUE, false, TRUE(1))", [])
    assert "t-kw:TRUE" in toks
    assert "t-kw:false" in toks
    assert "t-fn:TRUE" in toks

    # Multi-char and single-char operators
    toks = _tokens(page, "=a<>b!=c<=d>=e<f>g+h-i/j^k&l:m", [])
    for op in ("=", "<>", "!=", "<=", ">=", "<", ">", "+", "-", "/", "^", "&", ":"):
        assert f"f-op:{op}" in toks

    # Non-formula text stays plain
    assert _tokens(page, "plain text", []) == ["plain:plain text"]

    # Array / Set / object opts and safety (no HTML injection)
    toks = _tokens(page, '=a + "<img src=x onerror=alert(1)>"', ["a"])
    assert "f-col:a" in toks
    assert 't-str:"<img src=x onerror=alert(1)>"' in toks


def test_notebook_highlights_fx_markers_and_comments(app):
    page = app.page

    # Column formula marker
    out = _nb_tokens(page, '# fx sales "total" =IF(price > $limit, quantity * 2.5, "no")\nsales["total"] = 1')
    assert out[0] == 't-fx-prefix:# fx sales "total" '
    assert out[1][0] == "t-fx-formula"
    inner = out[1][1]
    assert "f-op:=" in inner
    assert "t-fn:IF" in inner
    assert "f-col:price" in inner
    assert "f-op:>" in inner
    assert "f-val:$limit" in inner
    assert "f-col:quantity" in inner
    assert "t-num:2.5" in inner
    assert 't-str:"no"' in inner

    # Value formula marker (unquoted name)
    out = _nb_tokens(page, "# fx sales avg_price =AVERAGE(price)")
    assert out[0] == "t-fx-prefix:# fx sales avg_price "
    assert out[1][0] == "t-fx-formula"
    assert "t-fn:AVERAGE" in out[1][1]
    assert "f-col:price" in out[1][1]

    # Sheet-qualified refs inside # fx
    out = _nb_tokens(page, '# fx sales "cross" =sales[price] + other.tax')
    assert out[0] == 't-fx-prefix:# fx sales "cross" '
    assert "f-sheet:sales" in out[1][1]
    assert "f-col:[price]" in out[1][1]
    assert "f-sheet:other" in out[1][1]
    assert "f-col:tax" in out[1][1]

    # Frozen marker
    out = _nb_tokens(page, '# fx churn "income_missing" frozen')
    assert out == ['t-fx-prefix:# fx churn "income_missing" ', "t-fx-frozen:frozen"]

    # Regular comment stays t-com
    out = _nb_tokens(page, "# regular comment = not a formula")
    assert out == ["t-com:# regular comment = not a formula"]


def test_fx_step_highlighting_in_panel_and_editor(app):
    page = app.page
    app.session.add_op("set_value", "sales", {"name": "limit", "formula": "=100"})
    app.session.add_op("add_column", "sales", {"name": "flagged", "formula": "=IF(price > $limit, TRUE, FALSE)"})
    reload(app)

    # Read-only code block in the Steps panel
    step_code = page.locator(".nc.step pre.code").last
    step_code.wait_for()
    assert step_code.locator(".t-fx-prefix").text_content().startswith("# fx sales ")
    formula_tokens = step_code.evaluate(
        "(el) => [...el.querySelectorAll('.t-fx-formula span')].map((s) => s.className + ':' + s.textContent)"
    )
    assert "t-fn:IF" in formula_tokens
    assert "f-col:price" in formula_tokens
    assert "f-op:>" in formula_tokens
    assert "f-val:$limit" in formula_tokens
    assert "t-kw:TRUE" in formula_tokens
    assert "t-kw:FALSE" in formula_tokens

    # Clicking the code block opens the editable textarea whose .hl-under also highlights # fx
    step_code.click()
    under = page.locator(".nc.step .hl-under").last
    under.wait_for()
    assert under.locator(".t-fx-prefix").count() >= 1
    assert under.locator(".t-fx-formula .t-fn").first.text_content() == "IF"
    assert under.locator(".t-fx-formula .t-kw").count() == 2

    # Overlay alignment in both light and dark themes (booleans & operators must not shift width)
    page.keyboard.press("Escape")
    app.click(2, 3)
    page.keyboard.type("=IF(price >= 10, TRUE, FALSE)")
    page.wait_for_function("document.querySelector('.fl-under .t-kw')")
    for theme in ("light", "dark"):
        page.evaluate(f"document.documentElement.dataset.theme = '{theme}'")
        a, b = page.evaluate("[document.querySelector('.fl-under').scrollWidth, document.querySelector('.finput').scrollWidth]")
        assert abs(a - b) <= 2, f"{theme}: {a} vs {b}"
        assert page.evaluate("getComputedStyle(document.querySelector('.fl-under .t-kw')).fontWeight") == "400"
        assert page.evaluate("getComputedStyle(document.querySelector('.g-editor-under .t-kw')).fontWeight") == "400"
    page.keyboard.press("Escape")
    idle(app.page)
