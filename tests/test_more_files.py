"""Files that opened or saved with other values than they hold, and no word about it."""
import datetime
import json

import openpyxl
import pandas as pd
import pytest

from bamboosheet.session import Session


@pytest.fixture
def session(tmp_path):
    s = Session(cwd=tmp_path, autosave=False)
    yield s
    s.close()


def opened(session, name: str, content) -> pd.DataFrame:
    path = session.cwd / name
    path.write_bytes(content if isinstance(content, bytes) else content.encode())
    session.open(name)
    return session[next(iter(session.frames()))]


def alone(session, monkeypatch) -> pd.DataFrame:
    """The first sheet the recorded script makes when it runs by itself."""
    monkeypatch.chdir(session.cwd)
    ns: dict = {}
    exec(session.script(), ns)
    return ns[next(iter(session.frames()))]


@pytest.mark.parametrize("sep", [",", ";", "\t"])
def test_a_separator_at_the_end_of_the_data_lines_does_not_move_the_columns(session, monkeypatch, sep):
    df = opened(session, "t.csv", "a,b\n1,2,\n3,4,\n".replace(",", sep))
    assert df.to_dict("list") == {"a": [1, 3], "b": [2, 4]}
    pd.testing.assert_frame_equal(alone(session, monkeypatch), df)


def test_row_names_under_a_shorter_header_still_load_as_row_names(session):
    df = opened(session, "r.csv", '"x","y"\n"r1",1,2\n"r2",3,4\n')
    assert df.index.tolist() == ["r1", "r2"] and df.to_dict("list") == {"x": [1, 3], "y": [2, 4]}


def test_a_late_code_on_a_last_line_without_a_newline_keeps_its_zeros(session):
    df = opened(session, "c.csv", "n,code\n" + "".join(f"{i},{10000 + i}\n" for i in range(2100)) + "1,00042")
    assert df["code"].iloc[-1] == "00042"


def test_rows_from_to_do_not_count_blank_lines(session, monkeypatch):
    opened(session, "b.csv", "a\tb\n1\tx\n\n2\ty\r\n\r\n3\tz\n4\tw\n5\tv\n")
    session.load_more("b", rows={"from": 2, "to": 4})
    assert session["b"]["a"].tolist() == [3, 4]
    assert alone(session, monkeypatch)["a"].tolist() == [3, 4]


def test_excel_text_codes_that_start_far_down_keep_their_zeros(session, monkeypatch):
    book = openpyxl.Workbook()
    book.active.append(["code", "n"])
    for i in range(2100):
        book.active.append([str(10000 + i), i])
    book.active.append(["00042", 1])
    book.save(session.cwd / "x.xlsx")
    session.open("x.xlsx")
    assert session["x"]["code"].iloc[-1] == "00042"
    assert alone(session, monkeypatch)["code"].iloc[-1] == "00042"


@pytest.mark.parametrize("data", [{"zip": {"0": "01234", "1": "00501"}, "v": {"0": "1.10", "1": "2.50"}},
                                  {"zip": ["01234", "00501"], "v": ["1.10", "2.50"]}], ids=["to_json", "lists"])
def test_json_by_columns_keeps_texts_that_look_like_numbers(session, monkeypatch, data):
    df = opened(session, "j.json", json.dumps(data))
    assert df.to_dict("list") == {"zip": ["01234", "00501"], "v": ["1.10", "2.50"]}
    pd.testing.assert_frame_equal(alone(session, monkeypatch), df)


def test_json_dates_that_read_two_ways_stay_text(session, monkeypatch):
    rows = [{"date": "01/02/2020", "created_at": "2020-01-02", "modified": 1600000000000, "n": 1},
            {"date": "03/04/2020", "created_at": "2020-03-04", "modified": None, "n": None}]
    df = opened(session, "j.json", json.dumps(rows))
    assert df["date"].tolist() == ["01/02/2020", "03/04/2020"]
    assert df["created_at"].tolist() == [pd.Timestamp("2020-01-02"), pd.Timestamp("2020-03-04")]
    assert df["modified"].iloc[0] == pd.Timestamp("2020-09-13 12:26:40") and pd.isna(df["modified"].iloc[1])
    assert df["n"].iloc[0] == 1 and pd.isna(df["n"].iloc[1])
    pd.testing.assert_frame_equal(alone(session, monkeypatch), df)


def test_plain_date_objects_are_saved_to_json_as_dates(session):
    session.add_code("import datetime\nrt = pd.DataFrame({'day': [datetime.date(2020, 1, 2), None]})")
    session.save_data("rt", "o.json")
    saved = json.loads((session.cwd / "o.json").read_text())
    assert saved[0]["day"].startswith(datetime.date(2020, 1, 2).isoformat()) and saved[1]["day"] is None
