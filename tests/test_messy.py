"""Suggestions for messy files and values that mean the same: found from the data, each one really runs as an op."""

import threading
import time

import numpy as np
import pandas as pd
import pytest

from bamboosheet import messy, server
from bamboosheet.codegen import OpError
from bamboosheet.session import Session


def _session(df, name="t"):
    s = Session(autosave=False)
    s.add_frames({name: df})
    return s


def _one(df, kind):
    got = [x for x in messy.suggest(df) if x["id"].startswith(kind)]
    assert len(got) == 1, [x["id"] for x in messy.suggest(df)]
    return got[0]


def _apply(s, sug, sheet="t", choice=None):
    params = sug["params"] if choice is None else sug["choices"][choice]["params"]
    return s.add_op(sug["op"], sheet, params)


def _frame_of(s, name="t"):
    return s._ns[name]


N = 30


def test_numbers_money_and_percent_are_found_and_turn_into_numbers():
    df = pd.DataFrame({"amount": [f"${i * 10:,}.50" for i in range(1, N)] + ["$1,200.50"], "pct": [f"{i}%" for i in range(N)],
                       "plain": [f" {i} " for i in range(N)], "word": ["a", "b"] * (N // 2)})
    ids = [x["id"] for x in messy.suggest(df)]
    assert ids[:3] == ["numbers:2", "money:0", "percent:1"] or {i.split(":")[0] for i in ids} >= {"money", "percent", "numbers"}
    s = _session(df)
    for kind in ("money", "percent", "numbers"):
        sug = _one(df, kind)
        assert sug["op"] == "change_type" and sug["examples"] and set(sug["examples"][0]) == {"from", "to"}
        _apply(s, sug)
    out = _frame_of(s)
    assert all(pd.api.types.is_numeric_dtype(out[c]) for c in ("amount", "pct", "plain"))
    assert out["amount"].iloc[-1] == 1200.5 and out["pct"].iloc[5] in (5, 0.05)
    assert not [x for x in messy.suggest(out) if x["id"].split(":")[0] in ("money", "percent", "numbers")]


def test_codes_with_leading_zeros_are_not_numbers():
    df = pd.DataFrame({"zip": [f"{i:05d}" for i in range(N)], "id": [f"{10**17 + i}" for i in range(N)]})
    assert messy.suggest(df) == []


def test_dates_say_which_order_and_an_ambiguous_one_is_asked_not_guessed():
    day = [f"{d:02d}/{m:02d}/2024" for d, m in zip(range(13, 28), range(1, 13)) for _ in (0,)] + ["14/03/2024"]
    month = [f"{m:02d}/{d:02d}/2024" for d, m in zip(range(13, 28), range(1, 13))] + ["03/14/2024"]
    both = [f"{d:02d}/{m:02d}/2024" for d in range(1, 13) for m in (1, 2)]
    iso = [f"2024-01-{d:02d} 10:00:00" for d in range(1, 29)]
    dots = [f"{d:02d}.03.2024" for d in range(1, 29)]
    df = pd.concat([pd.Series(c, name=n) for n, c in (("day", day[:12]), ("month", month[:12]), ("both", both[:12]), ("iso", iso[:12]), ("dots", dots[:12]))], axis=1)
    got = {x["id"]: x for x in messy.suggest(df) if x["id"].startswith("date")}
    assert len(got) == 4, list(got)  # day-first, month-first, ambiguous, iso/dots may share
    s = _session(df)
    sug = [x for x in got.values() if x.get("ambiguous")][0]
    assert 2 in sug["params"]["cols"] and "day_first" not in sug["params"] and "choose" in sug["text"].lower()
    assert [c["label"] for c in sug["choices"]] == ["Day first", "Month first"]
    s.add_op(sug["op"], "t", sug["choices"][1]["params"])  # month first: 01/02/2024 is 2 January
    assert _frame_of(s)["both"].iloc[1] == pd.Timestamp(2024, 1, 2)
    s2 = _session(df)
    s2.add_op(sug["op"], "t", sug["choices"][0]["params"])  # day first: 01/02/2024 is 1 February
    assert _frame_of(s2)["both"].iloc[1] == pd.Timestamp(2024, 2, 1)
    plain = [x for x in got.values() if not x.get("ambiguous") and 0 in x["params"]["cols"]][0]
    assert plain["params"]["day_first"] is True
    s3 = _session(df)
    s3.add_op(plain["op"], "t", plain["params"])
    assert _frame_of(s3)["day"].iloc[0] == pd.Timestamp(2024, 1, 13)
    other = [x for x in got.values() if not x.get("ambiguous") and 1 in x["params"]["cols"]][0]
    assert other["params"]["day_first"] is False
    s3.add_op(other["op"], "t", other["params"])
    assert _frame_of(s3)["month"].iloc[0] == pd.Timestamp(2024, 1, 13)


def test_mixed_date_writings_and_numbers_with_words_are_left_alone():
    df = pd.DataFrame({"mixed": ["2024-01-05", "05/01/2024"] * 10, "words": ["12 apples", "13 pears"] * 10, "half": [f"{i}" for i in range(18)] + ["n/a", "x"]})
    assert messy.suggest(df) == []


def test_yes_no_columns_turn_into_true_false():
    df = pd.DataFrame({"ok": ["Yes", "no", "YES", "No", "yes"] * 6, "bits": ["0", "1"] * 15, "maybe": ["yes", "no", "perhaps"] * 10})
    s = _session(df)
    sug = _one(df, "yesno")
    assert sug["params"]["cols"] == [0]
    _apply(s, sug)
    assert _frame_of(s)["ok"].dtype == bool or str(_frame_of(s)["ok"].dtype) == "boolean"
    assert _frame_of(s)["ok"].tolist()[:3] == [True, False, True]


def test_spaces_and_doubled_spaces_and_tidy_names():
    df = pd.DataFrame({"end ": [" a", "b ", "c", "d"] * 8, "mid": ["a  b", "c d", "e", "f"] * 8, "ok": ["x", "y"] * 16})
    s = _session(df)
    trim, tidy, names = _one(df, "spaces_trim"), _one(df, "spaces_tidy"), _one(df, "names")
    assert trim["params"]["cols"] == [0] and tidy["params"]["cols"] == [1] and names["op"] == "tidy_names"
    assert trim["examples"][0]["from"] != trim["examples"][0]["to"]
    for sug in (trim, tidy, names):
        _apply(s, sug)
    out = _frame_of(s)
    assert list(out.columns) == ["end", "mid", "ok"]
    assert out["end"].tolist()[:2] == ["a", "b"] and out["mid"].iloc[0] == "a b"
    assert [x["id"] for x in messy.suggest(out) if x["id"].startswith(("spaces", "names"))] == []


def test_empty_columns_empty_rows_and_repeated_rows():
    df = pd.DataFrame({"a": [1, 2, 3, 3, None, None, 5], "b": ["x", "y", "z", "z", None, None, "w"], "gone": [None] * 7})
    got = {x["id"]: x for x in messy.suggest(df)}
    assert set(got) == {"empty_columns", "empty_rows", "duplicates"}
    assert "2 rows are completely empty" in got["empty_rows"]["text"] and "1 row repeats" in got["duplicates"]["text"]
    s = _session(df)
    for sug in (got["empty_columns"], got["empty_rows"], got["duplicates"]):
        _apply(s, sug)
    out = _frame_of(s)
    assert list(out.columns) == ["a", "b"] and len(out) == 4 and out["a"].tolist() == [1, 2, 3, 5]
    assert messy.suggest(out) == []


def test_empty_rows_alone_are_not_also_called_repeats():
    df = pd.DataFrame({"a": [1, None, None, None, 2], "b": ["x", None, None, None, "y"]})
    assert [x["id"] for x in messy.suggest(df)] == ["empty_rows"]


def test_spelling_variants_merge_to_the_common_one():
    df = pd.DataFrame({"city": ["Berlin"] * 10 + ["berlin"] * 3 + ["BERLIN "] * 2 + ["Paris"] * 8 + [" paris"] * 2 + ["Rome"] * 5})
    s = _session(df)
    sug = _one(df, "spelling")
    assert sug["op"] == "merge_values" and sug["params"]["col"] == 0
    assert sug["params"]["map"] == {"berlin": "Berlin", "BERLIN ": "Berlin", " paris": "Paris"}
    _apply(s, sug)
    assert sorted(_frame_of(s)["city"].unique()) == ["Berlin", "Paris", "Rome"]
    assert [x for x in messy.suggest(_frame_of(s)) if x["id"].startswith("spelling")] == []


def test_clean_data_gets_no_suggestions():
    rng = np.random.default_rng(1)
    df = pd.DataFrame({"id": range(500), "x": rng.normal(size=500), "city": rng.choice(["Berlin", "Paris", "Rome"], 500),
                       "when": pd.date_range("2024-01-01", periods=500), "flag": rng.random(500) < 0.5, "note": [f"item {i}" for i in range(500)]})
    assert messy.suggest(df) == []
    assert _session(df).suggestions("t")["suggestions"] == []


def test_at_most_five_and_dismissed_ones_are_left_out():
    df = pd.DataFrame({"a ": ["$1"] * 20, "b": ["5%"] * 20, "c": ["yes", "no"] * 10, "d": ["2024-01-01"] * 20, "e": [" x"] * 20, "f": [None] * 20})
    first = messy.suggest(df)
    assert len(first) == 5
    again = messy.suggest(df, skip=[first[0]["id"]])
    assert first[0]["id"] not in [x["id"] for x in again] and len(again) == 5


def test_similar_groups_by_key_then_close_spellings():
    s = pd.Series(["New York", "new york", " NEW  YORK", "York, New", "Washington", "Washinton", "Boston", "Item 12", "Item 13", None, "Boston"] * 3)
    groups = messy.similar_groups(s)
    by_best = {g["best"]: g for g in groups}
    certain = [g for g in groups if g["certain"]]
    assert len(certain) == 1 and {v for v, _ in certain[0]["values"]} == {"New York", "new york", " NEW  YORK", "York, New"} and certain[0]["ticked"]
    close = [g for g in groups if not g["certain"]]
    assert len(close) == 1 and {v for v, _ in close[0]["values"]} == {"Washington", "Washinton"} and not close[0]["ticked"]
    assert all(["Item 12", 3] not in g["values"] for g in groups)  # numbers that differ are different things
    assert by_best["New York"]["values"][0][1] >= by_best["New York"]["values"][-1][1]
    assert messy.similar_groups(pd.Series([1, 2, 3])) == [] and messy.similar_groups(pd.Series([None, None], dtype=object)) == []
    assert [g["certain"] for g in groups] == sorted((g["certain"] for g in groups), reverse=True)


def test_the_calls_in_the_session_and_the_server():
    df = pd.DataFrame({"city": ["Berlin"] * 6 + ["berlin"] * 3 + ["Washington"] * 6 + ["Washinton"] * 3 + ["Paris"] * 12, "n": range(30)})
    s = _session(df)
    out = s.suggestions("t")
    assert out["rev"] == s.rev and out["sheet"] == "t" and [x["id"] for x in out["suggestions"]] == ["spelling:0"]
    sim = s.similar_values("t", 0)
    assert sim["col"] == 0 and sim["name"] == "city" and len(sim["groups"]) == 2
    assert sim["groups"][0]["certain"] and sim["groups"][0]["best"] == "Berlin" and not sim["groups"][1]["certain"]
    assert s.similar_values("t", 1)["groups"] == []  # numbers have no spellings
    routes = server.routes(s)
    assert routes["suggestions"]({"sheet": "t", "dismissed": ["spelling:0"]})["suggestions"] == []
    assert routes["similar_values"]({"sheet": "t", "col": 0})["groups"] == sim["groups"]
    for bad in (lambda: s.similar_values("t", 9), lambda: s.similar_values("t", True), lambda: s.suggestions("nope"), lambda: s.suggestions("t", "x")):
        with pytest.raises(OpError):
            bad()
    # offering changes nothing
    assert s.suggestions("t") == out and list(s._ns["t"]["city"][:2]) == ["Berlin", "Berlin"] and len(s._doc.steps) == 1


def test_a_suggestion_follows_the_data_after_an_edit_and_is_remembered_for_the_same_data():
    df = pd.DataFrame({"a": ["$1"] * 20, "b": [f"v{i}" for i in range(20)]})
    s = _session(df)
    assert [x["id"] for x in s.suggestions("t")["suggestions"]] == ["money:0"]
    s.add_op("change_type", "t", s.suggestions("t")["suggestions"][0]["params"])
    assert s.suggestions("t")["suggestions"] == []


def test_suggestions_do_not_hold_the_lock(monkeypatch):
    s = _session(pd.DataFrame({"a": ["$1"] * 20}))
    started, release = threading.Event(), threading.Event()
    orig = messy.suggest

    def slow(df, skip=()):
        started.set()
        release.wait(5)
        return orig(df, skip)

    monkeypatch.setattr(messy, "suggest", slow)
    out = []
    t = threading.Thread(target=lambda: out.append(s.suggestions("t")))
    t.start()
    assert started.wait(5)
    t0 = time.time()
    s.state()
    s.rows("t", 0, 5)
    assert time.time() - t0 < 1
    release.set()
    t.join(5)
    assert out and out[0]["suggestions"][0]["id"] == "money:0"


@pytest.mark.full
def test_a_million_rows_are_looked_at_quickly_and_the_second_time_at_once():
    rng = np.random.default_rng(0)
    n = 1_000_000
    city = rng.choice(np.array(["Berlin", "berlin", "Paris", "Rome", "Roma ", "Oslo"], dtype=object), n)
    df = pd.DataFrame({"id": np.arange(n), "x": rng.normal(size=n), "city": city, "amount": pd.Series(rng.integers(0, 5000, n)).map(lambda v: f"${v}.00"),
                       "when": pd.Series(pd.to_datetime("2024-01-01") + pd.to_timedelta(rng.integers(0, 400, n), unit="D")).dt.strftime("%d.%m.%Y"),
                       "ok": rng.choice(np.array(["yes", "no"], dtype=object), n), "note": pd.Series(np.arange(n)).map(lambda v: f"row {v}")})
    for k in range(8):
        df[f"f{k}"] = rng.normal(size=n)
    t0 = time.time()
    first = messy.suggest(df)
    cold = time.time() - t0
    t0 = time.time()
    again = messy.suggest(df)
    warm = time.time() - t0
    ids = {x["id"].split(":")[0] for x in first}
    assert {"money", "date", "yesno", "spelling"} <= ids
    assert again == first
    assert cold < 8 and warm < 0.5, (cold, warm)


def test_short_words_one_letter_apart_are_offered_but_different_words_are_not():
    s = pd.Series(["West", "Wst", "North", "South", "Mars", "Marc", "Item 12", "Item 13", "Washington", "Washinton"] * 3)
    groups = messy.similar_groups(s)
    sets = [{v for v, _ in g["values"]} for g in groups]
    assert {"West", "Wst"} in sets and {"Washington", "Washinton"} in sets
    assert all(not g["ticked"] and not g["certain"] for g in groups)
    for pair in ({"North", "South"}, {"Mars", "Marc"}, {"Item 12", "Item 13"}):
        assert not any(pair & x and pair <= x for x in sets), pair


def test_a_tie_keeps_the_spelling_that_is_written_in_more_than_one_way_not_the_rare_typo():
    s = pd.Series(["Germany"] * 3 + ["germany"] * 3 + ["Germny"] * 3 + ["France"] * 4 + ["Frnace"] * 4 + ["france"])
    groups = {g["best"]: g for g in messy.similar_groups(s)}
    assert "Germany" in groups and {v for v, _ in groups["Germany"]["values"]} == {"Germany", "germany", "Germny"}
    assert "France" in groups or "Frnace" in groups
    assert messy._best([("Germny", 3), ("Germany", 3), ("germany", 3)], {"Germany", "germany"}) == "Germany"
    assert messy._best([("germany", 3), ("Germany", 3)], {"Germany", "germany"}) == "Germany"


def test_transposed_letters_are_offered_as_close_spellings():
    s = pd.Series(["France"] * 5 + ["Frnace"] + ["Spain"] * 4 + ["Spian"] + ["Italy"] * 3)
    groups = messy.similar_groups(s)
    found = {frozenset(v for v, _ in g["values"]): g for g in groups}
    assert frozenset({"France", "Frnace"}) in found and frozenset({"Spain", "Spian"}) in found
    assert found[frozenset({"France", "Frnace"})]["best"] == "France" and not found[frozenset({"France", "Frnace"})]["certain"]


def test_examples_are_never_shown_twice_and_many_columns_are_counted():
    df = pd.DataFrame({f"c{i}": [f"{x},5" for x in range(1, N)] + ["9,5"] for i in range(7)} | {"w": ["a", "b"] * (N // 2)})
    df = df.map(lambda v: v.replace(",", ".") if isinstance(v, str) and v[0].isdigit() else v)
    df = df.assign(**{f"c{i}": [f" {x} " for x in range(N)] for i in range(7)})
    sug = _one(df, "numbers")
    froms = [e["from"] for e in sug["examples"]]
    assert len(froms) == len(set(froms))
    assert "and 4 more columns" in sug["text"]
    assert "and 1 more column." in messy._list([0, 1, 2, 3], ["a", "b", "c", "d"]) + "."


def test_a_total_row_at_the_bottom_is_offered_for_removal_with_its_text():
    df = pd.DataFrame({"region": ["North", "South", "East", "Total"], "sales": [10, 20, 30, 60]})
    sug = _one(df, "total_row")
    assert sug["op"] == "delete_rows" and sug["examples"] == [{"from": "Total", "to": "(removed)"}] and "“Total”" in sug["text"]
    s = _session(df)
    _apply(s, sug)
    assert _frame_of(s)["region"].tolist() == ["North", "South", "East"]
    assert not [x for x in messy.suggest(_frame_of(s)) if x["id"] == "total_row"]
    for plain in (pd.DataFrame({"region": ["North", "South", "East", "West"], "sales": [10, 20, 30, 60]}),
                  pd.DataFrame({"region": ["North", "Total", "East"], "sales": [10, 20, 30]}),  # not at the bottom
                  pd.DataFrame({"region": ["a", "b", "Total"], "note": ["x", "y", "z"]})):  # no numbers beside it
        assert not [x for x in messy.suggest(plain) if x["id"] == "total_row"]


def test_a_column_with_infinite_values_is_offered_and_the_offer_makes_them_blank():
    df = pd.DataFrame({"ratio": [1.5, np.inf, 2.0, -np.inf, np.nan, 4.0], "ok": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0], "id": range(6)})
    sug = _one(df, "infinite")
    assert sug["id"] == "infinite:0" and "“ratio” holds 2 infinite values" in sug["text"] and [x["id"] for x in messy.suggest(df)] == ["infinite:0"]
    s = _session(df)
    _apply(s, sug)
    out = s.frames()["t"]["ratio"]
    assert out.tolist()[0] == 1.5 and out.isna().tolist() == [False, True, False, True, True, False] and not np.isinf(out.dropna()).any()
    assert s.frames()["t"]["ok"].tolist() == [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
    assert messy.suggest(s.frames()["t"]) == []  # done: not offered again
    s.undo()
    assert len(messy.suggest(s.frames()["t"])) == 1
    wide = pd.DataFrame({"a]b": [np.inf, 1.0, 2.0]})  # a name with a bracket still makes a formula that runs
    s2 = _session(wide)
    _apply(s2, _one(wide, "infinite"))
    assert s2.frames()["t"]["a]b"].isna().tolist() == [True, False, False]
