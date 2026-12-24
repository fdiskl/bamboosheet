# Big files

Excel stops at 1,048,576 rows. BambooSheet has no such limit.

## What happens when you open one

A large text file (CSV and the like) is not loaded whole. You see the first rows at once, and the rest is read from the disk as you scroll. The window tells you when you are working with a part.

For these files, some things work on the whole file without loading it:

- scrolling, and going to any row with Ctrl+G
- **Find** (Ctrl+F), with a button to stop
- charts, when you choose to read all rows

Everything else works on the rows you loaded. BambooSheet says so, and you can load more.

## Big Excel files

Only the first rows are loaded. The bar above the table says so. Use **Load all** or **Choose rows and columns** for more. **Find** sees only the loaded rows. For frequent use, save the data as Parquet or CSV. Saving a part of a file asks first.

## Load what you need

You rarely need every column. Choose the columns and rows to load, and the file often fits easily.

Then:

- **Clean > More > Use less memory** stores repeated text more compactly.
- Save the table as **Parquet** instead of CSV. It is smaller and opens much faster.

## Many columns

For tables with hundreds or thousands of columns, use the **columns table**. It lists each column with its type, empty cells and range. You can search it, select columns by a rule, and delete or keep them together. Ctrl+G also goes to a column by name.
