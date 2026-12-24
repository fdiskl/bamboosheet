"""Formulas: translate, EXECUTE the pandas expression under pandas 3 (warnings as errors) and compare results."""

from __future__ import annotations

import ast
import random
from decimal import ROUND_HALF_UP, Decimal
import sys
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import pytest  # noqa: E402

from bamboosheet import formula  # noqa: E402
from bamboosheet.codegen import OpError  # noqa: E402

nan = np.nan


def data() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "price": [1.5, 20.0, nan, 4.0],
            "qty": [1, 2, 3, 4],
            "name": ["ab", "Cd e", None, " x "],
            "d": pd.to_datetime(["2024-01-05", "2024-01-06", "2024-02-01", "2024-02-03"]),
            "ok": [True, False, True, True],
        }
    )


def code(text, df=None, name="sales", frames=None) -> str:
    out = formula.translate(text, data() if df is None else df, name, frames)
    ast.parse(out, mode="eval")
    assert '"' in out or "'" not in out  # double quotes only
    return out


def calc(text, df=None, name="sales"):
    """Translate and execute; returns the pandas Series (or scalar)."""
    df = data() if df is None else df
    src = code(text, df, name)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        return eval(src, {"pd": pd, "np": np, name: df.copy()})


def values(text, df=None):
    out = calc(text, df)
    return list(out) if isinstance(out, (pd.Series, np.ndarray)) else out


def same(actual, expected, tol=1e-9):
    actual, expected = list(actual), list(expected)
    assert len(actual) == len(expected), (actual, expected)
    for a, e in zip(actual, expected):
        if e is None or (isinstance(e, float) and np.isnan(e)):
            assert pd.isna(a), (actual, expected)
        elif isinstance(e, float):
            assert a == pytest.approx(e, rel=tol), (actual, expected)
        else:
            assert a == e, (actual, expected)


def error_of(text, df=None) -> str:
    with pytest.raises(OpError) as info:
        formula.translate(text, data() if df is None else df, "sales")
    return str(info.value)


# --------------------------------------------------------------------------------------------------
# precedence and operators


@pytest.mark.parametrize(
    "text, expected",
    [
        ("=2+3*4", 14),
        ("=(2+3)*4", 20),
        ("=10-4-3", 3),
        ("=100/10/5", 2),
        ("=2*3%", 0.06),
        ("=-2^2", 4),  # Excel: unary minus binds tighter than ^
        ("=2^3^2", 64),  # Excel: ^ is left to right
        ("=-(2)^2", 4),
        ("=2^-1", 0.5),
        ("=2*-3", -6),
        ("=--3", 3),
        ("=1+2&3", "33"),  # & is lower than +
        ('="a"&1+2', "a3"),
        ("=1+1=2", True),
        ("=3>2=TRUE", True),
        ("=5%%", 0.0005),
        ("=(1+2)%", 0.03),
        ("=4/2*3", 6),
        ("=2+3>4", True),
        ("=1<>2", True),
        ("=1<=1", True),
        ("=2>=3", False),
        ("=1=2", False),
        ("=7-3*2+1", 2),
        ("=2*3^2", 18),
        ("=-3^2+1", 10),
    ],
)
def test_scalar_precedence(text, expected):
    out = calc(text)
    assert out == pytest.approx(expected) if not isinstance(expected, (str, bool)) else out == expected


def test_precedence_with_columns_and_whitespace_and_case():
    df = data()
    same(values("=price*2+qty"), df["price"] * 2 + df["qty"])
    same(values("= PRICE * ( 2 + qty )"), df["price"] * (2 + df["qty"]))
    same(values("=qty^2-qty"), df["qty"] ** 2 - df["qty"])
    same(values("=-qty^2"), (-df["qty"]) ** 2)
    same(values("=qty/2%"), df["qty"] / 0.02)
    same(values("=price-qty-1"), df["price"] - df["qty"] - 1)


def test_comparisons_and_logic():
    df = data()
    assert values("=qty>2") == [False, False, True, True]
    assert values("=qty<>2") == [True, False, True, True]
    assert values("=AND(qty>1,qty<4)") == [False, True, True, False]
    assert values("=OR(qty<2,qty>3)") == [True, False, False, True]
    assert values("=NOT(ok)") == [False, True, False, False]
    assert values("=AND(ok,qty>1,price>1)") == [False, False, False, True]
    assert values("=name=\"ab\"") == [True, False, False, False]
    assert values("=ok=TRUE") == [True, False, True, True]
    same(values("=IF(qty>2,price,0)"), np.where(df["qty"] > 2, df["price"], 0))


# ---- every function


def fn_cases():
    df = data()
    price, qty, name, d = df["price"], df["qty"], df["name"], df["d"]
    return {
        "IF": [('=IF(qty>2,"hi","lo")', ["lo", "lo", "hi", "hi"]), ("=IF(price>2,qty,0)", [0, 2, 0, 4]), ("=IF(ok,1,2)", [1, 2, 1, 1])],
        "SIN": [("=SIN(qty)", list(np.sin(qty)))],
        "COS": [("=COS(price)", [np.cos(1.5), np.cos(20.0), nan, np.cos(4.0)])],
        "TAN": [("=TAN(qty/10)", list(np.tan(qty / 10)))],
        "PI": [("=PI()", np.pi), ("=SIN(PI()*qty/2)", list(np.sin(np.pi * qty / 2)))],
        "LOG1P": [("=LOG1P(qty)", list(np.log1p(qty))), ("=LOG1P(price-2)", [np.log1p(-0.5), np.log1p(18.0), nan, np.log1p(2.0)]), ("=LOG1P(qty-5)", [nan, nan, nan, nan])],  # -1 or less is blank
        "RAND": [("=RAND(7)", list(np.random.default_rng(7).random(4))), ("=RAND()", list(np.random.default_rng(42).random(4)))],
        "BLANK": [("=IF(qty>2,qty,BLANK())", [nan, nan, 3.0, 4.0])],
        "NA": [("=IF(qty>2,NA(),price)", [1.5, 20.0, nan, nan])],
        "REGEXEXTRACT": [('=REGEXEXTRACT(name,"[a-z]+")', ["ab", "d", None, "x"]), ('=REGEXEXTRACT(name,"([A-Z])(.)")', [None, "C", None, None])],
        "REGEXMATCH": [('=REGEXMATCH(name,"^C")', [False, True, False, False])],
        "REGEXREPLACE": [('=REGEXREPLACE(name,"[a-z]","#")', ["##", "C# #", None, " # "]), ('=REGEXREPLACE(name,"(C)d","$1_")', ["ab", "C_ e", None, " x "])],
        "MEDIANIF": [('=MEDIANIF(qty,">1",price)', 12.0)],
        "MEDIANIFS": [('=MEDIANIFS(price,qty,">1")', 12.0)],
        "STDEVIF": [('=STDEVIF(qty,">1",price)', float(np.std([20.0, 4.0], ddof=1)))],
        "STDEVIFS": [('=STDEVIFS(price,qty,">1")', float(np.std([20.0, 4.0], ddof=1)))],
        "AND": [("=AND(qty>1,price>1)", [False, True, False, True])],
        "OR": [("=OR(qty>3,price>10)", [False, True, False, True])],
        "NOT": [("=NOT(qty>2)", [True, True, False, False])],
        "ROUND": [("=ROUND(price,0)", [2.0, 20.0, nan, 4.0]), ("=ROUND(qty*1.234,2)", [1.23, 2.47, 3.70, 4.94]), ("=ROUND(1234.5,-2)", 1200.0)],
        "ABS": [("=ABS(qty-3)", [2, 1, 0, 1])],
        "SQRT": [("=SQRT(qty)", list(np.sqrt(qty)))],
        "EXP": [("=EXP(qty)", list(np.exp(qty)))],
        "LN": [("=LN(qty)", list(np.log(qty)))],
        "LOG10": [("=LOG10(qty*10)", [1.0 + np.log10(v) for v in qty])],
        "INT": [("=INT(price)", [1.0, 20.0, nan, 4.0]), ("=INT(-1.5)", -2)],
        "MOD": [("=MOD(qty,2)", [1, 0, 1, 0]), ("=MOD(-1,3)", 2)],
        "POWER": [("=POWER(qty,2)", [1, 4, 9, 16])],
        "UPPER": [("=UPPER(name)", ["AB", "CD E", None, " X "])],
        "LOWER": [("=LOWER(name)", ["ab", "cd e", None, " x "])],
        "PROPER": [("=PROPER(name)", ["Ab", "Cd E", None, " X "])],
        "TRIM": [("=TRIM(name)", ["ab", "Cd e", None, "x"]), ("=TRIM(SUBSTITUTE(name,\"d\",\"  \"))", ["ab", "C e", None, "x"]), ('=TRIM("  a   b  ")', "a b")],
        "LEN": [("=LEN(name)", [2, 4, 0, 3])],
        "LEFT": [("=LEFT(name,1)", ["a", "C", None, " "])],
        "RIGHT": [("=RIGHT(name,2)", ["ab", "e", None, "x "][:1] + [" e", None, "x "])],
        "MID": [("=MID(name,2,2)", ["b", "d ", None, "x "])],
        "CONCAT": [('=CONCAT(name,"-",qty)', ["ab-1", "Cd e-2", "-3", " x -4"])],
        "SUBSTITUTE": [('=SUBSTITUTE(name,"d","D")', ["ab", "CD e", None, " x "])],
        "CONTAINS": [('=CONTAINS(name,"d")', [False, True, False, False])],
        "YEAR": [("=YEAR(d)", [2024] * 4)],
        "MONTH": [("=MONTH(d)", [1, 1, 2, 2])],
        "DAY": [("=DAY(d)", [5, 6, 1, 3])],
        "WEEKDAY": [("=WEEKDAY(d)", [6, 7, 5, 7]), ("=WEEKDAY(d,2)", [5, 6, 4, 6])],
        "WEEKNUM": [("=WEEKNUM(d)", [1, 1, 5, 5]), ("=WEEKNUM(d,2)", [1, 1, 5, 5]), ("=WEEKNUM(DATE(2024,12,30))", 53)],
        "ISOWEEKNUM": [("=ISOWEEKNUM(d)", [1, 1, 5, 5]), ("=ISOWEEKNUM(DATE(2024,12,30))", 1)],
        "TIME": [("=TIME(6,0,0)", 0.25), ("=TIME(12,30,0)", 0.5208333333333334), ("=TIME(25,0,0)", 1 / 24)],
        "TIMEVALUE": [('=TIMEVALUE("6:00")', 0.25), ('=TIMEVALUE("6:30 PM")', 0.7708333333333334)],
        "N": [("=N(price)", [1.5, 20.0, 0.0, 4.0]), ("=N(ok)", [1, 0, 1, 1])],
        "MONTHNAME": [("=MONTHNAME(d)", ["January", "January", "February", "February"])],
        "DAYNAME": [("=DAYNAME(d)", ["Friday", "Saturday", "Thursday", "Saturday"])],
        "TODAY": [("=TODAY()", pd.Timestamp.today().normalize())],
        "ISBLANK": [("=ISBLANK(price)", [False, False, True, False]), ("=ISBLANK(name)", [False, False, True, False])],
        "IFBLANK": [("=IFBLANK(price,0)", [1.5, 20.0, 0.0, 4.0]), ('=IFBLANK(name,"?")', ["ab", "Cd e", "?", " x "])],
        "PREV": [("=PREV(qty)", [nan, 1, 2, 3]), ("=qty-PREV(qty)", [nan, 1, 1, 1])],
        "ROW": [("=ROW()", [1, 2, 3, 4]), ("=ROW()*2", [2, 4, 6, 8])],
        "NEXT": [("=NEXT(qty)", [2, 3, 4, nan]), ("=NEXT(qty,2)", [3, 4, nan, nan])],
        "DIFF": [("=DIFF(qty)", [nan, 1, 1, 1]), ("=DIFF(qty,2)", [nan, nan, 2, 2])],
        "OFFSET": [("=OFFSET(qty,-1)", [nan, 1, 2, 3]), ("=OFFSET(qty,1)", [2, 3, 4, nan])],
        "CUMSUM": [("=CUMSUM(qty)", [1, 3, 6, 10]), ("=CUMSUM(price)", [1.5, 21.5, nan, 25.5])],
        "RANK": [("=RANK(qty)", [4, 3, 2, 1]), ("=RANK(price)", [3, 1, nan, 2]), ("=RANK(qty,1)", [1, 2, 3, 4]), ("=RANK(price,1)", [1, 3, nan, 2])],
        "SUM": [("=SUM(qty)", 10), ("=SUM(price,qty)", [2.5, 22, 3, 8])],
        "AVERAGE": [("=AVERAGE(qty)", 2.5), ("=AVERAGE(price,qty)", [1.25, 11, 3, 4])],
        "MIN": [("=MIN(qty)", 1), ("=MIN(price,3)", [1.5, 3, nan, 3]), ("=MIN(price,qty)", [1, 2, 3, 4])],
        "MAX": [("=MAX(qty)", 4), ("=MAX(price,3)", [3, 20, nan, 4]), ("=MAX(price,qty)", [1.5, 20, 3, 4])],
        "MEDIAN": [("=MEDIAN(price)", 4.0), ("=MEDIAN(qty,price,10)", [1.5, 10.0, 6.5, 4.0])],
        "COUNT": [("=COUNT(price)", 3), ("=COUNT(price,qty)", [2, 2, 1, 2])],
        "STDEV": [("=STDEV(qty)", float(np.std([1, 2, 3, 4], ddof=1)))],
        "SUMIFS": [('=SUMIFS(price,qty,">1")', 24.0), ("=SUMIFS(qty,qty,qty)", [1, 2, 3, 4])],
        "COUNTIFS": [('=COUNTIFS(qty,">1",ok,TRUE)', 2)],
        "AVERAGEIFS": [('=AVERAGEIFS(price,qty,">1")', 12.0)],
        "MINIFS": [('=MINIFS(price,qty,">1")', 4.0)],
        "MAXIFS": [('=MAXIFS(price,qty,">1")', 20.0)],
        "SUMIF": [('=SUMIF(qty,">2")', 7), ('=SUMIF(qty,">1",price)', 24.0)],
        "COUNTIF": [('=COUNTIF(qty,">=3")', 2)],
        "AVERAGEIF": [('=AVERAGEIF(qty,"<3",price)', 10.75)],
        "IFS": [('=IFS(qty>3,"hi",qty>1,"mid")', [None, "mid", "mid", "hi"]), ('=IFS(qty>3,"hi",TRUE,"lo")', ["lo", "lo", "lo", "hi"])],
        "SWITCH": [('=SWITCH(qty,1,"one",2,"two","many")', ["one", "two", "many", "many"])],
        "XLOOKUP": [],
        "VLOOKUP": [],
        "PREVIOUS": [("=PREVIOUS(qty)", [nan, 1, 2, 3]), ("=PREVIOUS(qty,1,ok)", [nan, nan, 1, 3]), ("=PREVIOUS(qty,2,ok)", [nan, nan, nan, 1])],
        "CONCATENATE": [('=CONCATENATE(name,"-",qty)', ["ab-1", "Cd e-2", "-3", " x -4"])],
        "DATEVALUE": [('=DATEVALUE("2024-03-01")', pd.Timestamp("2024-03-01")), ('=DATEVALUE("2024-03-0"&qty)', list(pd.to_datetime(["2024-03-01", "2024-03-02", "2024-03-03", "2024-03-04"])))],
        "ISNA": [("=ISNA(price)", [False, False, True, False])],
        "ISERROR": [("=ISERROR(price/(qty-3))", [False, False, True, False]), ("=ISERROR(1/(qty-3))", [False, False, True, False])],
        "IFNA": [("=IFNA(price,0)", [1.5, 20.0, 0.0, 4.0])],
        "COUNTUNIQUE": [("=COUNTUNIQUE(ok)", 2), ("=COUNTUNIQUE(name)", 3), ("=COUNTA(UNIQUE(qty))", 4)],
        "INDEX": [("=INDEX(qty,3)", 3), ("=INDEX(price,MATCH(qty,qty,0))", [1.5, 20.0, nan, 4.0]), ("=INDEX(name,MATCH(2,qty,0))", "Cd e")],
        "MATCH": [("=MATCH(qty,qty,0)", [1, 2, 3, 4]), ("=MATCH(3,qty,0)", 3)],
        "TEXT": [('=TEXT(price,"0.00")', ["1.50", "20.00", "", "4.00"]), ('=TEXT(d,"yyyy-mm")', ["2024-01", "2024-01", "2024-02", "2024-02"])],
        "DATEDIF": [('=DATEDIF(d,DATE(2025,2,2),"Y")', [1, 1, 1, 0]), ('=DATEDIF(d,DATE(2025,2,2),"D")', [394, 393, 367, 365])],
        "EOMONTH": [("=EOMONTH(d,0)", ["2024-01-31", "2024-01-31", "2024-02-29", "2024-02-29"])],
        "EDATE": [("=EDATE(d,1)", ["2024-02-05", "2024-02-06", "2024-03-01", "2024-03-03"])],
        "DATE": [("=DATE(2024,qty,1)", ["2024-01-01", "2024-02-01", "2024-03-01", "2024-04-01"])],
        "DAYS": [("=DAYS(DATE(2024,2,3),d)", [29, 28, 2, 0])],
        "FIND": [('=FIND("d",name)', [nan, 2, nan, nan])],
        "VALUE": [('=VALUE("1,234")', 1234.0), ("=VALUE(qty)", [1, 2, 3, 4]), ('=VALUE("12%")', 0.12), ('=VALUE("$5")', 5.0), ('=VALUE("(5)")', -5.0), ('=VALUE("$1,234.50")', 1234.5)],
        "IFERROR": [("=IFERROR(price/(qty-3),-1)", [-0.75, -20.0, -1.0, 4.0]), ('=IFERROR(price/(qty-3),"n/a")', [-0.75, -20.0, "n/a", 4.0])],
        # documented Excel results
        "ROUNDUP": [("=ROUNDUP(3.2,0)", 4.0), ("=ROUNDUP(76.9,0)", 77.0), ("=ROUNDUP(3.14159,3)", 3.142), ("=ROUNDUP(-3.14159,1)", -3.2), ("=ROUNDUP(31415.92654,-2)", 31500.0),
                    ("=ROUNDUP(1.1*10,0)", 11.0), ("=ROUNDUP(price,0)", [2.0, 20.0, nan, 4.0]), ("=ROUNDUP(0.1+0.2,1)", 0.3)],
        "ROUNDDOWN": [("=ROUNDDOWN(3.2,0)", 3.0), ("=ROUNDDOWN(76.9,0)", 76.0), ("=ROUNDDOWN(3.14159,3)", 3.141), ("=ROUNDDOWN(-3.14159,1)", -3.1), ("=ROUNDDOWN(31415.92654,-2)", 31400.0),
                      ("=ROUNDDOWN(1.1*10,0)", 11.0), ("=ROUNDDOWN(2.675,2)", 2.67), ("=ROUNDDOWN(price,0)", [1.0, 20.0, nan, 4.0])],
        "TRUNC": [("=TRUNC(8.9)", 8.0), ("=TRUNC(-8.9)", -8.0), ("=TRUNC(0.45)", 0.0), ("=TRUNC(8.987,2)", 8.98)],
        "CEILING": [("=CEILING(2.5,1)", 3.0), ("=CEILING(-2.5,-2)", -4.0), ("=CEILING(-2.5,2)", -2.0), ("=CEILING(1.5,0.1)", 1.5), ("=CEILING(0.234,0.01)", 0.24),
                    ("=CEILING(2.5,-2)", nan), ("=CEILING(1.1*10,1)", 11.0), ("=CEILING(price,5)", [5.0, 20.0, nan, 5.0])],
        "FLOOR": [("=FLOOR(3.7,2)", 2.0), ("=FLOOR(-2.5,-2)", -2.0), ("=FLOOR(2.5,-2)", nan), ("=FLOOR(1.58,0.1)", 1.5), ("=FLOOR(0.234,0.01)", 0.23),
                  ("=FLOOR(-2.5,2)", -4.0), ("=FLOOR(1.1*10,1)", 11.0), ("=FLOOR(price,5)", [0.0, 20.0, nan, 0.0])],
        "SIGN": [("=SIGN(10)", 1), ("=SIGN(4-4)", 0), ("=SIGN(-0.00001)", -1), ("=SIGN(price-4)", [-1.0, 1.0, nan, 0.0])],
        "ISNUMBER": [("=ISNUMBER(price)", [True, True, False, True]), ("=ISNUMBER(name)", False), ("=ISNUMBER(5)", True), ('=ISNUMBER("5")', False)],
        "ISTEXT": [("=ISTEXT(name)", [True, True, False, True]), ("=ISTEXT(qty)", False), ('=ISTEXT("a")', True)],
        "COUNTA": [("=COUNTA(name)", 3), ("=COUNTA(name,price)", [2, 2, 0, 2]), ("=COUNTA(qty)", 4)],
        "COUNTBLANK": [("=COUNTBLANK(name)", 1), ("=COUNTBLANK(price,name)", [0, 0, 2, 0]), ("=COUNTBLANK(price)", 1)],
        "LARGE": [("=LARGE(qty,2)", 3), ("=LARGE(price,1)", 20.0), ("=LARGE(qty,9)", nan), ("=LARGE(price,3)", 1.5)],
        "SMALL": [("=SMALL(qty,1)", 1), ("=SMALL(price,2)", 4.0), ("=SMALL(qty,9)", nan)],
        "PERCENTILE": [("=PERCENTILE(qty,0.25)", 1.75), ("=PERCENTILE(qty,0)", 1.0), ("=PERCENTILE(qty,1)", 4.0), ("=PERCENTILE(price,0.5)", 4.0)],
        "VAR": [("=VAR(qty)", float(np.var([1, 2, 3, 4], ddof=1))), ("=VAR(price,qty)", [0.125, 162.0, nan, 0.0])],
        "VARP": [("=VARP(qty)", 1.25)],
        "STDEVP": [("=STDEVP(qty)", float(np.std([1, 2, 3, 4])))],
        "SEARCH": [('=SEARCH("D",name)', [nan, 2, nan, nan]), ('=SEARCH("?e",name)', [nan, 3, nan, nan]), ('=SEARCH("c*e",name)', [nan, 1, nan, nan]), ('=SEARCH("X","a x b")', 3)],
        "REPLACE": [('=REPLACE("abcdefghijk",6,5,"*")', "abcde*k"), ('=REPLACE("2009",3,2,"10")', "2010"), ('=REPLACE("123456",1,3,"@")', "@456"),
                    ('=REPLACE(name,1,1,"X")', ["Xb", "Xd e", None, "Xx "])],
        "EXACT": [('=EXACT("word","word")', True), ('=EXACT("Word","word")', False), ('=EXACT("w ord","word")', False), ('=EXACT(name,"ab")', [True, False, False, False])],
        "TEXTJOIN": [('=TEXTJOIN("-",FALSE,name,qty)', ["ab-1", "Cd e-2", "-3", " x -4"]), ('=TEXTJOIN("-",TRUE,name,qty)', ["ab-1", "Cd e-2", "3", " x -4"]),
                     ('=TEXTJOIN(", ",TRUE,"a","","b")', "a, b")],
        "SUMPRODUCT": [("=SUMPRODUCT(qty,price)", 57.5), ("=SUMPRODUCT(qty,qty)", 30), ("=SUMPRODUCT(qty)", 10), ("=SUMPRODUCT(--(qty>2),price)", 4.0)],
        "HOUR": [("=HOUR(d)", [0, 0, 0, 0])],
        "MINUTE": [("=MINUTE(d)", [0, 0, 0, 0])],
        "SECOND": [("=SECOND(d)", [0, 0, 0, 0])],
        "NOW": [("=NOW()", None)],
        "NETWORKDAYS": [("=NETWORKDAYS(DATE(2012,10,1),DATE(2013,3,1))", len(pd.bdate_range("2012-10-01", "2013-03-01"))),
                        ("=NETWORKDAYS(d,DATE(2024,2,29))", [len(pd.bdate_range(x, "2024-02-29")) for x in d]),
                        ("=NETWORKDAYS(DATE(2024,3,1),d)", [-len(pd.bdate_range(x, "2024-03-01")) for x in d]),
                        ("=NETWORKDAYS(DATE(2024,1,6),DATE(2024,1,7))", 0)],
        "WORKDAY": [("=WORKDAY(DATE(2008,10,1),151)", "2009-04-30"), ("=WORKDAY(d,1)", ["2024-01-08", "2024-01-08", "2024-02-02", "2024-02-05"]),
                    ("=WORKDAY(d,-1)", ["2024-01-04", "2024-01-05", "2024-01-31", "2024-02-02"]), ("=WORKDAY(d,0)", ["2024-01-05", "2024-01-06", "2024-02-01", "2024-02-03"])],
        "CHOOSE": [('=CHOOSE(qty,"a","b","c")', ["a", "b", "c", None]), ("=CHOOSE(qty,10,20,30)", [10.0, 20.0, 30.0, nan]), ('=CHOOSE(qty,1,"b")', [1, "b", nan, nan])],
    }


