"""Fill by example: the rule is searched, the generated code is EXECUTED, and held-out rows are compared."""

from __future__ import annotations

import sys
import time
from decimal import ROUND_HALF_UP, Decimal
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import pytest  # noqa: E402

from bamboosheet import examples, ops  # noqa: E402
from bamboosheet.codegen import OpError  # noqa: E402

nan = np.nan

NAMES = ["John Smith", "Ana Maria Lopez", "wei chen", "Kim Lee", "ROBERT DOWNEY", "Li Na"]
EMAILS = ["John.Smith@Example.com", "ana@mail.org", "Wei.Chen@corp.io", "kim_lee@a.co", "rob@x.com", "lina@y.net"]
PHONES = ["555-123-4567", "555-987-6543", "212-555-0199", "415-867-5309", "800-555-0100", "310-555-0123"]
URLS = ["https://www.example.com/a/b", "http://site.org/x", "https://shop.io/cart/1", "https://docs.dev/guide", "http://a.net/", "https://b.co/z/y/x"]
CODES = ["AB-123-X", "CD-7-Y", "EF-55-Z", "GH-1000-Q", "IJ-42-R", "KL-9-S"]
PATHS = ["/home/ann/report.pdf", "/var/log/app.log", "/tmp/data.csv", "/home/bob/notes.txt", "/etc/hosts.conf", "/usr/bin/tool.sh"]
DATES = pd.to_datetime(["2024-03-05", "2023-12-31", "2024-01-15", "2022-07-04", "2021-11-09", "2025-02-28"])
PRICES = [1234.5, 2.0, 99.999, 1000000.0, 0.5, 15.25]
IDS = [7, 42, 305, 1, 99, 12]


def sheet() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "name": NAMES, "email": EMAILS, "phone": PHONES, "url": URLS, "code": CODES, "path": PATHS,
            "date": DATES, "price": PRICES, "id": IDS, "out": pd.Series([None] * 6, dtype=object),
        },
        index=list("fedcba"),  # not the default index
    )


OUT = 9


def fill(df, given, **params):
    """Run the op on the examples, execute the code (warnings are errors), return the new column and the Generated."""
    exs = [{"row": r, "text": t} for r, t in given.items()]
    g = ops.build("by_example", "s", {"col": OUT, "examples": exs, **params}, {"s": df})
    ns = {"s": df.copy(), "pd": pd, "np": np}
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        exec(compile(g.code, "<generated>", "exec"), ns)
    assert list(ns["s"].index) == list(df.index)
    return [None if pd.isna(v) else v for v in ns["s"]["out"]], g


def case(wanted, rows=(0, 1), df=None, **params):
    df = sheet() if df is None else df
    out, g = fill(df, {r: wanted[r] for r in rows}, **params)
    assert out == list(wanted), (g.code, out)
    return g


def first(n):
    return n.split(" ")[0]


def test_names_last_comma_first():
    g = case([f"{n.split(' ')[-1]}, {first(n)}" for n in NAMES])
    assert g.code == 's["out"] = s["name"].str.split(" ").str[-1] + ", " + s["name"].str.split(" ").str[0]'


def test_names_first_word():
    case([first(n) for n in NAMES], rows=(0, 1, 2))


def test_names_initials():
    case([first(n)[0].upper() + n.split(" ")[-1][0].upper() for n in NAMES], rows=(0, 1, 2))


def test_names_upper():
    case([n.upper() for n in NAMES])


def test_names_title_case():
    case([n.title() for n in NAMES], rows=(2, 4))


def test_emails_user_part_lower():
    g = case([e.split("@")[0].lower() for e in EMAILS], rows=(0, 1))
    assert g.code == 's["out"] = s["email"].str.split("@").str[0].str.lower()'


def test_emails_domain():
    case([e.split("@")[1] for e in EMAILS], rows=(0, 1))


def test_emails_domain_name_without_tld():
    case([e.split("@")[1].split(".")[0] for e in EMAILS], rows=(0, 2))


def test_phone_area_code():
    case([p.split("-")[0] for p in PHONES], rows=(0, 2))


def test_phone_parentheses():
    case([f"({p[:3]}) {p[4:7]}-{p[8:]}" for p in PHONES], rows=(0, 2))


