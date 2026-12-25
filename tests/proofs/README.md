# Proofs

An ordinary test tries a few examples. A file here makes a claim about **all** cases and checks it in one of three ways. The first
words of each file say which one it is, and what it does not cover.

| Word | What it means | How far it reaches |
|---|---|---|
| **PROVED** | The real code runs on unknown numbers and Z3, a theorem prover, looks for numbers that break the claim. | Every number there is. |
| **EVERY CASE** | The set of cases is finite, or a short argument in the file shows that a finite set stands for all. All of it is run. | Every case (every character, every date, every amount in the stated range). |
| **EVERY CASE up to a size** | All tables, sequences or files up to a small size are run. | Nothing is said about larger ones. Mistakes of logic nearly always show in a small case, but this is not a proof for all sizes. |

pandas, numpy and Python themselves are taken as given. Speed, memory, the look of charts and the page in the browser cannot be proved this way:
ordinary tests stay the right tool for them.

## What there is

| File | Claim | Kind |
|---|---|---|
| `test_whole_numbers.py` | whole numbers never wrap around and never crash in `+ - *` and minus | proved (powers and single values: every case near the limits) |
| `test_formula_order.py` | a formula is calculated in Excel's order | every case of nesting |
| `test_text_is_only_text.py` | a text from a file can never become code | every character |
| `test_names.py` | every sheet name works in the script and is never used twice | every character |
| `test_dates.py` | the date functions | every date (the calendar repeats after 400 years) |
| `test_rounding.py` | rounding | every amount with 3 decimals up to 1,000 |
| `test_line_index.py` | rows of a big file are found wherever its blocks are cut | files up to 6 characters, any number of blocks |
| `test_tables.py` | join, group, pivot, filter, sort, remove duplicates | up to a size; `--full`: both orders of the keys at 3 rows |
| `test_rows_and_columns.py` | running, fill, scale, encode, unpivot, stack, compare, move, insert, delete | up to a size; `--full`: both orders of the keys at 3 rows |
| `test_lookups.py` | XLOOKUP, VLOOKUP, INDEX/MATCH, the lookup window, SUMIFS and its family | up to a size |
| `test_same_values.py` | a changed column is always noticed | up to a size |
| `test_files_keep_text.py` | texts survive saving and opening | up to a size, and every character up to U+1FFFF |
| `test_undo.py` | undo and redo | sequences of 4; `--full`: 5 |
| `test_script_is_the_sheet.py` | the script always makes the sheet shown, and columns shown as formulas are right | sequences of 3 |
| `test_shortcuts.py` | results taken over from an earlier run, or worked out for the changed rows only, are those of a full run | every change to 7 steps, and a second one after a change to step 1 or 5, formulas of two functions; `--full`: every two changes, more inputs |
| `test_typed_numbers.py` | a typed number or date is read as what it says or not at all | texts of up to 5 characters, every day of two years |
| `test_opening_files.py` | opening a CSV loses no digit, zero, blank or word | columns of up to 3 cells |
| `test_opening_excel.py` | opening an Excel file gives the cells in it | columns of up to 3 cells |
| `test_opening_dates_and_commas.py` | dates and decimal commas of a CSV are read as what they say, a whole column by one rule | columns of up to 3 cells, in quotes 2; `--full`: 3 in quotes too |
| `test_search_big_files.py` | searching a file on disk finds what a look at every cell finds | every letter in its forms, long texts across blocks; every 8th file of 2 and 3 rows, read in blocks of 3 bytes; `--full`: all of them |
| `test_big_files.py` | a file looked at from disk shows the cells of a normal load | every two rows after each other, files of one row; `--full`: files of 2 rows |
| `test_typing_into_cells.py` | typing or pasting changes those cells to what was typed, and no other cell | every type of column, one or two cells |
| `test_fill_and_replace.py` | filling changes the blanks only, replacing the cells that hold the value only | every type of column, 20 texts |
| `test_excel_writer.py` | the quick Excel writers give the file of openpyxl and pandas | columns of up to 3 cells, every type, every character up to U+3000 |
| `test_chart_numbers.py` | bars, lines and pies, their error bars and their months get the numbers of plain Python | up to a size; `--full`: also top and sort, error bars, both orders of the keys at 3 rows |
| `test_access.py` | only the page opened with the secret link can read or change anything | every combination of host, origin and secret, every call |