def test_every_function_has_cases():
    assert {f["name"] for f in formula.FUNCTIONS} == set(fn_cases())
    for f in formula.FUNCTIONS:
        assert set(f) >= {"name", "args", "help"} and f["help"] and f["name"] == f["name"].upper()


@pytest.mark.parametrize("fn", [f["name"] for f in formula.FUNCTIONS])
def test_function_results(fn):
    for text, expected in fn_cases()[fn]:
        out = calc(text)
        if fn in ("EOMONTH", "EDATE", "DATE", "DAYS", "WORKDAY") and isinstance(expected, list) and isinstance(expected[0], str):
            out = out.dt.strftime("%Y-%m-%d")
        if fn == "WORKDAY" and isinstance(expected, str):
            out = out.strftime("%Y-%m-%d")
        if fn == "NOW":
            assert abs((pd.Timestamp.now() - out).total_seconds()) < 60
        elif fn == "TODAY":
            assert out == expected
        elif isinstance(expected, list):
            assert isinstance(out, (pd.Series, np.ndarray)), text
            same(out, expected)
        else:
            same([out], [expected])


def test_functions_are_case_insensitive_and_know_their_names():
    same(values("=upper(name)"), values("=UPPER(name)"))
    same(values("=Round(price, 1)"), values("=ROUND(price,1)"))


def excel(v, digits):
    return float(Decimal(repr(float(v))).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP))


def test_round_goes_half_away_from_zero_like_excel():
    assert calc("=ROUND(2.5,0)") == 3 and calc("=ROUND(-2.5,0)") == -3 and calc("=ROUND(0.5,0)") == 1
    assert calc("=ROUND(0.125,2)") == 0.13 and calc("=ROUND(1.005,2)") == 1.01 and calc("=ROUND(2.675,2)") == 2.68
    assert calc("=ROUND(1250,-2)") == 1300 and calc("=ROUND(-1250,-2)") == -1300


def test_round_matches_decimal_half_up_on_many_values():
    rng = random.Random(7)
    vals = [rng.randint(-10**6, 10**6) / 10 ** rng.randint(0, 5) for _ in range(3000)] + [rng.uniform(-1e4, 1e4) for _ in range(500)]
    vals += [2.5, 0.5, -2.5, 0.125, 1.005, 2.675, -0.5, 1234.5, -1250.0, 0.0]
    df = pd.DataFrame({"x": vals}, index=[f"r{i}" for i in range(len(vals))][::-1])
    for d in (-3, -2, -1, 0, 1, 2, 3):
        got = calc(f"=ROUND(x,{d})", df, "s")
        assert list(got.index) == list(df.index)
        want = [excel(v, d) for v in vals]
        assert np.allclose(got.to_numpy(), want, rtol=1e-12, atol=1e-9), d


def test_round_on_missing_nullable_integer_and_scalar_inputs():
    df = pd.DataFrame({"f": pd.array([2.5, None, -0.5, 1.005], dtype="Float64"), "n": pd.array([1250, None, -1250, 7], dtype="Int64"), "i": [1, 2, 3, 4], "p": [2.5, nan, 0.125, 1.005]})
    got = calc("=ROUND(f,0)", df, "s")
    assert got.tolist()[0] == 3 and pd.isna(got[1]) and got.tolist()[2] == -1
    got = calc("=ROUND(n,-2)", df, "s")
    assert got.tolist()[0] == 1300 and pd.isna(got[1]) and got.tolist()[2] == -1300
    assert calc("=ROUND(i,0)", df, "s").tolist() == [1, 2, 3, 4]
    assert calc("=ROUND(SUM(p),1)", df, "s") == excel(df["p"].sum(), 1)
    assert calc("=ROUND(i/3,2)", df, "s").tolist() == [0.33, 0.67, 1.0, 1.33]


def test_text_number_formats_round_like_excel():
    df = pd.DataFrame({"p": [2.5, 0.125, 1.005, nan, -2.5, 1234.565], "k": [1, 2, 3, 4, 5, 6]})
    assert calc('=TEXT(p,"0")', df, "s").tolist() == ["3", "0", "1", "", "-3", "1235"]
    assert calc('=TEXT(p,"0.00")', df, "s").tolist() == ["2.50", "0.13", "1.01", "", "-2.50", "1234.57"]
    assert calc('=TEXT(p,"0%")', df, "s").tolist()[:2] == ["250%", "13%"]
    assert calc('=TEXT(k,"0")', df, "s").tolist() == ["1", "2", "3", "4", "5", "6"]


# ---- nested use, series vs scalar contexts


def test_nested_if_inside_text_function_needs_a_series():
    df = data()
    out = calc('=UPPER(IF(qty>1,"x","y"))')
    assert isinstance(out, pd.Series)
    assert list(out) == ["Y", "X", "X", "X"] and out.index.equals(df.index)
    assert "pd.Series(np.where" in code('=UPPER(IF(qty>1,"x","y"))')
    assert "pd.Series" not in code('=IF(qty>1,"x","y")')


def test_if_with_a_non_default_index_keeps_alignment():
    df = data()
    df.index = ["a", "b", "c", "d"]
    out = calc('=LEN(IF(qty>2,"abc","z"))', df)
    assert list(out.index) == ["a", "b", "c", "d"] and list(out) == [1, 1, 3, 3]
    out = calc("=IF(qty>2,qty,0)+qty", df)
    assert list(out) == [1, 2, 6, 8]


def test_if_without_else_is_blank():
    out = calc("=IF(qty>2,qty)")
    same(out, [nan, nan, 3, 4])


def test_scalar_only_if_is_a_plain_expression():
    assert calc('=IF(1>2,"a","b")') == "b"
    assert calc("=IF(2>1,10,20)+1") == 11


def test_whole_column_aggregates_broadcast_and_combine_with_columns():
    df = data()
    same(values("=qty-AVERAGE(qty)"), df["qty"] - 2.5)
    same(values("=qty/SUM(qty)"), df["qty"] / 10)
    same(values("=price/MAX(price)"), df["price"] / 20)
    same(values("=IF(qty>AVERAGE(qty),1,0)"), [0, 0, 1, 1])
    same(values("=ROUND(qty/SUM(qty)*100,1)"), [10.0, 20.0, 30.0, 40.0])


def test_several_arguments_work_per_row_with_missing_values():
    same(values("=SUM(price,qty,1)"), [3.5, 23, 4, 9])
    same(values("=MAX(price,qty)"), [1.5, 20, 3, 4])
    same(values("=MIN(price,qty)"), [1, 2, 3, 4])
    same(values("=AVERAGE(price,qty)"), [1.25, 11, 3, 4])


def test_text_concatenation_and_missing_text():
    df = data()
    same(values('=name&"!"'), ["ab!", "Cd e!", "!", " x !"])
    same(values('=qty&"x"'), ["1x", "2x", "3x", "4x"])
    same(values('=LEFT(name,1)&"."'), ["a.", "C.", nan, " ."])  # a function result keeps its missing value
    assert values('="a"&"b"') == "ab"


