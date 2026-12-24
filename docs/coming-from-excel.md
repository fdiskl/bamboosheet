# Coming from Excel

Most things have the name you expect. You can also press Ctrl+K and type the Excel name, such as "vlookup".

| In Excel | In BambooSheet |
|---|---|
| PivotTable | Analyze > Pivot table |
| VLOOKUP, XLOOKUP | Analyze > Look up from another sheet |
| SUMIF for every group | Analyze > Summarize by group |
| Power Query, Append | Analyze > More > Append sheets |
| Power Query, Unpivot | Analyze > Turn columns into rows |
| Remove Duplicates | Clean > Remove duplicates |
| Text to Columns | Clean > Split a column |
| Flash Fill | Ctrl+E |
| Conditional Formatting | right-click a column > Highlight cells |
| Freeze Panes | right-click a column > Freeze up to here |
| AutoFilter | the arrow in a column header, or Ctrl+Shift+L |
| A macro you record | nothing to record: every step is already kept |

## Formulas work on columns

There are no addresses such as `B2`. You use the column's name, and the formula fills the whole column.

| Excel, in row 2 | BambooSheet, for the whole column |
|---|---|
| `=B2*C2` | `=price * quantity` |
| `=IF(B2>10,"high","low")` | `=IF(price > 10, "high", "low")` |
| `=B2*1.2`, with a space in the name | `=[unit price] * 1.2` |
| `=B2-B1` | `=price - price[i-1]` |
| `=B2*$H$1` | `=price * $rate` |

For the last one, press **$** above the table and give a single cell a name and a value.

## What is different

- **Empty stays empty.** An empty price times 2 is empty, not 0.
- **Capitals matter in `=`.** `north` and `North` are different. COUNTIF and SUMIF ignore capitals, as in Excel.
- **Summaries are new sheets.** A pivot table does not cover your data. It is worked out again when the data changes.
- **Colours are not read.** From an `.xlsx` file you get the values. Cell colours, number formats and macros stay behind.
- **Decimals follow the file.** Files with decimal commas open correctly. In formulas, write a point: `1.5`.
- **There is no print.** Save as an Excel workbook and print from there, or save a chart as a PDF.
- **Undo is unlimited**, and you can also change or delete any earlier step. The later ones run again.