Helpers: `prover.py` (Z3 on ordinary Python code), `small.py` (all small tables).

## What runs only with `--full`

The ordinary run keeps what guards the cells of a sheet, the numbers of charts and access to the page. `pytest --full` adds:

- **Searching the other 7/8 of the small files** (`test_search_big_files.py`): a mistake here misses a hit; no cell changes. The ordinary
  run searches every 8th, without the older encoding.
- **Top and sort, and error bars, of charts** (`test_chart_numbers.py`): which bars are shown and in what order, and the whiskers. The
  error bars of std and min/max also go up to 4 rows there.
- **Larger sizes**: undo sequences of 5; quoted cells up to 3; files of two rows; every first change of `test_shortcuts.py`, each pair
  built from nothing, and formulas with `x` and `n` as second input.
- **Swapped keys**: 3-row tables where the key b comes before a (`small.named_first`). Tables of up to 2 rows always run both ways, so
  only a mistake that needs 3 rows in that order waits for `--full`.

## How to go on with this work

1. **Pick a claim, not a function.** A sentence a user would sign: "no row is lost", "undo brings back what was there". The most
   valuable ones are where a mistake gives a wrong number without a word.
2. **Write the expected answer from the definition**, in the plainest Python there is, without pandas and without looking at the
   code. If it is a copy of the code, it proves nothing.
3. **Choose the strongest way that works.** Pure arithmetic and comparisons: `prover.every_path`. A finite set: go through it. Else all
   cases up to a size. Blanks, repeats, order, and row labels that are not row numbers belong in every table.
4. **Make the set small by an argument, and write the argument down.** Examples: 400 years stand for all dates; a file cut in two stands for any
   number of blocks. A proof that takes more than about 5 seconds needs a better argument, not more time.
5. **Prove one thing at a time.** When Z3 is slow or "could not decide", prove a helper alone and then use only what was proved about it
   (see `_interval` in `test_whole_numbers.py`). Products of two unknowns stand as `times(a, b)`.
6. **When it fails**, first ask whether the claim or the code is wrong. A refusal in a sentence (`OpError`) is an answer, a raw Python error is a
   bug. Behaviour the app tells the user about is a decision, not a bug. Never make a claim weaker only to get it through: if it
   has to be weaker, say so in its text.
7. **Plant a mistake** in a copy of the code and see the proof fail (turn a `<` around, drop a bracket, forget the blanks). A proof that
   cannot fail is worth nothing. `mistakes.py` does this for 41 mistakes: run it after you change a proof or make it faster, and add one with every new
   proof. Where the code has a quick way and a careful way, also count that the quick way was really taken: one odd
   cell can send everything the careful way, and the proof then compares a thing with itself.
8. **Make it fast without proving less.**
   - Sequences: walk them as a tree and undo, do not build each one from nothing (`test_script_is_the_sheet.py`, `test_shortcuts.py`).
   - One long input instead of many short ones, when only what stands next to each other matters (`test_big_files.py`).
   - Symmetry: leave out a case that is another one renamed, but only after asking where the names do matter (order!). Check with a planted
     mistake.
   - In `prover.py`, do not follow an answer that cannot be.
9. **Then remove the tests it stands for**: random and example tests of the same claim. Keep tests of messages, of the exact code that is written, of
   speed, and the examples that say what Excel does: those tie the claims to the real world.

## What could come next

- Charts: several value columns and lines split by a group in `test_chart_numbers.py`.
- `change_type` in `ops.py`: every text to a number, date, truth value and back.
- `fill_extended` in `prep.py`: filling per group and interpolating against the definition.
- Filters (`filter` with every comparison) on every type of column, the way `test_fill_and_replace.py` does replacing.
- `rowaxis.py` and `messy.py` guess what a person means. There is no definition to prove: leave them to examples.

Run them with `.venv/bin/pytest tests/proofs`, all sizes with `--full`.
A test that runs longer than 60 s fails (`pyproject.toml`), and `mistakes.py` stops after 120 s per mistake and prints `HANGS`.