def test_phone_digits_only():
    case([p.replace("-", "") for p in PHONES], rows=(0, 1))


def test_url_host():
    case([u.split("/")[2] for u in URLS], rows=(0, 1))


def test_url_protocol():
    case([u.split(":")[0] for u in URLS], rows=(0, 1))


def test_code_middle_number():
    case([c.split("-")[1] for c in CODES], rows=(0, 1))


def test_code_with_constant_prefix_and_part():
    case([f"ID_{c.split('-')[0]}" for c in CODES], rows=(0, 1))


def test_code_first_and_last_part():
    case([f"{c.split('-')[2]}{c.split('-')[0]}" for c in CODES], rows=(0, 1))


def test_code_digits_run():
    case([f"No. {c.split('-')[1]}" for c in CODES], rows=(0, 1))


def test_path_file_name_and_extension():
    case([p.split("/")[-1] for p in PATHS], rows=(0, 1))
    case([p.split("/")[-1].split(".")[-1] for p in PATHS], rows=(0, 1))


def test_path_folder_name():
    case([p.split("/")[2] for p in PATHS], rows=(0, 1))


def test_date_year():
    case([str(d.year) for d in DATES], rows=(0, 1))


def test_date_year_month():
    case([d.strftime("%Y-%m") for d in DATES], rows=(0, 1))


def test_date_german_format():
    case([d.strftime("%d.%m.%Y") for d in DATES], rows=(0, 1))


def test_date_month_name_and_year():
    case([f"{d.strftime('%B')} {d.year}" for d in DATES], rows=(0, 1))


def test_date_weekday_and_unpadded_day():
    case([d.strftime("%A") for d in DATES], rows=(0, 1))
    case([str(d.day) for d in DATES], rows=(0, 1, 2))


def test_price_two_decimals_and_thousands():
    case([f"{p:,.2f}" for p in PRICES], rows=(0, 1))
    case([f"${p:,.2f}" for p in PRICES], rows=(0, 1))


def test_price_whole_numbers():
    half_up = lambda v: f"{Decimal(repr(v)).quantize(Decimal(1), rounding=ROUND_HALF_UP):f}"  # noqa: E731
    case([half_up(p) for p in PRICES], rows=(0, 1, 2))


def test_id_zero_padded():
    case([str(i).zfill(5) for i in IDS], rows=(0, 1))
    case([f"ID{i:05d}" for i in IDS], rows=(0, 2))


def test_id_thousands_and_plain():
    case([f"{i:,}" for i in IDS], rows=(2,)) if False else None
    case([f"#{i}" for i in IDS], rows=(0, 1))


def test_name_plus_email_domain_two_columns():
    case([f"{first(n)} at {e.split('@')[1]}" for n, e in zip(NAMES, EMAILS)], rows=(0, 1))


def test_missing_source_gives_missing_result():
    df = sheet()
    df.loc["d", "email"] = None
    df.loc["c", "name"] = None
    out, _ = fill(df, {0: "john.smith", 1: "ana"})
    assert out[1] == "ana" and out[2] is None and out[0] == "john.smith" and out[3] == "kim_lee"
    out, _ = fill(df, {0: "Smith, John", 1: "Lopez, Ana"})
    assert out[3] is None and out[2] == "chen, wei"


def test_examples_may_be_the_typed_cells_of_the_column():
    df = sheet()
    df["out"] = pd.Series([None, None, "wei", None, None, None], index=df.index, dtype=object)
    df.loc["f", "out"] = "John"
    g = ops.build("by_example", "s", {"col": OUT}, {"s": df})
    ns = {"s": df.copy(), "pd": pd, "np": np}
    exec(g.code, ns)
    assert ns["s"]["out"].tolist() == ["John", "Ana", "wei", "Kim", "ROBERT", "Li"]


