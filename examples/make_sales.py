"""Writes examples/sales.csv: 1,200 deterministic sales rows with a few gaps and duplicates.

    python examples/make_sales.py
"""

from pathlib import Path

import numpy as np
import pandas as pd

ROWS, DUPLICATES = 1200, 12
PRODUCTS = {"Widget": 12.5, "Gadget": 24.0, "Gizmo": 7.8, "Doohickey": 49.9, "Thingamajig": 3.2}
REGIONS = ["North", "South", "East", "West"]
CHANNELS = ["Online", "Retail", "Partner"]


def make_sales() -> pd.DataFrame:
    rng = np.random.default_rng(2024)
    n = ROWS - DUPLICATES
    product = rng.choice(list(PRODUCTS), n, p=[0.3, 0.25, 0.2, 0.1, 0.15])
    base = np.array([PRODUCTS[p] for p in product])
    df = pd.DataFrame({
        "date": pd.to_datetime("2024-01-01") + pd.to_timedelta(rng.integers(0, 366, n), unit="D"),
        "region": rng.choice(REGIONS, n, p=[0.35, 0.25, 0.2, 0.2]),
        "product": product,
        "channel": rng.choice(CHANNELS, n, p=[0.5, 0.35, 0.15]),
        "price": (base * rng.normal(1, 0.08, n)).round(2),
        "quantity": rng.poisson(6, n).clip(1, 40).astype("float64"),
        "discount": rng.choice([0.0, 0.05, 0.1, 0.15, 0.25], n, p=[0.5, 0.2, 0.15, 0.1, 0.05]),
    }).sort_values("date", kind="stable", ignore_index=True)
    df["date"] = df["date"].dt.strftime("%Y-%m-%d")
    for col, share in {"region": 0.01, "price": 0.01, "quantity": 0.03, "discount": 0.15}.items():
        df.loc[rng.random(n) < share, col] = np.nan
    # Exact duplicates: the copies keep their original's index, so they land right after it.
    copies = df.iloc[rng.choice(n, DUPLICATES, replace=False)]
    df = pd.concat([df, copies]).sort_index(kind="stable").reset_index(drop=True)
    return df.astype({"quantity": "Int64"})  # whole numbers, written without ".0"


if __name__ == "__main__":
    for out in (Path(__file__).with_name("sales.csv"), Path(__file__).parent.parent / "bamboosheet" / "data" / "sales.csv"):  # the bundled sample is the same file
        make_sales().to_csv(out, index=False, lineterminator="\n")
        print(f"wrote {out}")
