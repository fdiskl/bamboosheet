# The first 10 minutes

This uses the sample data that comes with BambooSheet: a small shop's sales, with a few mistakes in it. Start the app with `bamboosheet` and choose the sample data on the first page.

## 1. Look around

![The sample data](images/start.png)

Your table is on the left. Each column has a small picture of its values under the name. The steps are on the right; for now there is only one, opening the file. You can hide them with **Code** in the top right corner.

You move, select, copy and paste as in any spreadsheet. Double-click a cell to change it.

## 2. Fix the mistakes

Open **Clean > Suggestions**. BambooSheet lists what looks wrong, such as repeated rows. Press the button beside a suggestion to accept it. Nothing is changed before you do.

A line at the bottom of the window tells you what each step did. If it is not what you wanted, press Ctrl+Z.

## 3. Add a column

Press **+** at the right end of the table, name the column `total` and type:

```
=price * quantity
```

The formula fills the whole column. If you correct a price later, the total follows.

## 4. Summarize

Open **Analyze > Summarize by group**. Choose `region` as the group and the sum of `total`. The result is a new sheet; your data stays as it was.

![Totals per region](images/group.png)

## 5. Make a chart

Click a cell in the new sheet and press **Chart**. Pick a type, look at the picture, press **Add chart**.

## 6. Save

- **Save > Excel workbook** gives a file with your tables, your charts and a page listing the steps.
- **Save** alone saves the table as CSV, Excel, Parquet or JSON.
- **Export code** gives a Python script. Open that script in BambooSheet later to carry on where you stopped.

## If you cannot find something

Press Ctrl+K and type what you want, in your own words. Every command is there, with the place where it lives.

Next: [Coming from Excel](coming-from-excel.md) or [Do it again next month](next-month.md).