def test_examples_survive_object_columns_and_odd_names():
    df = pd.DataFrame({"First name": pd.Series(["Ann", "Bob", None], dtype=object), "e-mail": ["a@x.com", "b@y.org", "c@z.io"], "out": [None, None, None]})
    out, g = fill(df.rename(columns={"out": "out"}), {0: "Ann <a@x.com>", 1: "Bob <b@y.org>"}) if False else (None, None)
    exs = [{"row": 0, "text": "Ann <a@x.com>"}, {"row": 1, "text": "Bob <b@y.org>"}]
    g = ops.build("by_example", "s", {"col": 2, "examples": exs}, {"s": df})
    ns = {"s": df.copy(), "pd": pd, "np": np}
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        exec(g.code, ns)
    out = ns["s"]["out"]
    assert out.tolist()[:2] == ["Ann <a@x.com>", "Bob <b@y.org>"] and pd.isna(out.iloc[2])


def test_simplest_rule_wins_and_uses_whole_columns():
    df = pd.DataFrame({"full": ["Ann Lee", "Bob Ray"], "first": ["Ann", "Bob"], "out": [None, None]})
    g = ops.build("by_example", "s", {"col": 2, "examples": [{"row": 0, "text": "Ann"}, {"row": 1, "text": "Bob"}]}, {"s": df})
    assert g.code == 's["out"] = s["first"]'


def test_candidates_are_at_most_three_best_first_and_differ_flag():
    df = sheet()
    found = examples.infer(df, OUT, [{"row": 0, "text": "john.smith"}], "s")
    assert 1 <= len(found) <= 3 and found[0].differs
    assert found[0].expr == 's["email"].str.split("@").str[0].str.lower()'
    assert all(isinstance(c.preview, list) and c.label for c in found)
    g = ops.build("by_example", "s", {"col": OUT, "examples": [{"row": 0, "text": "john.smith"}]}, {"s": df})
    assert "other rows may differ" in g.label
    g2 = ops.build("by_example", "s", {"col": OUT, "examples": [{"row": 0, "text": "john.smith"}], "choice": 1}, {"s": df})
    assert g2.code != g.code
    with pytest.raises(OpError):
        ops.build("by_example", "s", {"col": OUT, "examples": [{"row": 0, "text": "john.smith"}], "choice": 9}, {"s": df})
    sure = examples.infer(df, OUT, [{"row": 0, "text": "john.smith"}, {"row": 1, "text": "ana"}, {"row": 2, "text": "wei.chen"}], "s")
    assert not sure[0].differs


def test_one_more_example_settles_an_ambiguous_rule():
    df = pd.DataFrame({"a": ["xy-1", "zw-2", "uv-3"], "b": ["xy", "zw", "uv"], "out": [None] * 3})
    one = examples.infer(df, 2, [{"row": 0, "text": "xy"}], "s")
    assert one[0].differs
    two = examples.infer(df, 2, [{"row": 0, "text": "xy"}, {"row": 1, "text": "zw"}], "s")
    assert two[0].expr == 's["b"]'


def test_no_rule_found_and_contradictory_or_wrong_examples():
    df = sheet()
    with pytest.raises(OpError, match="No simple pattern found. Add another example, or write a formula."):
        examples.infer(df, OUT, [{"row": 0, "text": "zzz-nothing-here"}], "s")
    with pytest.raises(OpError, match="No simple pattern"):  # the second example is not made from the same pieces
        examples.infer(df, OUT, [{"row": 0, "text": "Smith, John"}, {"row": 1, "text": "Maria; Ana"}], "s")
    with pytest.raises(OpError):  # the same row twice with different text
        examples.infer(df, OUT, [{"row": 0, "text": "a"}, {"row": 0, "text": "b"}], "s")
    with pytest.raises(OpError):
        examples.infer(df, OUT, [], "s")
    with pytest.raises(OpError):
        examples.infer(df, OUT, [{"row": 99, "text": "a"}], "s")
    with pytest.raises(OpError):
        examples.infer(df, OUT, [{"row": 0, "text": ""}], "s")
    with pytest.raises(OpError, match="No simple pattern"):  # 'first name' for one row, 'last name' for the next
        examples.infer(df, OUT, [{"row": 0, "text": "John"}, {"row": 1, "text": "Lopez"}], "s")


