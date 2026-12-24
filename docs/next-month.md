# Do it again next month

You cleaned the January file, added columns, made a summary and a chart. Now February arrives.

1. Open the January work. BambooSheet offers **Reopen last session** when it starts. You can also open a script you saved with **Export code**.
2. Choose **Open > Run the same steps on a new file** and pick the February file.
3. Look at the comparison before anything runs.

![January compared with February](images/new-file.png)

The window tells you:

- which columns are the same, new or missing;
- which columns are missing. For each one you can choose, from a list, the column of the new file to use instead (BambooSheet preselects one when the name looks alike, such as qty for quantity). Choose Nothing if there is none; the window says in red only if a step needs a column that is still missing;
- which values your steps mention that are not in the new file.

4. Press the button to run. The tables, formulas and charts now show February. One Undo brings January back.

If a step cannot run on the new file, BambooSheet names it and takes you there.

## Make steps that last

- Use **Filter** and **Find and replace** instead of correcting cells one by one. A correction typed into row 17 belongs to row 17 of the old file.
- Split off what you do not need with **Filter** rather than by deleting rows by hand.
- Switch a step off to see the result without it. Right-click a step for this.
- Read the short line after each step. "340 → 0 rows" means something in the new file is different.

## Without BambooSheet

The script from **Export code** runs on its own with Python, pandas and matplotlib. You can give it to a colleague or run it on a schedule. Change the file name at the top.