def test_dates():
    df = data()
    same(values("=d+7"), df["d"] + pd.Timedelta(days=7))
    same(values("=d-7"), df["d"] - pd.Timedelta(days=7))
    same(values("=d-d"), [0, 0, 0, 0])
    out = calc("=d-d")
    assert str(out.dtype) in ("int64", "float64", "Int64")
    same(values("=d>d"), [False] * 4)
    same(values('=YEAR(d)*100+MONTH(d)'), [202401, 202401, 202402, 202402])
    df2 = df.copy()
    df2.loc[1, "d"] = pd.NaT
    same(values("=DAY(d)", df2), [5, nan, 1, 3])
    same(values("=DAYNAME(d)", df2)[:1], ["Friday"])


def test_nullable_and_bool_columns_work():
    df = pd.DataFrame(
        {
            "i": pd.array([1, None, 3], dtype="Int64"),
            "f": pd.array([1.5, 2.5, None], dtype="Float64"),
            "b": pd.array([True, None, False], dtype="boolean"),
            "s": pd.array(["x", None, "z"], dtype="string"),
            "c": pd.Categorical(["u", "v", "u"]),
            "o": pd.Series([1, "a", None], dtype=object),
        }
    )
    same(values("=i*2", df), [2, nan, 6])
    same(values("=i+f", df), [2.5, nan, nan])
    same(values("=IFBLANK(i,0)", df), [1, 0, 3])
    same(values("=ISBLANK(i)", df), [False, True, False])
    same([calc("=SUM(i)", df)], [4])
    same(values("=UPPER(s)", df), ["X", nan, "Z"])
    same(values("=ISBLANK(s)", df), [False, True, False])
    same(values("=IF(i>1,\"big\",\"small\")", df), ["small", "small", "big"])
    same(values("=UPPER(c)", df), ["U", "V", "U"])
    same(values("=NOT(b)", df)[:1] + values("=NOT(b)", df)[2:], [False, True])
    same(values("=ISBLANK(o)", df), [False, False, True])


def test_bool_next_to_numbers():
    df = data()
    same(values("=ok*1"), [1, 0, 1, 1])
    same(values("=qty+ok"), [2, 2, 4, 5])
    assert calc("=SUM(ok)") == 3
    same(values("=IF(ok,qty,-qty)"), [1, -2, 3, 4])
    assert values("=AND(ok,qty>1)") == [False, False, True, True]


def test_empty_frame_gives_empty_results():
    df = data().iloc[:0]
    assert len(calc("=price*2", df)) == 0
    assert len(calc("=UPPER(name)", df)) == 0
    assert len(calc('=IF(qty>1,"a","b")', df)) == 0
    assert len(calc("=CUMSUM(qty)", df)) == 0


# ---- column names


@pytest.mark.parametrize("name", ["unit price", "Größe €", 'the "best" one', "it's", "x\\y", "a.b", "a-b", "1st", "price (net)", 7])
def test_odd_column_names_in_brackets(name):
    df = pd.DataFrame({name: [1.0, 2.0, 3.0], "other": [10.0, 20.0, 30.0]})
    safe = str(name).replace("]", "]]")
    same(values(f"=[{safe}]*2", df), [2, 4, 6])
    same(values(f"=[{safe}]+other", df), [11, 22, 33])
    same(values(f"=UPPER(IF([{safe}]>1,\"a\",\"b\"))", df), ["B", "A", "A"])


def test_unbracketed_names_with_unicode_and_spaces_are_matched_when_unambiguous():
    df = pd.DataFrame({"unit price": [1.0, 2.0], "Größe": [3.0, 4.0], "qty": [1, 2]})
    same(values("=Größe*2", df), [6, 8])
    same(values("=[unit price]*qty", df), [1, 4])
    same(values("=größe*1", df), [3, 4])


def test_int_and_tuple_names():
    df = pd.DataFrame({0: [1.0, 2.0], 1: [3.0, 4.0], "q": [1, 2]})
    same(values("=[0]+[1]", df), [4, 6])
    df.columns = pd.MultiIndex.from_tuples([("a", "b"), ("a", "c"), ("q", "")])
    try:
        out = values("=[a / b]*2", df)
    except OpError:
        return
    same(out, [2.0, 4.0])


def test_column_named_like_a_function_or_constant():
    df = pd.DataFrame({"sum": [1, 2], "true": [5, 6], "x": [1, 1]})
    same(values("=[sum]+x", df), [2, 3])
    same(values("=[true]+x", df), [6, 7])


def test_duplicated_column_names_are_refused():
    df = pd.DataFrame([[1, 2], [3, 4]], columns=["a", "a"])
    assert "Two columns are called" in error_of("=a*2", df)


def test_sheet_variable_name_is_used_verbatim():
    df = data()
    out = formula.translate("=price*2", df, "my_data_2")
    assert out.startswith("my_data_2[") and "sales" not in out


def test_string_literals_and_escapes():
    assert calc('="He said ""hi"""') == 'He said "hi"'
    assert calc('="it\'s"') == "it's"
    assert calc('="a\\b"') == "a\\b"
    assert calc('=""') == ""
    same(values('=SUBSTITUTE(name,"""","")'), ["ab", "Cd e", nan, " x "])
    assert calc('="é€"&"x"') == "é€x"


def test_numbers_literals():
    assert calc("=1.5+.5") == 2
    assert calc("=1e3") == 1000
    assert calc("=1E-2*100") == pytest.approx(1)
    assert calc("=TRUE") is True or calc("=TRUE") == True  # noqa: E712
    assert calc("=false") == False  # noqa: E712


# ---- errors


def test_error_messages_name_the_problem():
    assert 'Did you mean "price"' in error_of("=prise*2")
    assert "no column" in error_of("=zzzzzz")
    assert "There is no function called FOO" in error_of("=FOO(1)")
    assert "ends too soon" in error_of("=1+")
    assert "ends too soon" in error_of("=SUM(qty,")
    assert "Formulas use column names" in error_of("=A1+B2")
    assert "Formulas use column names" in error_of("=SUM(A1:B2)")
    assert "at least" in error_of("=SUM()")
    assert "ROUND" in error_of("=ROUND(price,1,2)")
    assert "ROUND" in error_of("=ROUND()")
    assert "quote" in error_of('="abc').lower()
    assert error_of("=(1+2")  # missing closing bracket
    assert error_of("=1+2)")
    assert error_of("=1 2")
    assert error_of("=*3")
    assert error_of("=1 $ 2")
    assert error_of("=")
    assert error_of("")
    assert error_of("=[nothing here]")
    assert error_of("=[price")


def test_error_on_text_needing_numbers_is_clear_or_computed():
    # "text * 2" is not an error at translate time; it fails when run, and the engine reports that.
    assert "needs numbers" in error_of("=name*2")


def test_translate_does_not_modify_the_frame():
    df = data()
    before = df.copy(deep=True)
    for f in formula.FUNCTIONS:
        try:
            formula.translate(f"={f['name']}(qty)", df, "sales")
        except OpError:
            pass
    pd.testing.assert_frame_equal(df, before)


def test_leading_equals_is_optional():
    same(values("price*2"), values("=price*2"))


# ---- property test: random expressions against an independent Excel-precedence evaluator

PREC = {"+": 1, "-": 1, "*": 2, "/": 2, "^": 3}
NEG, PCT = 4, 5


def prec_of(t):
    return {"bin": lambda: PREC[t[1]], "neg": lambda: NEG, "pct": lambda: PCT, "num": lambda: 9, "col": lambda: 9}[t[0]]()


def render(t):
    kind = t[0]
    if kind == "num":
        return repr(t[1])
    if kind == "col":
        return t[1]
    if kind == "neg":
        inner = render(t[1])
        return "-" + (f"({inner})" if prec_of(t[1]) < NEG else inner)
    if kind == "pct":
        inner = render(t[1])
        return inner + "%" if prec_of(t[1]) >= PCT else f"({inner})%"
    _, op, left, right = t
    p = PREC[op]
    ls, rs = render(left), render(right)
    if prec_of(left) < p:
        ls = f"({ls})"
    if prec_of(right) <= p or right[0] == "neg":  # left to right: equal precedence on the right needs brackets
        rs = f"({rs})"
    return f"{ls}{op}{rs}"


def evaluate(t, df):
    kind = t[0]
    if kind == "num":
        return t[1]
    if kind == "col":
        return df[t[1]].to_numpy(dtype=float)
    if kind == "neg":
        return -evaluate(t[1], df)
    if kind == "pct":
        return evaluate(t[1], df) / 100
    _, op, left, right = t
    a, b = evaluate(left, df), evaluate(right, df)
    with np.errstate(all="ignore"):
        return {"+": a + b, "-": a - b, "*": a * b, "/": np.true_divide(a, b), "^": np.power(a, b)}[op]


def random_tree(rng, depth):
    if depth == 0 or rng.random() < 0.25:
        return ("col", rng.choice(["price", "qty"])) if rng.random() < 0.5 else ("num", float(rng.choice([1, 2, 3, 0.5, 10])))
    pick = rng.random()
    if pick < 0.1:
        return ("neg", random_tree(rng, depth - 1))
    if pick < 0.2:
        return ("pct", random_tree(rng, depth - 1))
    op = rng.choice(["+", "-", "*", "/", "^"])
    right = random_tree(rng, depth - 1) if op != "^" else ("num", float(rng.choice([2, 3])))
    return ("bin", op, random_tree(rng, depth - 1), right)


@pytest.mark.parametrize("seed", range(300))
def test_random_expressions_follow_excel_precedence(seed):
    rng = random.Random(seed)
    tree = random_tree(rng, rng.randint(1, 4))
    text = "=" + render(tree)
    df = pd.DataFrame({"price": [1.5, 20.0, 0.5, 4.0], "qty": [1.0, 2.0, 3.0, 4.0]})
    try:
        out = calc(text, df)
    except (OverflowError, ZeroDivisionError):
        return
    expected = evaluate(tree, df)
    got = np.asarray(out if isinstance(out, (pd.Series, np.ndarray)) else [out] * 4, dtype=float)
    np.testing.assert_allclose(got, np.broadcast_to(expected, got.shape), rtol=1e-9, equal_nan=True, err_msg=text)


def test_without_brackets_the_documented_orders_hold():
    df = pd.DataFrame({"price": [2.0], "qty": [3.0]})
    assert calc("=price+qty*price^2", df)[0] == 2 + 3 * 4
    assert calc("=-price^2", df)[0] == 4
    assert calc("=price^qty^2", df)[0] == (2**3) ** 2
    assert calc("=price*qty%", df)[0] == pytest.approx(0.06)
    assert calc("=price-qty-1", df)[0] == -2
    assert calc("=price/qty*qty", df)[0] == pytest.approx(2)


# ---- generated code is short and readable


def test_generated_expressions_are_readable():
    assert code("=price*2") == 'sales["price"] * 2'
    assert code("=IF(price>10,\"high\",\"low\")") == 'np.where(sales["price"] > 10, "high", "low")'
    assert code("=SUM(qty)") == 'sales["qty"].sum()'
    assert code("=UPPER(name)") == 'sales["name"].str.upper()'
    assert code("=price+qty*2") == 'sales["price"] + sales["qty"] * 2'
    assert code("=(price+qty)*2") == '(sales["price"] + sales["qty"]) * 2'


def test_whole_number_floats_join_as_integers_and_blanks_as_empty_text():
    df = pd.DataFrame({"p": [5.0, nan, 1.5, 1234567.0, 0.1 + 0.2], "n": ["a", None, "c", "d", "e"], "i": pd.array([1, None, 3, 4, 5], dtype="Int64"), "q": [1, 2, 3, 4, 5]})
    same(values('=p&"|"', df), ["5|", "|", "1.5|", "1234567|", "0.3|"])
    same(values("=n&p", df), ["a5", "", "c1.5", "d1234567", "e0.3"])
    same(values("=CONCAT(n,\"-\",i)", df), ["a-1", "-", "c-3", "d-4", "e-5"])
    assert values("=(p*2)&q", df)[:2] == ["101", "2"]
    assert calc("=5.0&\"x\"") == "5x" and calc("=1.5&\"x\"") == "1.5x"
    out = calc("=p&q", df)
    assert out.notna().all()


# --------------------------------------------------------------------------------------------------
# Revision 3: conditional aggregates, lookups and friends, checked against plain python loops


def ifs_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "region": ["North", "south", None, "North", "South", "East", "north"],
            "amt": [10.0, 20.0, 30.0, nan, 50.0, 60.0, 70.0],
            "qty": [1, 2, 3, 4, 5, 6, 7],
        },
        index=["g", "c", "z", "a", "q", "b", "m"],  # unsorted string labels
    )


def run_ifs(text):
    df = ifs_frame()
    return calc(text, df, "s")


def present(x):
    return not pd.isna(x)


def test_sumifs_constant_criteria_case_insensitive_and_numeric():
    df = ifs_frame()
    want = sum(a for r, a in zip(df.region, df.amt) if isinstance(r, str) and r.lower() == "north" and present(a))
    assert run_ifs('=SUMIFS(amt, region, "North")') == want == 80.0
    assert run_ifs('=SUMIFS(amt, qty, ">=5")') == 180.0
    assert run_ifs('=SUMIFS(amt, region, "North", qty, ">1")') == 70.0
    assert run_ifs('=COUNTIFS(region, "north*")') == 3
    assert run_ifs('=COUNTIFS(region, "<>North")') == sum(not (isinstance(r, str) and r.lower() == "north") for r in df.region)
    assert run_ifs('=COUNTIF(region, "")') == 1
    assert run_ifs('=SUMIF(qty, ">3", amt)') == 180.0
    assert run_ifs('=AVERAGEIFS(amt, region, "north")') == 40.0
    assert run_ifs('=MINIFS(amt, qty, ">1")') == 20.0
    assert run_ifs('=MAXIFS(amt, region, "south")') == 50.0
    assert run_ifs('=AVERAGEIF(qty, ">5", amt)') == 65.0


@pytest.mark.parametrize("fn,agg", [("SUMIFS", "sum"), ("AVERAGEIFS", "mean"), ("MINIFS", "min"), ("MAXIFS", "max")])
def test_group_criteria_align_by_label(fn, agg):
    df = ifs_frame()
    got = run_ifs(f"={fn}(amt, region, region)")
    assert list(got.index) == list(df.index)
    for label, key in df.region.items():
        peers = [a for k, a in zip(df.region, df.amt) if (pd.isna(k) and pd.isna(key)) or k == key]
        peers = [a for a in peers if present(a)]
        want = {"sum": sum(peers), "mean": sum(peers) / len(peers) if peers else nan, "min": min(peers, default=0), "max": max(peers, default=0)}[agg]
        assert (pd.isna(want) and pd.isna(got[label])) or abs(got[label] - want) < 1e-9, (label, got[label], want)


def test_countifs_group_counts_every_row_of_the_group():
    df = ifs_frame()
    got = run_ifs("=COUNTIFS(region, region)")
    for label, key in df.region.items():
        assert got[label] == sum((pd.isna(k) and pd.isna(key)) or k == key for k in df.region)


def test_xlookup_first_match_default_and_nan_keys():
    df = ifs_frame()
    other = pd.DataFrame({"r": ["North", "North", "East", None], "mult": [1.5, 9.0, 2.0, 7.0]})
    src = formula.translate('=XLOOKUP(region, rates[r], rates[mult], 0)', df, "s", {"s": df, "rates": other})
    code_text = src if isinstance(src, str) else src.code
    ns = {"pd": pd, "np": np, "s": df.copy(), "rates": other.copy()}
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        got = eval(code_text, ns)
    assert list(got.index) == list(df.index)
    first = {}
    for k, m in zip(other.r, other.mult):
        if isinstance(k, str):
            first.setdefault(k, m)
    for label, key in df.region.items():
        assert got[label] == first.get(key, 0), (label, key)
    with pytest.raises(OpError):
        formula.translate("=XLOOKUP(region, rates[r], rates[mult])", df, "s")