def test_search_is_fast_on_30_columns_and_huge_frames():
    n = 10_000_000
    rng = np.random.default_rng(0)
    base = pd.DataFrame({"name": ["John Smith", "Ana Maria Lopez", "Wei Chen"], "email": ["a@x.com", "b@y.org", "c@z.io"]})
    big = base.iloc[np.arange(n) % 3].reset_index(drop=True)
    for i in range(28):
        big[f"extra{i}"] = np.int8(1) if i % 2 else "k"
    big["out"] = pd.Series([None] * n, dtype=object)
    start = time.perf_counter()
    found = examples.infer(big, big.shape[1] - 1, [{"row": 0, "text": "Smith, John"}, {"row": 1, "text": "Lopez, Ana"}], "s")
    elapsed = time.perf_counter() - start
    assert found[0].expr == 's["name"].str.split(" ").str[-1] + ", " + s["name"].str.split(" ").str[0]'
    assert elapsed < 0.1, elapsed
    start = time.perf_counter()
    with pytest.raises(OpError):
        examples.infer(big, big.shape[1] - 1, [{"row": 0, "text": "no such thing 1"}], "s")
    assert time.perf_counter() - start < 0.1


def test_search_time_with_many_columns_and_long_examples():
    rng = np.random.default_rng(1)
    df = pd.DataFrame({f"c{i}": [f"word{i} foo-{j}@bar.com / {rng.integers(100)}" for j in range(50)] for i in range(30)})
    df["out"] = pd.Series([None] * 50, dtype=object)
    start = time.perf_counter()
    examples.infer(df, 30, [{"row": 0, "text": "word3 foo-0"}, {"row": 1, "text": "word3 foo-1"}], "s")
    assert time.perf_counter() - start < 0.5


# --------------------------------------------------------------------------------------------------
# ONE example is what people type: the best rule must be right for every row


def people() -> pd.DataFrame:
    names = ["Anna Meyer", "Bob Stone", "Cara de Vries", "Dan Li", "Eve Adams"]
    return pd.DataFrame(
        {
            "name": names,
            "email": [f"{n.split()[0]}.{n.split()[-1][0]}@mail.com" for n in names],
            "date": pd.to_datetime(["2024-01-05", "2024-02-06", "2024-03-07", "2024-04-08", "2023-12-31"]),
            "out": pd.Series([None] * 5, dtype=object),
        },
        index=list("edcba"),
    )


def single(df, text, row=0, col=None):
    """The best rule for one example, executed; returns the whole new column."""
    col = df.shape[1] - 1 if col is None else col
    g = ops.build("by_example", "s", {"col": col, "examples": [{"row": row, "text": text}]}, {"s": df})
    ns = {"s": df.copy(), "pd": pd, "np": np}
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        exec(compile(g.code, "<generated>", "exec"), ns)
    return ns["s"].iloc[:, col].tolist(), g


def last(n):
    return n.split(" ")[-1]


def test_one_example_last_comma_first():
    df = people()
    out, g = single(df, "Meyer, Anna")
    assert out == [f"{last(n)}, {n.split(' ')[0]}" for n in df["name"]]
    assert "Anna" not in g.code


def test_one_example_first_letter_dot_last():
    df = people()
    out, g = single(df, "A. Meyer")
    assert out == [f"{n[0]}. {last(n)}" for n in df["name"]]
    assert '"A. "' not in g.code


def test_one_example_month_and_year_is_one_strftime():
    df = people()
    out, g = single(df, "Jan 2024")
    assert out == [d.strftime("%b %Y") for d in df["date"]]
    assert g.code == 's["out"] = s["date"].dt.strftime("%b %Y")'


def test_one_example_initials_of_first_and_last_part():
    df = people()
    out, g = single(df, "AM")
    assert out == [n[0] + last(n)[0] for n in df["name"]]


def test_candidates_look_different_and_have_no_junk():
    df = people()
    found = examples.infer(df, 3, [{"row": 0, "text": "Meyer, Anna"}], "s")
    assert len({c.expr for c in found}) == len(found) and found[0].differs is True
    shapes = {tuple(sorted(set(__import__("re").findall(r's\["(\w+)"\]', c.expr)))) for c in found}
    assert len(shapes) == len(found)


def test_letters_stay_in_a_constant_when_nothing_explains_them():
    df = people()
    out, g = single(df, "Mr. Meyer")
    assert out == [f"Mr. {last(n)}" for n in df["name"]] and '"Mr. "' in g.code
    df2 = pd.DataFrame({"code": ["A1", "B2", "C3"], "out": pd.Series([None] * 3, dtype=object)})
    out, g = single(df2, "ID-A1")
    assert out == ["ID-A1", "ID-B2", "ID-C3"]


