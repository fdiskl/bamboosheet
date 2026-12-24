# Coming from pandas

Open a DataFrame from a script or from Jupyter:

```python
import bamboosheet

session = bamboosheet.show(df)   # your df is not changed
session["df"]                    # the table as it is now
```

In Jupyter `show` returns at once. In a script it waits until you press Ctrl+C.

Each click becomes a step with ordinary code:

```python
# %% Group by region
by_region = sales.groupby("region", as_index=False).agg(total_sum=("total", "sum"))
```

- Edit, move, switch off or delete any step. The later ones run again.
- Write your own code in the box at the bottom right. Shift+Enter runs it.
- **Export code** gives a script or a Jupyter notebook that runs without BambooSheet.
- **Continue in code editor** (above the steps) saves that script next to your data (or in the script you opened) and opens it in VS Code, Cursor, Zed, PyCharm or another editor it finds. Save changes there, and BambooSheet offers to load them. A script you changed is not replaced until you have loaded your changes: before that, the next one gets a new name. Set `BAMBOOSHEET_EDITOR` to choose the editor yourself.
- To use other packages, install BambooSheet in the same environment as them.