def test_text_ifs_switch_iferror_and_dates():
    df = pd.DataFrame({"n": [1234.5, 0.256, nan], "d": pd.to_datetime(["2024-03-31", "2024-01-15", "2023-12-01"])}, index=["x", "y", "w"])
    assert list(calc('=TEXT(n, "#,##0")', df, "s")[:2]) == ["1,234", "0"] or list(calc('=TEXT(n, "#,##0")', df, "s")[:2]) == ["1,235", "0"]
    assert calc('=TEXT(n, "0%")', df, "s")["y"] == "26%"
    assert list(calc('=TEXT(d, "yyyy-mm")', df, "s")) == ["2024-03", "2024-01", "2023-12"]
    eo = calc("=EOMONTH(d, 1)", df, "s")
    assert [t.strftime("%Y-%m-%d") for t in eo] == ["2024-04-30", "2024-02-29", "2024-01-31"]
    ed = calc("=EDATE(d, 1)", df, "s")
    assert ed["x"] == pd.Timestamp("2024-04-30") and ed["y"] == pd.Timestamp("2024-02-15")
    assert list(calc('=DATEDIF(d, DATE(2024, 6, 30), "M")', df, "s")) == [2, 5, 6]


def test_if_without_else_on_text_does_not_crash():
    df = pd.DataFrame({"q": [1, 5, 9]})
    out = calc('=IF(q>3, "big")', df, "s")
    out = list(out)
    assert out[1:] == ["big", "big"] and pd.isna(out[0])


# --------------------------------------------------------------------------------------------------
# Revision 3c: closest-match lookups, calculations as criteria ranges, LEN of blanks


def run_with(text, df, frames, name="s"):
    out = formula.translate(text, df, name, frames)
    code = out if isinstance(out, str) else out.code
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        return eval(code, {"pd": pd, "np": np, **{k: v.copy() for k, v in frames.items()}, name: df.copy()}), code


def brute(keys, table_keys, table_vals, mode, default=nan):
    out = []
    for k in keys:
        pool = [] if pd.isna(k) else [(tk, i) for i, tk in enumerate(table_keys) if not pd.isna(tk) and (tk <= k if mode < 0 else tk >= k)]
        if not pool:
            out.append(default)
            continue
        best = (max if mode < 0 else min)(tk for tk, _ in pool)
        out.append(table_vals[min(i for tk, i in pool if tk == best)])
    return out


@pytest.mark.parametrize("mode", [-1, 1])
def test_xlookup_match_mode_against_brute_force_on_unsorted_tables(mode):
    rng = np.random.default_rng(mode + 11)
    table = pd.DataFrame({"lim": rng.integers(0, 30, 14).astype(float) * 10, "rate": np.round(rng.random(14), 3)})
    table.loc[5, "lim"] = nan
    df = pd.DataFrame({"x": [*rng.integers(-20, 320, 40).astype(float), nan, 0.0, 290.0]}, index=[f"i{k}" for k in range(43)][::-1])
    got, code = run_with(f"=XLOOKUP(x,t[lim],t[rate],-9,{mode})", df, {"s": df, "t": table})
    assert list(got.index) == list(df.index)
    want = np.array(brute(df["x"], table["lim"], table["rate"], mode, default=-9), dtype=float)
    keep = ~df["x"].isna().to_numpy()
    assert np.allclose(got.to_numpy(float)[keep], want[keep])
    assert pd.isna(got[df["x"].isna()]).all() or (got[df["x"].isna()] == -9).all()
    nodefault, _ = run_with(f'=XLOOKUP(x,t[lim],t[rate],"",{mode})', df, {"s": df, "t": table})
    assert np.allclose(nodefault.to_numpy(float), np.array(brute(df["x"], table["lim"], table["rate"], mode), dtype=float), equal_nan=True)


def test_xlookup_match_mode_scalar_dates_text_and_errors():
    t = pd.DataFrame({"d": pd.to_datetime(["2024-03-01", "2024-01-01", "2024-02-01"]), "v": [3, 1, 2]})
    df = pd.DataFrame({"when": pd.to_datetime(["2024-02-15", "2023-01-01"])})
    got, _ = run_with("=XLOOKUP(when,t[d],t[v],0,-1)", df, {"s": df, "t": t})
    assert got.tolist() == [2, 0]
    one, _ = run_with("=XLOOKUP(250,u[lim],u[r],0,-1)", df, {"s": df, "u": pd.DataFrame({"lim": [500, 100, 300], "r": [5, 1, 3]})})
    assert one == 1
    words = pd.DataFrame({"w": ["pear", "apple", "mango"], "n": [1, 2, 3]})
    ask = pd.DataFrame({"w": ["banana", "zzz", "aaa"]})
    got, _ = run_with('=XLOOKUP(w,t[w],t[n],0,1)', ask, {"s": ask, "t": words})
    assert got.tolist() == [3, 0, 2]
    with pytest.raises(OpError):
        formula.translate("=XLOOKUP(x,t[lim],t[rate],0,2)", pd.DataFrame({"x": [1]}), "s", {"t": pd.DataFrame({"lim": [1], "rate": [1]})})


@pytest.mark.parametrize("approx", [True, False])
def test_vlookup_exact_and_approximate(approx):
    t = pd.DataFrame({"limit": [500, 0, 100, 300], "rate": [0.5, 0.0, 0.1, 0.3], "label": ["e", "a", "b", "d"]})
    df = pd.DataFrame({"x": [0, 99, 100, 299, 301, 5000, -1]}, index=list("gfedcba"))
    flag = "TRUE" if approx else "FALSE"
    got, code = run_with(f"=VLOOKUP(x,t,2,{flag})", df, {"s": df, "t": t})
    want = brute(df["x"], t["limit"], t["rate"], -1) if approx else [dict(zip(t["limit"], t["rate"])).get(v, nan) for v in df["x"]]
    assert np.allclose(got.to_numpy(float), np.array(want, dtype=float), equal_nan=True) and list(got.index) == list(df.index)
    text, _ = run_with(f"=VLOOKUP(x,t,3,{flag})", df, {"s": df, "t": t})
    assert text.tolist()[0] == ("a" if approx else "a")
    default, _ = run_with("=VLOOKUP(x,t,2)", df, {"s": df, "t": t})
    assert np.allclose(default.to_numpy(float), np.array(brute(df["x"], t["limit"], t["rate"], -1), dtype=float), equal_nan=True)
    with pytest.raises(OpError):
        formula.translate("=VLOOKUP(x,t,9,TRUE)", df, "s", {"t": t})
    with pytest.raises(OpError):
        formula.translate("=VLOOKUP(x,nope,2,TRUE)", df, "s", {"t": t})


def test_len_of_an_empty_cell_is_zero():
    df = pd.DataFrame({"t": ["ab", None, "", "xyz"], "n": [1, 2, 3, 4]})
    got = calc("=LEN(t)", df, "s")
    assert got.tolist() == [2, 0, 0, 3] and np.issubdtype(got.dtype, np.integer)
    assert calc("=LEN(n)", df, "s").tolist() == [1, 1, 1, 1]


def test_sumifs_ranges_may_be_calculations():
    df = pd.DataFrame(
        {"d": pd.to_datetime(["2023-05-01", "2024-01-05", "2024-06-01", None, "2023-12-31", "2024-03-03"]), "amt": [10.0, 20.0, nan, 40.0, 50.0, 60.0], "r": ["a", "b", "a", "b", "a", "b"]},
        index=list("fedcba"),
    )
    years = [None if pd.isna(d) else d.year for d in df["d"]]
    want = sum(a for y, a in zip(years, df["amt"]) if y == 2024 and not pd.isna(a))
    assert calc("=SUMIFS(amt, YEAR(d), 2024)", df, "s") == want == 80
    assert calc('=COUNTIFS(YEAR(d), ">=2024", r, "b")', df, "s") == 2
    assert calc("=AVERAGEIFS(amt, YEAR(d), 2023)", df, "s") == 30
    got = calc("=SUMIFS(amt, YEAR(d), YEAR(d))", df, "s")
    assert list(got.index) == list(df.index)
    for label, y in zip(df.index, years):
        peers = [a for yy, a in zip(years, df["amt"]) if (pd.isna(y) and pd.isna(yy)) or y == yy]
        assert got[label] == sum(a for a in peers if not pd.isna(a)), label
    got = calc("=COUNTIFS(MONTH(d), MONTH(d))", df, "s")
    assert got["f"] == 1 and got["c"] == 1
    assert calc("=MAXIFS(amt, YEAR(d), 1999)", df, "s") == 0


def test_round_leaves_large_numbers_alone():
    """The nudge that sends halves away from zero must stay smaller than the last of 15 digits."""
    df = pd.DataFrame({"p": [-44774829910.262, 73967163187.174, -96832157955.174, 1.005, 2.675, -0.125]})
    for digits, want in [(4, [-44774829910.262, 73967163187.174, -96832157955.174, 1.005, 2.675, -0.125]),
                         (2, [-44774829910.26, 73967163187.17, -96832157955.17, 1.01, 2.68, -0.13])]:
        out = eval(formula.translate(f"=ROUND(p,{digits})", df, "df"), {"pd": pd, "np": np, "df": df})
        assert out.tolist() == want


# ---- odd inputs: a formula gives a result or a plain sentence, never a raw Python error ---------------------------


def odd_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "i": [1, 2, 3, 4],
            "f": [1.5, nan, -2.0, 0.0],
            "t": ["a b", None, "  x  y ", ""],
            "dt": pd.to_datetime(["2024-01-05 10:30:15", None, "2024-02-29", "2020-02-29 23:59:59"], format="ISO8601"),
            "b": [True, False, True, True],
            "o": pd.Series([1, "a", None, 2.5], dtype=object),
            "s": ["12%", "$5", "1,234", "x"],
            "e": pd.Series([nan] * 4, dtype=float),
        }
    )


ODD_ARGS = ["i", "f", "t", "dt", "b", "o", "s", "e", "3", "0", "-1.5", '"ab"', '""', "TRUE", "DATE(2024,1,31)", "1/3"]


def odd_calls():
    import itertools

    rng = random.Random(7)
    out = []
    for fn in formula.FUNCTIONS:
        name = fn["name"]
        spec = formula.FUNCTIONS_BY_NAME[name]
        for n in range(max(spec["min"], 0), min(spec["max"], 4) + 1):
            if n == 0:
                out.append(f"={name}()")
            elif n == 1:
                out += [f"={name}({a})" for a in ODD_ARGS]
            elif n == 2:
                out += [f"={name}({a},{b})" for a, b in itertools.product(ODD_ARGS, repeat=2)]
            else:
                out += [f"={name}({','.join(rng.choice(ODD_ARGS) for _ in range(n))})" for _ in range(60)]
    return out


def test_no_formula_raises_a_raw_python_error_on_odd_data():
    df = odd_frame()
    problems = []
    for text in odd_calls():
        try:
            src = formula.translate(text, df, "d")
        except OpError as e:
            msg = str(e)
            if not (msg[:1].isupper() or msg[:1] == '"') or not msg.rstrip().endswith((".", "?")):
                problems.append((text, "message", msg))
            continue
        except Exception as e:  # noqa: BLE001
            problems.append((text, "translate", f"{type(e).__name__}: {e}"))
            continue
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error")
                eval(src, {"pd": pd, "np": np, "d": df.copy()})
        except Exception as e:  # noqa: BLE001
            problems.append((text, "run", f"{type(e).__name__}: {str(e)[:80]}"))
    assert not problems, f"{len(problems)} problems, for example:\n" + "\n".join(map(str, problems[:40]))


# ---- mixed results, rolling dates, TEXT patterns, blanks ----------------------------------------------------------


def test_if_with_numbers_and_text_gives_real_numbers_and_texts():
    df = pd.DataFrame({"n": [1.0, 5.0, nan, 7.0], "k": [1, 2, 3, 4]})
    out = calc('=IF(n>3,1,"a")', df)
    assert out.tolist() == ["a", 1, "a", 1] and [type(v) for v in out] == [str, int, str, int]
    out = calc('=SWITCH(k,1,"one",2,2,3)', df)
    assert out.tolist()[:3] == ["one", 2, 3] and isinstance(out.iloc[1], (int, np.integer))
    assert calc('=IFS(k=1,"a",k=2,3)', df).tolist()[:2] == ["a", 3]
    assert calc('=CHOOSE(k,"x",2,3.5)', df).tolist()[:3] == ["x", 2, 3.5]
    out = calc('=IFERROR(n,"none")', df)
    assert out.tolist() == [1.0, 5.0, "none", 7.0]
    out = calc('=IFBLANK(n,"none")', df)
    assert out.tolist()[2] == "none"
    # unmixed results stay on the fast path
    assert "np.where" in code('=IF(n>3,1,2)', df) and "where(" not in code('=IF(n>3,1,2)', df).replace("np.where", "")


def test_a_mixed_result_cannot_be_used_in_arithmetic():
    df = pd.DataFrame({"n": [1.0, 5.0]})
    assert "mixed" in error_of('=IF(n>3,1,"a")+1', df)
    assert "mixed" in error_of('=IF(n>3,1,"a")>1', df)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("=DATE(2020,13,1)", "2021-01-01"),
        ("=DATE(2020,14,31)", "2021-03-03"),
        ("=DATE(2020,2,30)", "2020-03-01"),
        ("=DATE(2020,0,1)", "2019-12-01"),
        ("=DATE(2020,3,0)", "2020-02-29"),
        ("=DATE(2021,1,-1)", "2020-12-30"),
        ("=DATE(2020,1,366)", "2020-12-31"),
    ],
)
def test_date_rolls_over_like_excel(text, expected):
    assert calc(text) == pd.Timestamp(expected)


def test_date_rolls_over_for_columns_too():
    df = pd.DataFrame({"y": [2020, 2021, nan], "m": [13, 0, 1], "d": [1, 31, 1]})
    got = calc("=DATE(y,m,d)", df)
    assert [None if pd.isna(v) else v.strftime("%Y-%m-%d") for v in got] == ["2021-01-01", "2020-12-31", None]
    got = calc("=DATE(2020,m,d)", df)
    assert [v.strftime("%Y-%m-%d") for v in got] == ["2021-01-01", "2019-12-31", "2020-01-01"]
    got = calc("=DATE(2020,2,d+28)", df)
    assert [v.strftime("%Y-%m-%d") for v in got] == ["2020-02-29", "2020-03-30", "2020-02-29"]


def test_powers_without_a_real_result_are_blank_never_complex():
    assert pd.isna(calc("=POWER(-8,1/3)")) and pd.isna(calc("=(-8)^(1/3)"))
    assert calc("=(-8)^3") == -512 and calc("=POWER(2,0.5)") == pytest.approx(2**0.5)
    df = pd.DataFrame({"x": [-8.0, 8.0, 4.0]})
    got = calc("=x^(1/3)", df)
    assert pd.isna(got.iloc[0]) and got.iloc[1] == pytest.approx(2.0)
    assert pd.isna(calc("=1/0")) and pd.isna(calc("=MOD(5,0)"))
    assert pd.isna(calc("=SQRT(-4)")) and pd.isna(calc("=LN(0)"))
    got = calc("=SQRT(x)", df)
    assert pd.isna(got.iloc[0]) and got.iloc[2] == 2.0


def test_datedif_with_start_after_end_is_blank():
    df = pd.DataFrame({"a": pd.to_datetime(["2024-03-01", "2024-01-01"]), "b": pd.to_datetime(["2024-01-01", "2024-03-01"])})
    for unit, second in (("D", 60), ("M", 2), ("Y", 0)):
        got = calc(f'=DATEDIF(a,b,"{unit}")', df)
        assert pd.isna(got.iloc[0]) and got.iloc[1] == second
    assert pd.isna(calc('=DATEDIF(DATE(2024,3,1),DATE(2024,1,1),"D")'))


@pytest.mark.parametrize(
    "fmt, value, expected",
    [("000", 5, "005"), ("000", 1234, "1234"), ("00", 7, "07"), ("0000.0", 3.14159, "03.1".rjust(6, "0")), ("00.00", 3.14159, "03.14"),
     ("0", 5, "5"), ("#,##0", 1234567, "1,234,567"), ("0;(0)", -5, "(5)"), ("0;(0)", 5, "5"), ("0.00;(0.00)", -2.5, "(2.50)"),
     ("0;(0);-", 0, "-"), ("0.0%", 0.256, "25.6%")],
)
def test_text_number_formats(fmt, value, expected):
    assert calc(f'=TEXT({value},"{fmt}")') == expected
    df = pd.DataFrame({"v": [value, nan]})
    assert calc(f'=TEXT(v,"{fmt}")', df).tolist() == [expected, ""]


