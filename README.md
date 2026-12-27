<p align="center"><img src="https://raw.githubusercontent.com/fdiskl/bamboosheet/main/assets/icon.svg" width="88" height="88" alt=""></p>

<h1 align="center">BambooSheet</h1>

<p align="center">For when Excel is not enough and pandas is too scary.</p>

A spreadsheet that runs on your own computer. You click, and every step is kept as [pandas](https://pandas.pydata.org) code.

![A sales table in BambooSheet, with its steps and a chart on the right](https://raw.githubusercontent.com/fdiskl/bamboosheet/main/docs/images/overview.png)

## Install

You need [Python](https://www.python.org/downloads/) 3.11 or newer.

```sh
pip install bamboosheet
bamboosheet
```

With [uv](https://docs.astral.sh/uv/), install the app as a tool:

```sh
uv tool install bamboosheet
bamboosheet
```

To install the latest development version from GitHub instead:

```sh
pip install git+https://github.com/fdiskl/bamboosheet
bamboosheet
```

Or, with uv:

```sh
uv tool install git+https://github.com/fdiskl/bamboosheet
bamboosheet
```

The app opens in your browser, with sample data to try. Your files are never uploaded.

## Clean a messy file

![Suggestions for a messy file](https://raw.githubusercontent.com/fdiskl/bamboosheet/main/docs/images/clean.png)

## Say what you want

![Searching for "average price per shop"](https://raw.githubusercontent.com/fdiskl/bamboosheet/main/docs/images/search.png)

## Draw a chart

![The chart window](https://raw.githubusercontent.com/fdiskl/bamboosheet/main/docs/images/chart.png)

## Do it again next month

![The new file is compared with the old one before the steps run](https://raw.githubusercontent.com/fdiskl/bamboosheet/main/docs/images/new-file.png)

## Learn more

- [The first 10 minutes](https://github.com/fdiskl/bamboosheet/blob/main/docs/first-10-minutes.md)
- [Coming from Excel](https://github.com/fdiskl/bamboosheet/blob/main/docs/coming-from-excel.md)
- [Coming from pandas](https://github.com/fdiskl/bamboosheet/blob/main/docs/coming-from-pandas.md)
- [Do it again next month](https://github.com/fdiskl/bamboosheet/blob/main/docs/next-month.md)
- [Charts for papers and reports](https://github.com/fdiskl/bamboosheet/blob/main/docs/charts.md)
- [Big files](https://github.com/fdiskl/bamboosheet/blob/main/docs/big-files.md)
- [Preparing data for machine learning](https://github.com/fdiskl/bamboosheet/blob/main/docs/machine-learning.md)
- [Good to know, and working on the code](https://github.com/fdiskl/bamboosheet/blob/main/docs/good-to-know.md)

[MIT licence](https://github.com/fdiskl/bamboosheet/blob/main/LICENSE). Built on pandas, but not part of the pandas project.