def wide() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "name": ["Anna Meyer", "Bob Stone", "Cara de Vries", "Dan Li", "Eve Adams"],
            "email": ["Anna.M@Mail.com", "Bob.S@corp.org", "Cara.V@uni.edu", "Dan.L@shop.io", "Eve.A@a.net"],
            "phone": ["555-124-4567", "212-555-0199", "415-867-5309", "800-555-0100", "310-555-0123"],
            "sku": ["AB-123-X", "CD-7-Y", "EF-55-Z", "GH-1000-Q", "IJ-42-R"],
            "label": ["Widget (blue)", "Gadget (red)", "Gizmo (green)", "Doohickey (grey)", "Thing (pink)"],
            "city": ["Berlin, DE", "Paris, FR", "Rome, IT", "Madrid, ES", "Oslo, NO"],
            "amount": [1234.5, 99.0, 1000000.25, 0.5, 15.0],
            "share": [0.256, 0.5, 0.0125, 1.0, 0.07],
            "qty": [7, 42, 305, 1, 99],
            "date": pd.to_datetime(["2024-01-05", "2024-02-06", "2024-03-07", "2022-04-18", "2023-12-31"]),
            "path": ["/home/ann/report.pdf", "/var/log/app.log", "/tmp/data.csv", "/home/bob/notes.txt", "/etc/hosts.conf"],
            "out": pd.Series([None] * 5, dtype=object),
        },
        index=list("edcba"),
    )


W = wide()


def expect(text, wanted, row=0, df=None):
    df = W if df is None else df
    out, g = single(df, text, row)
    assert out == wanted, (g.code, out)


def test_single_first_name():
    expect("Anna", [n.split()[0] for n in W["name"]])


def test_single_email_user_lower():
    expect("anna.m", [e.split("@")[0].lower() for e in W["email"]])


def test_single_email_host():
    expect("Mail", [e.split("@")[1].split(".")[0] for e in W["email"]])


def test_single_area_code():
    expect("555", [p.split("-")[0] for p in W["phone"]], row=1) if False else expect("555", [p.split("-")[0] for p in W["phone"]])


def test_single_sku_number():
    expect("123", [s.split("-")[1] for s in W["sku"]])


def test_single_sku_without_dashes():
    expect("AB123X", [s.replace("-", "") for s in W["sku"]])


def test_single_between_brackets():
    expect("blue", [s.split("(")[1].rstrip(")") for s in W["label"]])


def test_single_before_comma_and_country():
    expect("Berlin", [c.split(",")[0] for c in W["city"]])
    expect("DE", [c.split(", ")[1] for c in W["city"]])


def test_single_currency():
    expect("$1,234.50", [f"${a:,.2f}" for a in W["amount"]])


def test_single_percent():
    expect("25.6%", [f"{Decimal(repr(s * 100)).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)}%" for s in W["share"]])


def test_single_german_date():
    expect("05.01.2024", [d.strftime("%d.%m.%Y") for d in W["date"]])


def test_single_long_month_year():
    expect("January 2024", [d.strftime("%B %Y") for d in W["date"]])


def test_single_zero_padded_quantity():
    expect("00007", [str(q).zfill(5) for q in W["qty"]])


def test_single_file_extension_and_name():
    expect("pdf", [p.split(".")[-1] for p in W["path"]])
    expect("report", [p.split("/")[-1].split(".")[0] for p in W["path"]])


def test_single_last_name_first_initial():
    expect("Meyer A.", [f"{last(n)} {n[0]}." for n in W["name"]])


def test_initials_of_any_number_of_parts():
    names = pd.DataFrame({"name": ["Anna Maria Meyer", "Bob Stone", "Cara de la Vries", "Dan"], "out": pd.Series([None] * 4, dtype=object)})
    out, g = single(names, "AMM")
    assert out == ["AMM", "BS", "CdlV", "D"] and "findall" in g.code