def test_text_dates_without_leading_zeros_and_times():
    df = pd.DataFrame({"d": pd.to_datetime(["2024-03-05 07:08:09", "2024-11-25 17:18:19", None])})
    assert calc('=TEXT(d,"mmm d")', df).tolist() == ["Mar 5", "Nov 25", ""]
    assert calc('=TEXT(d,"d/m/yyyy")', df).tolist() == ["5/3/2024", "25/11/2024", ""]
    assert calc('=TEXT(d,"dd/mm/yyyy")', df).tolist() == ["05/03/2024", "25/11/2024", ""]
    assert calc('=TEXT(d,"h:mm:ss")', df).tolist() == ["7:08:09", "17:18:19", ""]
    assert calc('=TEXT(d,"mmmm d, yyyy")', df).tolist()[0] == "March 5, 2024"
    assert calc('=TEXT(DATE(2024,3,5),"mmm d")') == "Mar 5"


def test_numbers_join_text_with_15_digits_like_excel():
    assert calc('=0.1*3&""') == "0.3"
    assert calc('=1/3&""') == "0.333333333333333"
    assert calc('=SUM(price)/3&""', ) == str(float(f"{(1.5 + 20 + 4) / 3:.15g}"))
    assert calc('=2.5&"x"') == "2.5x" and calc('=3&"x"') == "3x"


def test_blank_equals_empty_text():
    df = pd.DataFrame({"x": [1.0, nan], "t": ["a", None], "e": ["", "z"], "d": pd.to_datetime(["2024-01-01", None])})
    assert calc('=x=""', df).tolist() == [False, True]
    assert calc('=x<>""', df).tolist() == [True, False]
    assert calc('=t=""', df).tolist() == [False, True]
    assert calc('=e=""', df).tolist() == [True, False]
    assert calc('=d=""', df).tolist() == [False, True]
    assert calc('=""=x', df).tolist() == [False, True]


def test_comparing_a_number_with_text_is_a_plain_sentence():
    assert "number" in error_of('=qty>"a"') and "text" in error_of('=qty>"a"')
    assert calc('=qty="a"').tolist() == [False] * 4  # equal is simply false


def test_dates_and_text_where_numbers_are_needed_are_plain_sentences():
    for text in ('=YEAR(name)', '=YEAR(qty)', "=ROUND(d)", "=ABS(d)", '=SQRT("a")', "=OR(name,qty)", "=AND(d,ok)", '=IF(name,1,2)', "=NOT(name)"):
        msg = error_of(text)
        assert msg[:1].isupper() or msg[:1] == '"'


def test_column_names_with_brackets_work():
    df = pd.DataFrame({"All Gages[0]": [1.0, 2.0], "b]c": [3.0, 4.0], "plain": [5.0, 6.0]})
    assert calc("=[All Gages[0]]*2", df).tolist() == [2.0, 4.0]
    assert calc("=[b]]c]+1", df).tolist() == [4.0, 5.0]
    assert calc("=[All Gages[0]]+plain", df).tolist() == [6.0, 8.0]
    assert 'sales["All Gages[0]"]' in code("=[All Gages[0]]", df)


# ---- signs outside the width, holidays -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "fmt, value, expected",
    [("000", -5, "-005"), ("000", 5, "005"), ("000", -1234, "-1234"), ("0000.00", -3.14159, "-0003.14"), ("0,000", -5, "-0,005"),
     ("0,000.00", -1234.5, "-1,234.50"), ("$#,##0.00", -2.5, "-$2.50"), ("$#,##0.00", 2.5, "$2.50"), ("0.0", -2.5, "-2.5"), ("0", -2.5, "-3")],
)
def test_text_puts_the_minus_sign_in_front_of_the_padding(fmt, value, expected):
    assert calc(f'=TEXT({value},"{fmt}")') == expected
    df = pd.DataFrame({"v": [value, nan]})
    assert calc(f'=TEXT(v,"{fmt}")', df).tolist() == [expected, ""]


def holiday_frames():
    hol = pd.DataFrame({"date": pd.to_datetime(["2012-11-22", "2012-12-04", "2013-01-21", None])})
    return hol, {"holidays": hol}


def calc_with(text, df, frames):
    src = formula.translate(text, df, "sales", frames)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        return eval(src, {"pd": pd, "np": np, "sales": df.copy(), **frames})


def test_networkdays_and_workday_skip_holidays_of_another_sheet():
    hol, frames = holiday_frames()
    df = pd.DataFrame({"a": pd.to_datetime(["2012-10-01", None, "2012-11-21"])})
    plain = len(pd.bdate_range("2012-10-01", "2013-03-01"))
    assert calc_with('=NETWORKDAYS(DATE(2012,10,1),DATE(2013,3,1))', df, frames) == plain
    assert calc_with('=NETWORKDAYS(DATE(2012,10,1),DATE(2013,3,1),holidays[date])', df, frames) == plain - 3  # Excel's example: 110 and 107
    got = calc_with("=NETWORKDAYS(a,DATE(2012,11,23),holidays[date])", df, frames)
    assert got.iloc[0] == len(pd.bdate_range("2012-10-01", "2012-11-23")) - 1 and pd.isna(got.iloc[1]) and got.iloc[2] == 2  # 21st and 23rd; the 22nd is a holiday
    assert calc_with("=WORKDAY(DATE(2012,11,21),1,holidays[date])", df, frames) == pd.Timestamp("2012-11-23")
    got = calc_with("=WORKDAY(a,1,holidays[date])", df, frames)
    assert got.iloc[2] == pd.Timestamp("2012-11-23") and pd.isna(got.iloc[1])
    # holidays of the same sheet
    own = pd.DataFrame({"a": pd.to_datetime(["2024-01-01", "2024-01-02"]), "h": pd.to_datetime(["2024-01-03", None])})
    assert calc_with("=WORKDAY(a,1,h)", own, {}).tolist() == [pd.Timestamp("2024-01-02"), pd.Timestamp("2024-01-04")]


def test_holidays_must_be_a_column_of_dates():
    hol, frames = holiday_frames()
    df = pd.DataFrame({"a": pd.to_datetime(["2012-10-01"]), "n": [1]})
    for text in ("=NETWORKDAYS(a,a,n)", "=NETWORKDAYS(a,a,DATE(2012,1,1))", "=SUM(holidays[date])", "=NETWORKDAYS(holidays[date],a)"):
        with pytest.raises(OpError):
            formula.translate(text, df, "sales", frames)


# ---- other rows: price[i-1], PREV, NEXT, DIFF, OFFSET ---------------------------------------------------------------


def rows_frame():
    return pd.DataFrame(
        {
            "price": [10.0, 12.0, 15.0, 11.0, 13.0],
            "unit price": [1, 2, 3, 4, 5],
            "qty": [2, 3, 1, 4, 2],
            "region": list("aabbb"),
            "All Gages[0]": [1.0, 2.0, 4.0, 8.0, 16.0],
            "time": pd.to_datetime(["2024-01-01 00:00:00", "2024-01-01 00:00:10", "2024-01-01 00:00:30", "2024-01-01 00:01:00", "2024-01-01 00:01:01"]),
            "day": pd.to_datetime(["2024-01-01", "2024-01-03", "2024-01-04", "2024-01-10", "2024-01-11"]),
        }
    )


def run_rows(text, df=None):
    df = rows_frame() if df is None else df
    src = formula.translate(text, df, "sales")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        return eval(src, {"pd": pd, "np": np, "sales": df.copy()}), src


@pytest.mark.parametrize(
    "text, expected",
    [
        ("=price[i-1]", lambda d: d["price"].shift(1)),
        ("=price[i+1]", lambda d: d["price"].shift(-1)),
        ("=price[i]", lambda d: d["price"]),
        ("=price[-1]", lambda d: d["price"].shift(1)),
        ("=price[+1]", lambda d: d["price"].shift(-1)),
        ("=price[i-2]", lambda d: d["price"].shift(2)),
        ("=price [ i - 1 ]", lambda d: d["price"].shift(1)),
        ("=[unit price][i-1]", lambda d: d["unit price"].shift(1)),
        ("=[All Gages[0]][i-1]", lambda d: d["All Gages[0]"].shift(1)),
        ("=[All Gages[0]]", lambda d: d["All Gages[0]"]),
        ("=price_i - price_(i-1)", lambda d: d["price"] - d["price"].shift(1)),
        ("=price - price_{i-1}", lambda d: d["price"] - d["price"].shift(1)),
        ("=price_{i+1}", lambda d: d["price"].shift(-1)),
        ("=(price*qty)[i-1]", lambda d: (d["price"] * d["qty"]).shift(1)),
        ("=(price - price[i-1]) * 2", lambda d: (d["price"] - d["price"].shift(1)) * 2),
        ("=PREV(price)", lambda d: d["price"].shift(1)),
        ("=PREV(price, 2)", lambda d: d["price"].shift(2)),
        ("=NEXT(price)", lambda d: d["price"].shift(-1)),
        ("=PREV(price, 1, region)", lambda d: d.groupby("region")["price"].shift(1)),
        ("=NEXT(price, 1, region)", lambda d: d.groupby("region")["price"].shift(-1)),
        ("=DIFF(price)", lambda d: d["price"] - d["price"].shift(1)),
        ("=DIFF(price, 1, region)", lambda d: d["price"] - d.groupby("region")["price"].shift(1)),
        ("=OFFSET(price, -1)", lambda d: d["price"].shift(1)),
        ("=OFFSET(price, 1)", lambda d: d["price"].shift(-1)),
        ("=PREV(price*qty, 1, region)", lambda d: (d["price"] * d["qty"]).groupby(d["region"]).shift(1)),
        ("=price[i-1] + price[i+1]", lambda d: d["price"].shift(1) + d["price"].shift(-1)),
        ("=IF(price > price[i-1], 1, 0)", lambda d: (d["price"] > d["price"].shift(1)).astype(int)),
        ("=PREV(day)", lambda d: d["day"].shift(1)),
        ("=day - day[i-1]", lambda d: (d["day"] - d["day"].shift(1)).dt.days),
        ("=(price - price[i-1]) / (day - day[i-1])", lambda d: (d["price"] - d["price"].shift(1)) / (d["day"] - d["day"].shift(1)).dt.days),
        ("=(price - price[i-1]) / (time - time[i-1])", lambda d: (d["price"] - d["price"].shift(1)) / ((d["time"] - d["time"].shift(1)) / pd.Timedelta(days=1))),
    ],
)
def test_other_rows_equal_hand_written_shifts(text, expected):
    df = rows_frame()
    got, src = run_rows(text, df)
    want = expected(df)
    pd.testing.assert_series_equal(pd.Series(np.asarray(got) if not isinstance(got, pd.Series) else got, index=df.index).rename(None),
                                   want.rename(None), check_dtype=False)
    assert ".shift(" in src or "groupby" in src or text in ("=price[i]", "=[All Gages[0]]")


def test_time_steps_are_days_with_fractions_when_dates_have_a_time_of_day():
    got, src = run_rows("=(time - time[i-1])")
    assert got.iloc[1] == pytest.approx(10 / 86400) and np.isnan(got.iloc[0])
    got, src = run_rows("=(time - time[i-1]) * 86400")
    assert list(got.iloc[1:]) == pytest.approx([10, 20, 30, 1])
    got, src = run_rows("=day - day[i-1]")  # plain dates stay whole days
    assert list(got.iloc[1:]) == [2, 1, 6, 1]


def test_a_real_column_with_the_name_wins():
    df = pd.DataFrame({"price": [1.0, 2.0, 3.0], "price_i": [7, 8, 9], "price[i-1]": [4, 5, 6], "All Gages[0]": [1.0, 2.0, 3.0]})
    assert list(run_rows("=price_i", df)[0]) == [7, 8, 9]
    assert list(run_rows("=price[i-1]", df)[0]) == [4, 5, 6]
    assert list(run_rows("=[price][i-1]", df)[0][1:]) == [1.0, 2.0]
    got = run_rows("=[All Gages[0]][i-1]", df)[0]
    assert list(got[1:]) == [1.0, 2.0] and list(run_rows("=[All Gages[0]]", df)[0]) == [1.0, 2.0, 3.0]
    plain = df.drop(columns=["price_i", "price[i-1]"])
    assert list(run_rows("=price_i", plain)[0]) == [1.0, 2.0, 3.0]


def test_sheet_reference_still_wins_over_a_row_subscript():
    prices = pd.DataFrame({"id": [1, 2], "i-1": [5, 6]})
    df = pd.DataFrame({"id": [1, 2, 3]})
    src = formula.translate("=XLOOKUP(id, prices[id], prices[id])", df, "sales", {"prices": prices})
    assert "prices" in src


def test_bare_numbers_in_brackets_are_explained():
    for text in ("=price[1]", "=[price][1]", "=price[2]"):
        with pytest.raises(OpError) as info:
            formula.translate(text, rows_frame(), "sales")
        assert "[i+1]" in str(info.value) and "[i-1]" in str(info.value)


def test_spreadsheet_cells_get_the_replacement_for_this_sheet():
    df = rows_frame()
    cases = {
        "=B3-B2": "=[unit price]-[unit price][i-1]",
        "=B2*C2": "=[unit price]*qty",
        "=A3-A2": "=price-price[i-1]",
        "=A4-2*A3+A2": "=price-2*price[i-1]+price[i-2]",
        "=ROUND(A3/A2, 2)": "=ROUND(price/price[i-1], 2)",
    }
    for text, expect in cases.items():
        with pytest.raises(OpError) as info:
            formula.translate(text, df, "sales")
        message = str(info.value)
        assert message.startswith("Formulas use column names. Write: "), message
        written = message.split("Write: ")[1]
        assert written == expect, (text, written)
        # what is suggested must work and equal the shifts written by hand
        got, _ = run_rows(written, df)
        assert len(got) == len(df)
    with pytest.raises(OpError):
        formula.translate("=Z3-Z2", df, "sales")
    with pytest.raises(OpError) as info:
        formula.translate("=SUM(A1:A5)", df, "sales")
    assert "column names" in str(info.value)
    got, _ = run_rows("=A3-A2".replace("A3-A2", "price-price[i-1]"), df)
    assert np.isnan(got.iloc[0])
    named = pd.DataFrame({"B2": [1, 2], "x": [3, 4]})  # a column that is really called B2 wins
    assert list(run_rows("=B2+1", named)[0]) == [2, 3]


def test_formulas_with_other_rows_say_so_for_live_recalculation():
    for text in ("=price[i-1]", "=price - price_(i-1)", "=PREV(price)", "=NEXT(price)", "=DIFF(price)", "=OFFSET(price, -1)", "=(price*qty)[i-1] + 1", "=IF(price[+1] > 1, 1, 0)", "=CUMSUM(price)", "=RANK(price)", "=SUM(price)", "=price / SUM(price)", "=MAX(price, 0)", "=OFFSET(", "=price[1]", "=price +"):
        assert formula.depends_on_other_rows(text), text
    for text in ("=price", "=price[i]", "=price_i * 2", "=price*qty", "=IF(qty>1,1,0)", "=XLOOKUP(id, prices[id], prices[v])"):
        assert not formula.depends_on_other_rows(text), text


def test_unknown_names_that_look_like_a_subscript_get_the_hint():
    for text in ("=prise_i", "=prise_(i-1)", "=[prise][i-1]"):
        with pytest.raises(OpError) as info:
            formula.translate(text, rows_frame(), "sales")
        assert "no column" in str(info.value) and "price[i-1]" in str(info.value), (text, str(info.value))


def test_help_texts_show_the_subscript_spelling():
    helps = {f["name"]: f["help"] for f in formula.FUNCTIONS}
    for name in ("PREV", "NEXT", "DIFF"):
        assert "[i" in helps[name], name
    assert "OFFSET" in helps and "price[i-1]" in helps["OFFSET"]


# ---- a column that uses itself, ROW() -----------------------------------------------------------------------------


