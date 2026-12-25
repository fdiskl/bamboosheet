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
| `test_tables.py` | join, group, pivot, filter, sort, remove duplicates | up to a size |
| `test_rows_and_columns.py` | running, fill, scale, encode, unpivot, stack, compare, move, insert, delete | up to a size |
| `test_lookups.py` | XLOOKUP, VLOOKUP, INDEX/MATCH, the lookup window, SUMIFS and its family | up to a size |
| `test_same_values.py` | a changed column is always noticed | up to a size |
| `test_files_keep_text.py` | texts survive saving and opening | up to a size, and every character up to U+3000 |
| `test_undo.py` | undo and redo | sequences of 5 |
| `test_script_is_the_sheet.py` | the script always makes the sheet shown, and columns shown as formulas are right | sequences of 3 |

Helpers: `prover.py` (Z3 on ordinary Python code), `small.py` (all small tables).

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
   cannot fail is worth nothing.
8. **Then remove the tests it stands for**: random and example tests of the same claim. Keep tests of messages, of the exact code that is written, of
   speed, and the examples that say what Excel does: those tie the claims to the real world.

## What could come next

- Typed values: `parse_number`, `parse_date` and `comma_number` in `ops.py` over all short texts of digits, signs and separators.
- Reading a CSV: `_number_kind` and `_is_code` in `loaders.py` (numbers against codes with leading zeros) the same way.
- The quick Excel writer (`xlsxfast.py`, `xlsxsave.py`) against openpyxl for every kind of cell and every character.
- `reuse.py`: what it says can be kept, against running the code again, for all small steps.
- `server.py`: every combination of host, origin and token.
- Editing, switching off and deleting steps in the middle (`update_step`, `delete_step`) in `test_script_is_the_sheet.py`.
- `rowaxis.py` and `messy.py` guess what a person means. There is no definition to prove: leave them to examples.
- Numbers of charts: `tabulate` in `charts.py` against plain sums. The drawing itself stays with ordinary tests.

Run them with `.venv/bin/pytest tests/proofs`.