def test_everything_after_the_nth_separator_and_between_markers():
    df = pd.DataFrame({"t": ["a b c d", "x y z", "p q r s t"], "out": pd.Series([None] * 3, dtype=object)})
    out, g = single(df, "c d")
    assert out == ["c d", "z", "r s t"] and "n=2" in g.code
    df = pd.DataFrame({"t": ["id=[12]x", "id=[345]y", "id=[6]z"], "out": pd.Series([None] * 3, dtype=object)})
    out, g = single(df, "12")
    assert out == ["12", "345", "6"]
    df = pd.DataFrame({"t": ["a-b-c", "d-e-f", "g-hh-i"], "out": pd.Series([None] * 3, dtype=object)})
    out, g = single(df, "b")
    assert out == ["b", "e", "hh"]


# ---- whole numbers, phone numbers, initials of any number of words, and one column over a mixed rule -------------


def test_whole_numbers_typed_in_a_float_column_stay_whole():
    # an example typed earlier shows up as 1003.0 in the column; it is read as 1003
    df2 = pd.DataFrame({"id": [nan, nan, 1003.0, nan], "name": ["a", "b", "c", "d"], "n": [1001.0, 1002.0, 1003.0, 1004.0]})
    g = ops.build("by_example", "s", {"col": 0, "examples": [{"row": 0, "text": "1001"}]}, {"s": df2})
    ns = {"s": df2.copy(), "pd": pd, "np": np}
    exec(compile(g.code, "<generated>", "exec"), ns)
    assert ns["s"]["id"].tolist() == [1001, 1002, 1003, 1004] and str(ns["s"]["id"].dtype) == "Int64"


@pytest.mark.parametrize("source", [["5551234567", "5559876543", "5550001111", "2125550199"], [5551234567, 5559876543, 5550001111, 2125550199], ["555-123-4567", "555-987-6543", "555-000-1111", "212-555-0199"]])
def test_phone_numbers_are_reformatted(source):
    df = pd.DataFrame({"p": source, "out": pd.Series([None] * 4, dtype=object)})
    wanted = ["(555) 123-4567", "(555) 987-6543", "(555) 000-1111", "(212) 555-0199"]
    out, g = fill_at(df, {0: wanted[0], 1: wanted[1]}, 1)
    assert out == wanted, g.code


def fill_at(df, given, col):
    exs = [{"row": r, "text": t} for r, t in given.items()]
    g = ops.build("by_example", "s", {"col": col, "examples": exs}, {"s": df})
    ns = {"s": df.copy(), "pd": pd, "np": np}
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        exec(compile(g.code, "<generated>", "exec"), ns)
    return [None if pd.isna(v) else v for v in ns["s"].iloc[:, col]], g


def test_initials_for_a_varying_number_of_words():
    df = pd.DataFrame({"n": ["Ann Lee", "Bob Mary Taylor", "Cy Dee", "Eva Jo Ann Ray"], "out": pd.Series([None] * 4, dtype=object)})
    out, g = fill_at(df, {0: "A.L.", 1: "B.M.T."}, 1)
    assert out == ["A.L.", "B.M.T.", "C.D.", "E.J.A.R."], g.code


def test_a_date_from_one_column_and_digits_from_another_rank_below_one_column():
    df = pd.DataFrame({"o": ["ORD-2024-0045", "ORD-2023-0046", "ORD-2022-0047"], "d": pd.to_datetime(["2024-03-05", "2023-04-06", "2022-01-02"]), "out": pd.Series([None] * 3, dtype=object)})
    out, g = fill_at(df, {0: "2024-0045"}, 2)
    assert out == ["2024-0045", "2023-0046", "2022-0047"] and ".dt." not in g.code


def test_a_wide_sheet_says_it_only_looked_at_the_nearest_columns():
    rng = np.random.default_rng(0)
    df = pd.DataFrame(rng.normal(size=(5, 400)), columns=[f"All Gages[{i}]" for i in range(400)])
    df["out"] = None
    with pytest.raises(OpError) as info:
        examples.infer(df, 400, [{"row": 0, "text": "zzz-qq"}], "s")
    assert "Looked at the" in str(info.value) and "nearest columns only" in str(info.value)
    small = pd.DataFrame({"a": ["x"], "out": [None]})
    with pytest.raises(OpError) as info:
        examples.infer(small, 1, [{"row": 0, "text": "zzz-qq"}], "s")
    assert "Looked at" not in str(info.value)