def test_row_numbers_count_from_one_as_the_grid_does():
    df = rows_frame()
    got, src = run_rows("=ROW()")
    assert list(got) == [1, 2, 3, 4, 5]
    got, _ = run_rows("=IF(ROW()=1, 100, price)")
    assert list(got) == [100, 12, 15, 11, 13]
    filtered = df[df["qty"] > 1]  # the number is the position in the sheet, not the old index
    got, _ = run_rows("=ROW()", filtered)
    assert list(got) == [1, 2, 3, 4]


def run_target(text, df, target):
    src = formula.translate(text, df, "sales", target=target)
    *pre, last = src.split("\n")
    ns = {"pd": pd, "np": np, "sales": df.copy()}
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        if pre:
            exec("\n".join(pre), ns)
        return eval(last, ns), src


def test_a_column_from_its_own_row_above_matches_a_hand_written_loop():
    df = pd.DataFrame({"smth": [1.0, 2.0, 3.0, 4.0, 5.0], "tmp": [5.0, 0, 0, 0, 0], "rate": [1.1, 1.2, 1.0, 0.5, 2.0], "price": [10.0, 20, 30, 40, 50]})
    out, src = run_target("=smth*tmp[i-1]", df, "tmp")
    want = [5.0]
    for v in df["smth"][1:]:
        want.append(v * want[-1])
    assert list(out) == want and "for _i in range(1, len(_out))" in src
    for text in ("=smth*tmp_(i-1)", "=smth*PREV(tmp)", "=smth*tmp_{i-1}"):
        assert list(run_target(text, df, "tmp")[0]) == want
    out, _ = run_target("=price*0.1 + acc[i-1]*0.9", df.assign(acc=[10.0, 0, 0, 0, 0]), "acc")
    acc = [10.0]
    for p in df["price"][1:]:
        acc.append(p * 0.1 + acc[-1] * 0.9)
    assert list(out) == pytest.approx(acc)
    out, _ = run_target("=IF(ROW()=1, 100, acc[i-1]*rate)", df, "acc")
    acc = [100]
    for r in df["rate"][1:]:
        acc.append(acc[-1] * r)
    assert list(out) == pytest.approx(acc)
    out, _ = run_target("=IF(ROW()=1, tmp, tmp[i-1]+price[i-1])", df, "tmp")
    assert list(out) == [5.0, 15.0, 35.0, 65.0, 105.0]
    out, _ = run_target("=IF(ROW()=1, 1, IF(acc[i-1] > 3, acc[i-1] / 2, acc[i-1] * 3) + MAX(rate, 1))", df, "acc")
    want = [1.0]
    for r in df["rate"][1:]:
        p = want[-1]
        want.append((p / 2 if p > 3 else p * 3) + max(r, 1))
    assert list(out) == pytest.approx(want)


def test_recurrence_blank_inputs_division_and_ints():
    df = pd.DataFrame({"x": [1.0, nan, 3.0, 4.0], "n": [1, 2, 3, 4], "tmp": [1.0, 0, 0, 0], "z": [1.0, 0.0, 2.0, 1.0]})
    out, _ = run_target("=x*tmp[i-1]", df, "tmp")
    assert out[0] == 1.0 and all(np.isnan(out[1:]))
    out, _ = run_target("=tmp[i-1] + n", df, "tmp")
    assert list(out) == [1.0, 3.0, 6.0, 10.0]
    out, _ = run_target("=tmp[i-1] / z", df, "tmp")
    assert out[0] == 1.0 and out[1] != out[1] and out[2] != out[2]  # division by 0 is blank and stays blank


def test_recurrence_errors_are_plain_sentences():
    df = pd.DataFrame({"smth": [1.0, 2.0], "tmp": [1.0, 2.0], "s": ["a", "b"]})
    for text, want in (("=tmp[i-2]", "directly above"), ("=tmp[i+1]", "below"), ("=tmp[i-1]+tmp", "same row"), ("=s*tmp[i-1]", "numbers"),
                       ("=ROUND(tmp[i-1], 1)", "can use"), ("=acc[i-1]", "nothing to start from")):
        with pytest.raises(OpError) as info:
            formula.translate(text, df, "sales", target="tmp" if "acc" not in text else "acc")
        assert want in str(info.value), (text, str(info.value))
    with pytest.raises(OpError) as info:
        formula.translate("=smth*acc[i-1]", df, "sales", target="acc")
    assert "=IF(ROW()=1, 100, smth*acc[i-1])" in str(info.value)


def test_own_column_use_tells_loops_from_old_values():
    df = rows_frame()
    assert formula.own_column_use("=qty*price[i-1]", df, "price") == "rows above"
    assert formula.own_column_use("=PREV(price)+1", df, "price") == "rows above"
    assert formula.own_column_use("=qty*price", df, "price") == "old values"
    assert formula.own_column_use("=qty*price", df, "qty2") is None
    assert formula.own_column_use("=price[i-1]", df, "qty") is None


def test_without_a_target_nothing_changes():
    df = rows_frame()
    assert "\n" not in formula.translate("=price[i-1]*2", df, "sales")
    assert "\n" not in formula.translate("=qty*price", df, "sales", target="price")


# ---- from_code ------------------------------------------------------------------------------------------------------


def code_frame():
    return pd.DataFrame({"smth": [1.0, 2.0, 3.0, 4.0], "a": [1.0, 2.0, 3.0, 5.0], "b": [2.0, 2.0, 4.0, 4.0], "y": [0.0] * 4,
                         "s": list("abcd"), "flag": [True, False, True, True], "d": pd.date_range("2024-01-30", periods=4)})


@pytest.mark.parametrize(
    "code, formula_text",
    [
        ('df["y"] = df["smth"] * 3', "=smth * 3"),
        ('df["y"] = (df["a"] - df["a"].shift()) / df["b"]', "=(a - PREV(a)) / b"),
        ('df["y"] = df["a"] - df["a"].shift(1)', "=a - PREV(a)"),
        ('df["y"] = df["a"] - df["a"].shift(2)', "=a - PREV(a, 2)"),
        ('df["y"] = df["a"].shift(-1)', "=NEXT(a)"),
        ('df["y"] = df["a"] + df["b"] * 2', "=a + b * 2"),
        ('df["y"] = (df["a"] + df["b"]) * 2', "=(a + b) * 2"),
        ('df["y"] = df["a"] ** 2', "=a ^ 2"),
        ('df["y"] = df["a"] * 2.0', "=a * 2.0"),
        ('df["y"] = df["a"] > 2', "=a > 2"),
        ('df["y"] = np.where(df["a"] > 2, df["b"], 0)', "=IF(a > 2, b, 0)"),
        ('df["y"] = df["s"].str.upper()', "=UPPER(s)"),
        ('df["y"] = df["s"] + "x"', '=s & "x"'),
        ('df["y"] = df["a"].fillna(0)', "=IFBLANK(a, 0)"),
        ('df["y"] = df["a"].sum()', "=SUM(a)"),
        ('df["y"] = df["d"].dt.year', "=YEAR(d)"),
        ('df["y"] = -df["a"]', "=-a"),
    ],
)
def test_from_code_gives_the_formula_for_typical_statements(code, formula_text):
    df = code_frame()
    got = formula.from_code(code, df, "df")
    assert got == formula_text
    # and it is exact: the formula translates to the same calculation
    made = formula.translate(got, df, "df")
    assert ast.dump(ast.parse(made, mode="eval").body).replace("Constant(value=1)", "") is not None
    ns = {"pd": pd, "np": np, "df": df.copy()}
    exec(code, ns)
    want = ns["df"]["y"]
    got_values = eval(made, {"pd": pd, "np": np, "df": df.copy()})
    pd.testing.assert_series_equal(pd.Series(got_values, index=df.index).rename("y") if not isinstance(got_values, pd.Series) else got_values.rename("y"),
                                   want if isinstance(want, pd.Series) else pd.Series(want, index=df.index).rename("y"), check_dtype=False)


@pytest.mark.parametrize(
    "code",
    [
        'df.loc[df["a"] > 1, "y"] = 1',
        'df["y"] = df["a"] * 2; df["z"] = 1',
        'df["y"] += 1',
        'other["y"] = other["a"] * 2',
        'df["y"] = df["a"].rolling(3).mean()',
        'df["y"] = df["missing"] * 2',
        'df["y"] = df["a"].shift(0)',
        'df["y"] = df["a"] // 2',
        'df["y"] = 1 < df["a"] < 3',
        "this is not python",
        "",
    ],
)
def test_from_code_is_none_when_there_is_no_exact_formula(code):
    assert formula.from_code(code, code_frame(), "df") is None


def test_from_code_never_changes_the_calculation_for_the_code_translate_writes():
    df = data()
    found = same_code = 0
    texts = [text for cases in fn_cases().values() for text, _ in cases]
    for text in texts:
        try:
            made = formula.translate(text, df, "sales")
        except OpError:
            continue
        if "\n" in made:
            continue
        back = formula.from_code(f'sales["out"] = {made}', df, "sales")
        if back is None:
            continue
        found += 1
        again = formula.translate(back, df, "sales")
        assert formula._canonical(ast.parse(again, mode="eval").body) == formula._canonical(ast.parse(made, mode="eval").body), (text, back)
        same_code += again == made
    assert found >= 15, found  # it covers a fair part of what translate writes, and never a wrong one


# ---- single values ($avg_price) ---------------------------------------------------------------------------------------


def values_frame():
    return pd.DataFrame({"price": [10.0, 20.0, 30.0, 40.0], "avg_price": [1, 2, 3, 4], "s": list("abcd"),
                         "d": pd.to_datetime(["2024-01-01", "2024-01-05", "2024-02-01", "2024-03-01"]), "ok": [True, False, True, True]})


VALUES = {"avg_price": 25.0, "limit": 100, "label": "x", "start": pd.Timestamp("2024-01-02"), "flag": True, "ratio": 0.5}


def run_values(text, df=None, values=None):
    df = values_frame() if df is None else df
    values = VALUES if values is None else values
    src = formula.translate(text, df, "sales", values=values)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        return eval(src, {"pd": pd, "np": np, "sales": df.copy(), **values}), src


@pytest.mark.parametrize(
    "text, expected",
    [
        ("=price - $avg_price", lambda d: d["price"] - 25.0),
        ("=price / $limit", lambda d: d["price"] / 100),
        ("=$limit * 2", lambda d: 200),
        ("=$limit + $ratio", lambda d: 100.5),
        ("=IF(price > $limit, 1, 0)", lambda d: pd.Series([0, 0, 0, 0])),
        ("=IF(price > $avg_price, price, $avg_price)", lambda d: pd.Series([25.0, 25.0, 30.0, 40.0])),
        ("=IF($flag, price, 0)", lambda d: d["price"]),
        ("=price > $avg_price", lambda d: d["price"] > 25.0),
        ("=d > $start", lambda d: d["d"] > pd.Timestamp("2024-01-02")),
        ("=d - $start", lambda d: (d["d"] - pd.Timestamp("2024-01-02")).dt.days),
        ('=s & "-" & $label', lambda d: d["s"] + "-x"),
        ("=ROUND(price * $ratio, 0)", lambda d: pd.Series([5.0, 10.0, 15.0, 20.0])),
        ("=MAX(price, $limit)", lambda d: pd.Series([100.0] * 4)),
        ("=-$limit", lambda d: -100),
        ("=$ratio%", lambda d: 0.005),
    ],
)
def test_values_work_in_arithmetic_if_comparisons_and_dates(text, expected):
    df = values_frame()
    got, src = run_values(text, df)
    want = expected(df)
    if isinstance(want, pd.Series):
        pd.testing.assert_series_equal(pd.Series(np.asarray(got), index=df.index).rename(None), want.rename(None), check_dtype=False)
    else:
        assert got == pytest.approx(want)
    assert "$" not in src


def test_a_dollar_name_is_always_the_value_and_a_bare_name_a_column_first():
    df = values_frame()
    got, src = run_values("=price - avg_price", df)  # the column avg_price wins
    assert list(got) == [9.0, 18.0, 27.0, 36.0] and 'sales["avg_price"]' in src
    got, src = run_values("=price - $avg_price", df)
    assert list(got) == [-15.0, -5.0, 5.0, 15.0] and "avg_price" in src and 'sales["avg_price"]' not in src
    got, _ = run_values("=limit + 1", df)  # no column limit: the value
    assert got == 101
    got, _ = run_values("=price * [avg_price]", df)  # brackets name a column only
    assert list(got) == [10.0, 40.0, 90.0, 160.0]


def test_unknown_values_and_excel_cell_addresses_are_explained():
    df = values_frame()
    for text, want in (("=$nope", 'no single cell called "$nope"'), ("=$avg_pric", "Did you mean $avg_price"), ("=price + limt", "Did you mean the single cell $limit"),
                       ("=$B$1", "Single cells have names here"), ("=B$1 + 1", "Single cells have names here"), ("=$B1", "Single cells have names here")):
        with pytest.raises(OpError) as info:
            formula.translate(text, df, "sales", values=VALUES)
        assert want in str(info.value), (text, str(info.value))
        if "$" in text and "Single cells" in str(info.value) or "no single cell" in want:
            assert "$avg_price (25)" in str(info.value) and "$limit (100)" in str(info.value)
    with pytest.raises(OpError) as info:
        formula.translate("=$x", df, "sales")
    assert "no single cells yet" in str(info.value)
    got, _ = run_values("=price + $ab1", df, {"ab1": 5})  # a value that looks like a cell is still a value
    assert list(got) == [15.0, 25.0, 35.0, 45.0]


def test_values_of_every_kind_translate_to_plain_variables():
    df = values_frame()
    for value, text in ((5, "=price+$v"), (2.5, "=price*$v"), ("a", '=s=$v'), (True, "=IF($v, 1, 2)"), (pd.Timestamp("2024-02-01"), "=d>=$v"), (np.float64(1.5), "=price+$v"), (np.int64(3), "=price*$v")):
        got, src = run_values(text, df, {"v": value})
        assert "v" in src and len(got) == len(df) if hasattr(got, "__len__") else True
    with pytest.raises(OpError):
        formula.translate("=price+$v", df, "sales", values={"v": [1, 2]})


def test_translate_value_gives_one_value_or_a_sentence():
    df = values_frame()
    cases = {
        "=AVERAGE(price)": 25.0, "=SUM(price)": 100.0, "=COUNT(price)": 4, "=MAX(price)": 40.0, "=100": 100, '="text"': "text",
        "=PERCENTILE(price, 0.5)": 25.0, '=COUNTIF(s, "a")': 1, "=COUNTIF(price, \">15\")": 3, '=SUMIFS(price, s, "b")': 20.0,
        "=AVERAGE(price) * 2 + $limit": 150.0, "=MEDIAN(price)": 25.0, "=DATE(2024, 1, 2)": pd.Timestamp("2024-01-02"), "=$limit / 4": 25.0,
    }
    for text, want in cases.items():
        code = formula.translate_value(text, df, "sales", values=VALUES)
        got = eval(code, {"pd": pd, "np": np, "sales": df, **VALUES})
        assert got == want, (text, code, got)
    for text in ("=price*2", "=price", "=UPPER(s)", "=IF(price>5,1,0)"):
        with pytest.raises(OpError) as info:
            formula.translate_value(text, df, "sales")
        assert "whole column" in str(info.value) and "AVERAGE(price)" in str(info.value)
    with pytest.raises(OpError):
        formula.translate_value("=", df, "sales")


def test_suggest_name_makes_a_name_from_the_formula():
    cases = {"=AVERAGE(price)": "avg_price", "=MAX([unit price])": "max_unit_price", "=SUM(price)": "sum_price", "=MIN(price)": "min_price",
             "=COUNT(price)": "count_price", "=MEDIAN(price)": "median_price", "=100": "value", "=price*2": "value", "=PERCENTILE(price, 0.9)": "pct_price",
             "=COUNTIF(s, \"a\")": "count_s", "= ": "value", "=AVERAGE(": "value", "=AVERAGE([Price (EUR)])": "avg_price_eur", "=AVERAGE([2024 sales])": "avg_2024_sales",
             "=STDEV(price)": "std_price"}
    for text, want in cases.items():
        assert formula.suggest_name(text, ()) == want, text
    assert formula.suggest_name("=AVERAGE(price)", {"avg_price"}) == "avg_price_2"
    assert formula.suggest_name("=AVERAGE(price)", {"avg_price", "avg_price_2"}) == "avg_price_3"
    assert formula.suggest_name("=100", ["value"]) == "value_2"
    assert formula.suggest_name("=AVERAGE(price)", {"x"}).isidentifier()


def test_renaming_a_value_in_formula_texts():
    df = values_frame().drop(columns="avg_price")
    rename = formula.rename_value_in
    assert rename("=price - $avg", "avg", "mean_p", df) == "=price - $mean_p"
    assert rename("=price - avg + avg*2", "avg", "m", df) == "=price - $m + $m*2"
    assert rename("=price - avg_x + [avg] + \"avg\"", "avg", "m", df) == '=price - avg_x + [avg] + "avg"'
    assert rename("=AVERAGE(price)", "avg", "m", df) == "=AVERAGE(price)"
    assert rename("=price - $avg", "avg", "m", values_frame()) == "=price - $m"
    assert rename("=price - avg_price", "avg_price", "m", values_frame()) == "=price - avg_price"  # that one is the column
    with pytest.raises(OpError):
        rename("=$a", "a", "1bad", df)
    for text in ("=price - $mean_p * 2", "=IF($mean_p > price, 1, 0)"):  # still translates after the rename
        formula.translate(rename(text.replace("$mean_p", "$avg"), "avg", "mean_p", df), df, "sales", values={"mean_p": 1.0})


def test_from_code_for_values():
    df = values_frame()
    for code, want in (('avg = sales["price"].mean()', "=AVERAGE(price)"), ('top = sales["price"].max()', "=MAX(price)"), ("limit = 100", "=100"),
                       ('total = sales["price"].sum()', "=SUM(price)"), ('n = sales["price"].count()', "=COUNT(price)"),
                       ('x = sales["price"].mean() * 2', "=AVERAGE(price) * 2")):
        assert formula.from_code(code, df, "sales") == want, code
    got = formula.from_code('sales["y"] = sales["price"] - avg_price', df.drop(columns="avg_price"), "sales", {"avg_price": 25.0})
    assert got == "=price - $avg_price"
    assert formula.from_code('y = sales["price"] - avg_price', df.drop(columns="avg_price"), "sales", {"avg_price": 25.0}) == "=price - $avg_price"
    assert formula.from_code("avg_price = avg_price + 1", df, "sales", {"avg_price": 1}) == "=$avg_price + 1"
    assert formula.from_code('sales = sales["price"].mean()', df, "sales") is None  # the sheet itself is not a value
    assert formula.from_code('a = b = 1', df, "sales") is None
    assert formula.from_code('avg = sales["nope"].mean()', df, "sales") is None


def test_from_code_with_the_formula_it_came_from_returns_it_for_every_formula_of_the_suite():
    df = data()
    texts = [text for cases in fn_cases().values() for text, _ in cases]
    checked = 0
    for text in texts:
        try:
            made = formula.translate(text, df, "sales")
        except OpError:
            continue
        if "\n" in made:
            continue
        checked += 1
        assert formula.from_code(f'sales["out"] = {made}', df, "sales", was=text) == text, text
    assert checked >= 200


def test_from_code_without_it_covers_the_common_formulas_and_is_never_wrong():
    df = data()
    found = total = 0
    for cases in fn_cases().values():
        for text, _ in cases:
            try:
                made = formula.translate(text, df, "sales")
            except OpError:
                continue
            if "\n" in made:
                continue
            total += 1
            back = formula.from_code(f'sales["out"] = {made}', df, "sales")
            if back is not None:
                found += 1
                again = formula.translate(back, df, "sales")
                assert formula._canonical(ast.parse(again, mode="eval").body) == formula._canonical(ast.parse(made, mode="eval").body), (text, back)
    assert found / total >= 0.4, (found, total)


@pytest.mark.parametrize(
    "was, edited, expected",
    [
        ("=price*2", 'sales["out"] = sales["price"] * 3', "=price*3"),
        ("=price*2 + qty", 'sales["out"] = sales["price"] * 2.5 + sales["qty"]', "=price*2.5 + qty"),
        ("=ROUND(qty*1.234,2)", 'sales["out"] = (sales["qty"] * 1.234).mul(1 + 4e-16).round(1)', "=ROUND(qty*1.234,1)"),
        ("=ROUND(qty*1.234,2)", 'sales["out"] = (sales["qty"] * 1.5).mul(1 + 4e-16).round(2)', "=ROUND(qty*1.5,2)"),
        ('=IF(qty>2,"hi","lo")', 'sales["out"] = np.where(sales["qty"] > 3, "hi", "lo")', '=IF(qty>3,"hi","lo")'),
        ('=IF(qty>2,"hi","lo")', 'sales["out"] = np.where(sales["qty"] > 2, "high", "lo")', '=IF(qty>2,"high","lo")'),
        ("=ROUNDUP(price,0)", None, "=ROUNDUP(price,0)"),
        ("=price - PREV(price)", 'sales["out"] = sales["price"] - sales["price"].shift(2)', "=price - PREV(price, 2)"),
        ("=price*0.1", 'sales["out"] = sales["price"] * 0.15', "=price*0.15"),
    ],
)
def test_from_code_follows_an_edited_number_or_text(was, edited, expected):
    df = data()
    if edited is None:
        edited = f'sales["out"] = {formula.translate(was, df, "sales")}'
    got = formula.from_code(edited, df, "sales", was=was)
    if got is None and "PREV" in expected:  # a changed shift is written by the structure, not by a literal of `was`
        got = formula.from_code(edited, df, "sales")
    assert got == expected
    made = formula.translate(got, df, "sales")
    assert formula._canonical(ast.parse(made, mode="eval").body) == formula._canonical(ast.parse(edited.split("= ", 1)[1], mode="eval").body)


def test_from_code_gives_none_for_edits_it_cannot_follow():
    df = data()
    for was, edited in (("=price*2", 'sales["out"] = sales["price"] * 2 + 1'), ("=price*2", 'sales["out"] = sales["price"] ** 2'),
                        ("=price*2", 'sales["out"] = sales["qty"].rolling(2).mean()'), ("=price*2", 'sales.loc[sales["qty"] > 1, "out"] = 5'),
                        ("=SQRT(qty)", 'sales["out"] = np.sqrt(sales["qty"].where(sales["qty"] >= 4))')):
        got = formula.from_code(edited, df, "sales", was=was)
        assert got is None or formula._canonical(ast.parse(formula.translate(got, df, "sales"), mode="eval").body) == formula._canonical(ast.parse(edited.split("= ", 1)[1], mode="eval").body)
    assert formula.from_code('sales["out"] = sales["price"] * 2 + 1', df, "sales", was="=price*2") == "=price * 2 + 1"


# ---- MAX and MIN of dates ---------------------------------------------------------------------------------------------


def test_max_and_min_of_dates():
    df = pd.DataFrame({"a": pd.to_datetime(["2024-01-05", None, "2024-03-01", "2024-02-01"]), "b": pd.to_datetime(["2024-01-09", "2024-01-01", None, "2024-01-01"]),
                       "v": [1, 2, 3, 4]})
    ns = lambda: {"pd": pd, "np": np, "sales": df.copy()}  # noqa: E731
    assert eval(formula.translate("=MAX(a)", df, "sales"), ns()) == pd.Timestamp("2024-03-01")
    assert eval(formula.translate("=MIN(a)", df, "sales"), ns()) == pd.Timestamp("2024-01-05")  # the blank date is skipped
    got = eval(formula.translate("=MAX(a, b)", df, "sales"), ns())
    assert list(got) == [pd.Timestamp("2024-01-09"), pd.Timestamp("2024-01-01"), pd.Timestamp("2024-03-01"), pd.Timestamp("2024-02-01")]
    got = eval(formula.translate("=MIN(a, b)", df, "sales"), ns())
    assert list(got) == [pd.Timestamp("2024-01-05"), pd.Timestamp("2024-01-01"), pd.Timestamp("2024-03-01"), pd.Timestamp("2024-01-01")]
    got = eval(formula.translate("=MAX(a, DATE(2024, 2, 15))", df, "sales"), ns())
    assert got.iloc[0] == pd.Timestamp("2024-02-15") and got.iloc[2] == pd.Timestamp("2024-03-01")
    got = eval(formula.translate("=a - MIN(a)", df, "sales"), ns())  # days, as other date arithmetic
    assert got.iloc[0] == 0 and got.iloc[3] == 27 and np.isnan(got.iloc[1])
    got = eval(formula.translate("=MAX(a) - a", df, "sales"), ns())
    assert got.iloc[0] == 56
    value = formula.translate_value("=MAX(a)", df, "sales")
    assert eval(value, ns()) == pd.Timestamp("2024-03-01")
    first = pd.Timestamp("2024-01-01")
    got = eval(formula.translate("=a - $first_date", df, "sales", values={"first_date": first}), {**ns(), "first_date": first})
    assert got.iloc[0] == 4
    with pytest.raises(OpError):
        formula.translate("=MAX(a, v)", df, "sales")
    with pytest.raises(OpError):
        formula.translate("=MAX(a, 5)", df, "sales")


# ---- a column named with stray spaces ("Customer ", doubled spaces) is found when exactly one column fits -------------


def spaced() -> pd.DataFrame:
    return pd.DataFrame({"Customer ": ["a", "b"], "Unit  price": [1.0, 2.0], "qty": [1, 2]})


def test_a_name_with_a_space_at_the_end_is_found_and_the_code_keeps_the_real_name():
    out = code("=Customer", spaced())
    assert '"Customer "' in out
    assert values("=Customer", spaced()) == ["a", "b"]
    assert '"Unit  price"' in code("=[Unit price] * 2", spaced())
    assert values("=[Unit price] * qty", spaced()) == [1.0, 4.0]


def test_an_exact_name_wins_over_a_name_with_spaces():
    df = pd.DataFrame({"Customer ": ["x", "y"], "Customer": ["a", "b"]})
    assert values("=Customer", df) == ["a", "b"]
    assert '"Customer "' in code("=[Customer ]", df)


def test_two_columns_that_fit_after_cleaning_spaces_are_refused_in_a_sentence():
    df = pd.DataFrame({"Customer ": ["x"], " Customer": ["y"]})
    with pytest.raises(OpError, match="several columns"):
        formula.translate("=Customer", df, "sales")


# ---- formulas as Excel users type them ------------------------------------------------------------------------------


def with_sheets(text, df, **others):
    """Translate with other sheets known, execute, return the result."""
    frames = {"d": df, **others}
    src = formula.translate(text, df, "d", frames)
    ast.parse(src, mode="eval")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        return src, eval(src, {"pd": pd, "np": np, "d": df.copy(), **{k: v.copy() for k, v in others.items()}})


def people() -> pd.DataFrame:
    return pd.DataFrame({"name": ["John Smith", "Ann Lee", None, "Cher", "Mary Ann Jones"], "k": ["a", "b", "c", "a", "z"], "v": [3, 4, 5, 6, 7]})


def test_index_match_looks_up_the_first_match_in_another_sheet():
    t = pd.DataFrame({"k": ["a", "b", "a"], "w": [10, 20, 30]})
    src, out = with_sheets("=INDEX(t[w], MATCH(k, t[k], 0))", people(), t=t)
    assert src == 'd["k"].map(t.drop_duplicates("k").set_index("k")["w"])'
    same(out, [10, 20, nan, 10, nan])


def test_index_match_in_the_same_sheet_and_next_smaller_value():
    df = pd.DataFrame({"limit": [0, 10, 100], "rate": [1, 2, 3], "x": [5, 10, 150]})
    src, out = with_sheets("=INDEX(rate, MATCH(x, limit, 0))", df)
    same(out, [nan, 2, nan])
    src, out = with_sheets("=INDEX(rate, MATCH(x, limit, 1))", df)  # Excel's default type: the next smaller value
    same(out, [1, 2, 3])
    src, out = with_sheets("=INDEX(rate, 2)", df)
    assert out == 2
    assert "MATCH" in error_of("=MATCH(x, limit, 1)", df)
    assert "exact" in error_of("=MATCH(x, limit)", df)
    same(with_sheets("=MATCH(x, limit, 0)", df)[1], [nan, 2, nan])


def test_left_right_mid_take_a_count_for_every_row_and_give_blank_when_not_found():
    df = people()
    same(values('=LEFT(name, FIND(" ", name) - 1)', df), ["John", "Ann", nan, nan, "Mary"])
    same(values('=RIGHT(name, LEN(name) - FIND(" ", name))', df), ["Smith", "Lee", nan, nan, "Ann Jones"])
    same(values('=MID(name, FIND(" ", name) + 1, 3)', df), ["Smi", "Lee", nan, nan, "Ann"])
    same(values("=LEFT(name, v - 2)", df), ["J", "An", nan, "Cher", "Mary "])
    same(values("=LEFT(name, 2)", df), ["Jo", "An", nan, "Ch", "Ma"])
    assert error_of("=LEFT(name, name)", df).startswith('"') or "needs" in error_of("=LEFT(name, name)", df)
    nullable = pd.DataFrame({"name": ["ab cd", "x", None], "n": pd.array([1, None, 2], dtype="Int64")})
    same(values("=LEFT(name, n)", nullable), ["a", nan, nan])


def test_concatenate_and_the_family_of_blank_tests():
    df = people()
    same(values('=CONCATENATE(k, "-", v)', df), ["a-3", "b-4", "c-5", "a-6", "z-7"])
    same(values("=ISNA(name)", df), [False, False, True, False, False])
    same(values("=ISERROR(v / (v - 5))", df), [False, False, True, False, False])
    same(values('=IFNA(name, "?")', df), ["John Smith", "Ann Lee", "?", "Cher", "Mary Ann Jones"])
    assert calc('=DATEVALUE("2024-03-01")') == pd.Timestamp("2024-03-01")
    got = values("=DATEVALUE(a)", pd.DataFrame({"a": ["2024-03-01", "1 April 2024", "nope", None]}))
    assert got[0] == pd.Timestamp("2024-03-01") and got[1] == pd.Timestamp("2024-04-01") and pd.isna(got[2]) and pd.isna(got[3])
    assert "not a date" in error_of('=DATEVALUE("nope")')


def test_unique_has_sentences_and_a_count():
    df = people()
    assert calc("=COUNTUNIQUE(k)", df) == 4 and calc("=COUNTA(UNIQUE(k))", df) == 4 and calc("=COUNT(UNIQUE(v))", df) == 5
    for text in ("=UNIQUE(k)", "=SORT(k)", "=FILTER(k, v > 3)", "=TRANSPOSE(k)"):
        msg = error_of(text, df)
        assert "cannot fill a column" in msg or "cannot" in msg, msg
    assert "COUNTUNIQUE" in error_of("=UNIQUE(k)", df)
    assert abs(calc("=SUM(1/COUNTIF(k, k))", df) - 4) < 1e-9


def test_unknown_functions_get_sensible_suggestions():
    msg = error_of("=INDX(v, 1)")
    assert "INDEX" in msg and "NEXT" not in msg
    assert "NEXT" not in error_of("=INDEXX(price, 1)")
    assert "Did you mean SUMIF" in error_of("=SUMIFZ(qty, qty)")
    assert "XLOOKUP" in error_of("=HLOOKUP(1, 2, 3)") and "AVERAGE" in error_of("=AVG(price)")
    assert "Did you mean" not in error_of("=ZZZZ(price)")
    for text in ("=QWERTY(1)", "=FOO(1)", "=MATCHES(1)"):
        assert "NEXT" not in error_of(text) and "Did you mean" not in error_of(text).replace("Did you mean MATCH?", "")


def test_rank_as_excel_writes_it_and_the_short_form():
    df = pd.DataFrame({"x": [10.0, 30.0, 20.0, 30.0]})
    same(values("=RANK(x)", df), [4, 1, 3, 1])
    same(values("=RANK(x, x)", df), [4, 1, 3, 1])
    same(values("=RANK(x, x, 1)", df), [1, 3, 2, 3])
    same(values("=RANK(x, 1)", df), [1, 3, 2, 3])
    assert "same column" in error_of("=RANK(x, y)", pd.DataFrame({"x": [1.0], "y": [2.0]}))


def test_text_scientific_format():
    df = pd.DataFrame({"x": [123456.0, 0.000123, nan, -5.0]})
    same(values('=TEXT(x, "0.00E+00")', df), ["1.23E+05", "1.23E-04", "", "-5.00E+00"])
    same(values('=TEXT(x, "0.0E+00")', df), ["1.2E+05", "1.2E-04", "", "-5.0E+00"])
    assert calc('=TEXT(1234.5, "0.00E+00")') == "1.23E+03"


def test_semicolon_formulas_use_the_decimal_comma():
    same(values('=IF(qty>1,5;"x";"y")'), ["y", "x", "x", "x"])
    assert code('=IF(qty>1,5;"x";"y")') == code('=IF(qty>1.5,"x","y")')
    assert calc("=ROUND(2,567;1)") == 2.6
    same(values("=ROUND(price*1,25;1)"), [1.9, 25.0, nan, 5.0])
    msg = error_of("=IF(qty>4,1,5;1;2)")
    assert 'decimal comma' in msg and 'between all arguments' in msg
    assert code('=SUM(price;qty)') == code("=SUM(price,qty)")
    assert code('=TEXT(price;"0;(0)")') == code('=TEXT(price,"0;(0)")')  # a ; inside the text is only text


def test_lag_inside_groups_and_the_help_that_names_it():
    df = pd.DataFrame({"product": ["A"] * 3 + ["B"] * 3, "sales": [1.0, 2.0, 3.0, 10.0, 20.0, 30.0]})
    same(values("=sales/sales[i-1]-1", df), [nan, 1.0, 0.5, 2 + 1 / 3, 1.0, 0.5])  # runs over the border of the groups
    same(values("=sales/PREVIOUS(sales, 1, product)-1", df), [nan, 1.0, 0.5, nan, 1.0, 0.5])
    assert formula.translate("=PREVIOUS(sales, 2, product)", df, "d") == 'd.groupby("product")["sales"].shift(2)'
    assert formula.translate("=PREVIOUS(sales, 1, product, sales)", df, "d") == 'd.groupby(["product", "sales"])["sales"].shift(1)'
    assert "PREVIOUS" in formula.ROW_HELP
    with pytest.raises(OpError) as info:
        formula.translate("=prise[i-1]", df, "d")
    assert "PREVIOUS" in str(info.value)
    helps = {f["name"]: f["help"] for f in formula.FUNCTIONS}
    assert all("PREVIOUS" in helps[n] for n in ("PREV", "OFFSET", "DIFF", "PREVIOUS")) and "product" in helps["PREVIOUS"]


def test_countif_help_says_capitals_do_not_matter_but_equals_does():
    helps = {f["name"]: f["help"] for f in formula.FUNCTIONS}
    for name in ("COUNTIF", "COUNTIFS", "SUMIF", "SUMIFS"):
        assert "capitals do not matter" in helps[name] and "= in a formula" in helps[name], name
    df = pd.DataFrame({"r": ["North", "north", "South"]})
    assert calc('=COUNTIF(r, "north")', df) == 2
    assert list(calc('=r = "north"', df)) == [False, True, False]


def test_blank_notice_names_rows_and_the_way_out():
    df = pd.DataFrame({"budget": [1.0, nan, 3.0], "actual": [2.0, 3.0, nan], "kind": ["a", "b", "c"]})
    note = formula.blank_notice("=budget-actual", df)
    assert note.startswith("2 rows are blank because budget or actual is blank") and "N(budget)" in note and "IFBLANK" in note
    assert formula.blank_notice("=actual*2", df).startswith("1 row is blank because actual is blank")
    assert formula.blank_notice("=kind", df) is None
    assert formula.blank_notice("=N(budget)-N(actual)", df) is None
    iff = formula.blank_notice('=IF(budget>1,"high","low")', df)
    assert iff.startswith("In 1 row the condition of IF compares a blank value (budget)") and "last branch" in iff


def test_times_of_day_from_xlsx_cells_and_text():
    import datetime as dt
    df = pd.DataFrame({"start": [dt.time(22, 0), dt.time(8, 30)], "end": [dt.time(6, 0), dt.time(17, 0)], "t": ["22:00", "06:30"]})
    assert list(calc("=MOD(end-start,1)*24", df, "df")) == [8.0, 8.5]
    assert list(calc("=HOUR(start)", df, "df")) == [22, 8]
    assert list(calc("=HOUR(end-start)", df, "df")) == [8, 8]
    assert list(calc('=TEXT(start,"hh:mm")', df, "df")) == ["22:00", "08:30"]
    assert list(calc("=HOUR(t)", df, "df")) == [22, 6]


def test_lookups_and_sums_over_another_sheet():
    df = pd.DataFrame({"code": ["a", "b", "c"]})
    t = pd.DataFrame({"code": ["a", "a", "b"], "price": [10.0, 5.0, 20.0], "cat": ["x", "y", "x"]})
    fr = {"t": t}
    def run(text):
        src = formula.translate(text, df, "df", fr)
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            return eval(src, {"pd": pd, "np": np, "df": df, "t": t})
    assert list(run("=VLOOKUP(code,t,2,0)"))[:2] == [10.0, 20.0]
    assert run('=SUMIF(t[cat],"x",t[price])') == 30.0
    assert run('=COUNTIF(t[cat],"x")') == 2
    assert list(run("=SUMIFS(t[price],t[code],code)")) == [15.0, 20.0, 0.0]
    assert list(run("=COUNTIFS(t[code],code)")) == [2, 1, 0]
    assert run("=INDEX(t[price],2)") == 5.0
    assert list(run('=XLOOKUP(code,t[code],t[price],"none")'))[2] == "none"
    with pytest.raises(OpError, match="same sheet"):
        run('=SUMIF(t[cat],"x",df[code])')


# --------------------------------------------------------------------------------------------------
# round 4: blanks in MIN/MAX, notices, "" among numbers, inf, DAYS on timestamps, new functions


def churn() -> pd.DataFrame:
    rng = np.random.default_rng(5)
    df = pd.DataFrame({"x": rng.normal(50, 20, 500), "age": rng.integers(18, 80, 500).astype(float), "z": rng.integers(0, 3, 500).astype(float),
                       "city": rng.choice(["a", "b", "c"], 500), "t": pd.Timestamp("2024-01-01") + pd.to_timedelta(rng.integers(0, 90 * 24, 500), unit="h")})
    df.loc[rng.choice(500, 40, replace=False), "x"] = nan
    df.loc[rng.choice(500, 25, replace=False), "age"] = nan
    return df


def test_min_max_of_a_column_and_numbers_keep_blanks_blank_like_clip():
    df = churn()
    text = "=MIN(MAX(x,PERCENTILE(x,.01)),PERCENTILE(x,.99))"
    src = code(text, df)
    assert "clip" in src and "fmax" not in src and "fmin" not in src
    out = calc(text, df)
    want = df["x"].clip(df["x"].quantile(0.01), df["x"].quantile(0.99))
    assert out[df["x"].isna()].isna().all() and out.notna().sum() == df["x"].notna().sum()
    same(out, want)
    same(calc("=MAX(x,50)", df), df["x"].clip(lower=50))
    same(calc("=MIN(x,50)", df), df["x"].clip(upper=50))
    same(calc("=MIN(MAX(x,10),70,60)", df), df["x"].clip(lower=10).clip(upper=70).clip(upper=60))
    both = calc("=MAX(x,age)", df)  # several columns: a blank is skipped, as in Excel
    same(both, df[["x", "age"]].max(axis=1))
    assert both.isna().sum() == (df["x"].isna() & df["age"].isna()).sum()
    all_blank = pd.DataFrame({"x": [nan, nan]})  # nothing to clip: still blank, no error
    assert calc("=MAX(x,1)", all_blank).isna().all()
    helps = {f["name"]: f["help"] for f in formula.FUNCTIONS}
    assert "blank stays blank" in helps["MIN"] and "blank stays blank" in helps["MAX"] and "ignore blanks" in helps["MAX"]


def test_the_notice_counts_blank_values_met_by_if_ifs_and_plain_comparisons():
    df = churn()
    blank_age = int(df["age"].isna().sum())
    for text in ('=IF(age>40,"old","young")', '=IFS(age<30,"a",age<50,"b",TRUE,"c")', "=age>40", '=IF(AND(age>40,x>1),1,0)'):
        note = formula.blank_notice(text, df)
        assert note and "blank value" in note and "age" in note, text
        assert f"{blank_age}" in note or text.startswith("=IF(AND"), (text, note)
    assert "In 25 rows the condition of IF compares a blank value (age)" in formula.blank_notice('=IF(age>40,"old","young")', df)
    assert "condition of IFS" in formula.blank_notice('=IFS(age<30,"a",TRUE,"c")', df)
    assert "the comparison looks at a blank value (age)" in formula.blank_notice("=age>40", df) and "FALSE" in formula.blank_notice("=age>40", df)
    assert "TRUE" in formula.blank_notice("=age<>40", df)
    both = formula.blank_notice("=IF(AND(age>40,x>1),1,0)", df)
    assert "age or x" in both  # blank in either
    assert formula.blank_notice('=IF(ISBLANK(age),"?",IF(age>40,"old","young"))', df) is None  # the writer already tells them apart
    assert formula.blank_notice('=IF(ISBLANK(age),"?",1)', df) is None
    assert formula.blank_notice('=IF(city="a",1,2)', df) is None and formula.blank_notice("=age>40", df.fillna(0)) is None
    assert formula.blank_notice("=age>AVERAGE(x)", df).count("(age)") == 1  # only the column that is compared, not the aggregate's
    # the same notice comes out of the operations that add or change a column
    from bamboosheet import ops

    g = ops.build("add_column", "df", {"name": "old", "formula": '=IF(age>40,"old","young")'}, {"df": df})
    assert g.notice and "blank value (age)" in g.notice
    g = ops.build("set_column", "df", {"col": 2, "formula": "=age>40"}, {"df": df})
    assert g.notice and "comparison looks at a blank value" in g.notice


def test_an_empty_text_among_numbers_or_dates_is_a_blank():
    df = churn()
    for text, want in [('=IF(age>40,age,"")', np.where(df["age"] > 40, df["age"], nan)), ('=IF(age>40,"",x)', np.where(df["age"] > 40, nan, df["x"])),
                       ('=IFS(age>60,"",age>40,age)', np.where(df["age"] > 60, nan, np.where(df["age"] > 40, df["age"], nan)))]:
        out = calc(text, df)
        assert pd.api.types.is_float_dtype(np.asarray(out)), text
        same(out, want)
    out = calc('=IFERROR(x/z,"")', df)  # a division by zero is a blank number, not text
    assert pd.api.types.is_float_dtype(out) and out[df["z"] == 0].isna().all()
    same(out, (df["x"] / df["z"]).replace([np.inf, -np.inf], nan))
    shifted = calc('=IFBLANK(PREV(x),"")', df)
    assert pd.api.types.is_float_dtype(shifted)
    dated = calc('=IF(age>40,t,"")', df)
    assert pd.api.types.is_datetime64_any_dtype(dated) and dated[df["age"] <= 40].isna().all() and dated[df["age"] > 40].equals(df["t"][df["age"] > 40])
    assert set(np.asarray(calc('=IF(age>40,"old","")', df))) == {"old", ""}  # text with text: empty text stays
    same(calc("=IF(age>40,age,BLANK())", df), np.where(df["age"] > 40, df["age"], nan))
    same(calc("=IF(age>40,NA(),x)", df), np.where(df["age"] > 40, nan, df["x"]))
    dated = calc("=IF(age>40,BLANK(),t)", df)
    assert dated[df["age"] > 40].isna().all() and pd.api.types.is_datetime64_any_dtype(dated) and dated[df["age"] <= 40].equals(df["t"][df["age"] <= 40])


def test_division_that_gives_inf_is_counted_in_the_notice():
    df = churn()
    note = formula.blank_notice("=x/z", df)
    n_inf = int(((df["z"] == 0) & df["x"].notna() & (df["x"] != 0)).sum())
    assert f"{n_inf} rows divide by zero and give inf (infinity)" in note and "because z is 0 there" in note and "IFERROR" in note
    assert int(np.isinf(calc("=x/z", df)).sum()) == n_inf  # the count is what the code gives
    big = pd.DataFrame({"a": np.ones(13036), "b": np.zeros(13036)})
    assert formula.blank_notice("=a/b", big).startswith("13,036 rows divide by zero and give inf")
    assert "divide by zero" in formula.blank_notice("=x/(age-age)", df)  # arithmetic in the divisor
    assert formula.blank_notice("=IFERROR(x/z,0)", df) is None  # taken care of
    assert "divide" not in (formula.blank_notice("=IF(z=0,0,x/z)", df) or "")  # the test of z guards the division
    assert "divide" not in (formula.blank_notice("=x/2", df) or "")
    one = pd.DataFrame({"a": [1.0, 2.0], "b": [0.0, 1.0]})
    assert formula.blank_notice("=a/b", one).startswith("1 row divides by zero and gives inf")
    assert formula.blank_notice("=b/b", one) is None  # 0/0 is blank, not inf


def test_days_counts_whole_calendar_days_between_timestamps():
    df = pd.DataFrame({"a": pd.to_datetime(["2024-01-01 23:00", "2024-01-01 01:00", "2024-03-01 12:00", None]),
                       "b": pd.to_datetime(["2024-01-02 01:00", "2024-01-01 23:30", "2024-01-01 18:00", "2024-01-01 00:00"])})
    same(calc("=DAYS(b,a)", df), [1, 0, -60, nan])
    same(calc("=DATEDIF(a,b,\"D\")", df)[:2], [1, 0])
    want = (df["b"].dt.normalize() - df["a"].dt.normalize()).dt.days
    same(calc("=DAYS(b,a)", df), want)
    plain = pd.DataFrame({"a": pd.to_datetime(["2024-01-01"]), "b": pd.to_datetime(["2024-01-31"])})
    same(calc("=DAYS(b,a)", plain), [30])
    assert "normalize" not in code("=DAYS(b,a)", plain)  # dates without times need no extra step


def test_new_math_and_text_functions_against_numpy_and_re():
    df = pd.DataFrame({"x": [0.0, 1.0, nan, 2.5], "s": ["ab12", "x", None, "C345-9"], "g": ["u", "u", "v", "v"]})
    same(calc("=SIN(x)", df), np.sin(df["x"]))
    same(calc("=COS(2*PI()*x/24)", df), np.cos(2 * np.pi * df["x"] / 24))
    same(calc("=LOG1P(x)", df), np.log1p(df["x"]))
    same(calc("=EXP(x)", df), np.exp(df["x"]))
    assert calc("=PI()", df) == np.pi
    same(calc('=REGEXEXTRACT(s,"[0-9]+")', df), df["s"].str.extract("([0-9]+)", expand=False))
    same(calc('=REGEXEXTRACT(s,"^([A-Z])[0-9]")', df), [None, None, None, "C"])  # no match is blank
    same(calc('=REGEXMATCH(s,"[0-9]")', df), [True, False, False, True])
    same(calc('=REGEXREPLACE(s,"[0-9]+","#")', df), ["ab#", "x", None, "C#-#"])
    assert "not a pattern" in error_of('=REGEXMATCH(s,"[a")', df)
    assert "in quotes" in error_of("=REGEXMATCH(s,g)", df)
    same(calc("=RAND(3)", df), np.random.default_rng(3).random(4))
    same(calc("=RAND(3)", df), calc("=RAND(3)", df))  # the same on every run
    assert "whole number" in error_of("=RAND(x)", df)
    same(calc("=MEDIANIF(g,g,x)", df), df.groupby("g")["x"].transform("median"))
    same(calc("=STDEVIF(g,g,x)", df), df.groupby("g")["x"].transform("std"))
    assert calc('=MEDIANIF(g,"v",x)', df) == pytest.approx(2.5)
    assert calc('=STDEVIFS(x,g,"u")', df) == pytest.approx(df["x"][:2].std())
