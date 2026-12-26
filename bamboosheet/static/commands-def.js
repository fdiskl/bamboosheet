// Every command of the app, written once. The menus (toolbar, right-click, tabs, bottom bar) and the search are built from this list.
// `d` holds what the page offers: the grid, the dialogs, the calls. Nothing here draws; it only says what a command is called, what
// a person might type to find it, and what it does.
import { define, provide, FILL } from './commands.js';
import { sortWords } from './util.js';
import { KINDS as FORMAT_KINDS, QUICK } from './formats.js';
import { KINDS as CHART_KINDS } from './chart-dialog.js';
import { RULES } from './columns-table.js';
import { dialogSettings } from './dialogs.js';
import { codeNames, setCodeNames } from './prefs.js';
import { NOT_HERE } from './synonyms.js';

const second = (a) => ((d0.ctx.state?.sheets.length || 0) < 2 ? 'Needs a second sheet. Open another file or make a new sheet first.' : '');
let d0 = null;

export function defineAppCommands(d) {
  d0 = d;
  const { ctx, grid, info, openOpDialog, runOp, mutation, call, toast } = d;
  const dlg = (op) => (a) => openOpDialog(op, { ...(a.opts || {}), said: a.said });
  const textCol = (a) => (a.cols?.length === 1 && ['text', 'category'].includes(a.s?.columns[a.cols[0]]?.kind) ? '' : 'Click a cell of a text column first.');
  const one = (a) => (a.cols.length > 1 ? 'Works on one column at a time.' : '');
  const oneRange = (a) => (a.ranges.length > 1 ? 'Works on one block of cells at a time.' : '');
  const numberSel = (a) => (a.cols.some((c) => a.s.columns[c]?.kind === 'number') ? '' : 'Select a number column first.');
  const pick = (a) => a.cols[0];
  const nRows = (a) => a.ranges.reduce((k, x) => k + x.r1 - x.r0 + 1, 0);
  const lastRange = (a) => a.ranges[a.ranges.length - 1];

  // ---- toolbar buttons ---------------------------------------------------------------------------------------
  define([
    { id: 'file.open', menu: ['toolbar', 'open'], name: 'Open a file…', sc: 'open', sheet: false, run: () => d.openFileDialog(), help: null,
      about: 'Opens a CSV, Excel, JSON, Parquet or Feather file, or a notebook, and shows it as a sheet.',
      words: 'open, load, import, read file, csv, excel file, xlsx, tsv, parquet, json, notebook, ipynb, from disk, browse' },
    { id: 'file.open_settings', menu: 'open', name: 'Open with settings…', sheet: false, run: () => d.openFileDialog(), common: false,
      about: 'In the Open window, choose a file and press Open with settings: you see its lines and choose the separator, the header and the columns before it is read.',
      words: 'import settings, separator, delimiter, encoding, text import wizard, from text, import options, skip rows, header row' },
    { id: 'file.same_steps', help: 'new_file', menu: 'open', name: 'Run the same steps on a new file…', sheet: false, run: (a) => d.newFile(a.step), needs: () => d.canNewFile(),
      about: 'Chooses another file of the same kind and runs all your steps on it, after showing what is the same and what is different.',
      words: 'new file, same steps, replay, repeat, rerun, run again, apply to another file, next month file, replace the data, replace source, macro, batch, automate, refresh data, same file again, update the data' },
    { id: 'file.save', menu: ['toolbar', 'save'], name: 'Save data…', sc: 'save', run: () => d.atEndFirst('Save', () => d.saveDialog('data')),
      about: 'Writes a sheet to a CSV, Excel, Parquet or JSON file.',
      words: 'save, export, write file, download, csv, save as, store, parquet, json, export data' },
    { id: 'file.excel', help: 'excel_export', menu: 'save', name: 'Excel workbook (tables, charts, steps)…', run: () => d.atEndFirst('Save', () => d.excelDialog()),
      about: 'Writes the sheets, the charts and a page with your steps into one Excel file, and tells you first what cannot be carried over.',
      words: 'excel, xlsx, workbook, export to excel, save as excel, charts in excel, send to excel, share with excel users, steps page, spreadsheet file' },
    { id: 'edit.undo', menu: 'toolbar', name: 'Undo', sc: 'undo', run: () => mutation('undo', {}), needs: () => (ctx.state?.can_undo ? '' : 'Nothing to undo.'), sheet: false,
      about: 'Takes back the last change. Every change can be taken back.', words: 'undo, take back, revert, go back, oops, mistake, ctrl z, step back' },
    { id: 'edit.redo', menu: 'toolbar', name: 'Redo', sc: 'redo', run: () => mutation('redo', {}), needs: () => (ctx.state?.can_redo ? '' : 'Nothing to redo.'), sheet: false,
      about: 'Does again what you took back.', words: 'redo, again, forward, repeat last, ctrl y' },
    { id: 'rows.sort', menu: 'toolbar', name: 'Sort…', sc: 'sort', run: dlg('sort'), fills: 'sort', help: 'sort_asc',
      about: 'Puts the rows in order by one or more columns.',
      words: 'sort, order, rank, arrange, sort by, a to z, z to a, ascending, descending, smallest first, largest first, newest first, alphabetical, order by' },
    { id: 'rows.filter', menu: 'toolbar', name: 'Filter rows…', sc: 'filter', run: (a) => d.openOpDialog('filter', { col: a.opts?.col ?? d.grid.sel.ac, ...(a.opts || {}), said: a.said }), fills: 'filter', help: 'filter',
      words: 'filter, greater than, more than, bigger than, less than, smaller than, above, below, over, under, at least, at most, equal to, contains, starts with, between, keep rows, where, only show, hide rows, autofilter, find rows, rows with, rows where, select rows, subset, query, remove rows that' },
    { id: 'chart.new', menu: 'toolbar', name: 'Chart…', sc: 'chart', run: (a) => { if (a.said) toast.info(a.said, 9000); d.atEndFirst('Chart', () => d.openChartDialog(a.opts?.preset ? { preset: a.opts.preset } : {})); }, fills: (p, s) => FILL.chart(p, s, null),
      about: 'Draws a chart of the selected columns, or of the ones that fit best.',
      words: 'chart, graph, plot, diagram, visualize, picture, draw, insert chart, trendline, trend line, regression, show as a chart' },
    { id: 'view.panel', menu: ['toolbar', 'view'], name: 'Show or hide the code panel', run: () => d.togglePanel(), sheet: false, checked: () => !d.panelHidden(), checkbox: true,
      about: 'The panel at the right with every step as pandas code.', words: 'code, code panel, steps, history, timeline, show code, hide code, pandas code, script view' },
    { id: 'search.open', menu: 'toolbar', name: 'Search for a command', sc: 'search', run: () => d.openPalette(), sheet: false, searchable: false,
      about: 'Finds any command by what it does.', words: 'search, find a command, command palette, where is, how do i, ctrl k' },
  ]);

  // ---- Clean -----------------------------------------------------------------------------------------------
  define([
    { id: 'clean.suggestions', menu: 'clean', name: 'Suggestions…', help: 'suggestions', sub: () => (d.suggestionCount() ? `${d.suggestionCount()} to look at` : 'what to fix first'), plain: true, run: () => d.openSuggestions(),
      words: 'suggestions, what is wrong, check my data, problems, tidy up, data quality, fix, clean up, audit, messy' },
    { id: 'clean.drop_duplicates', menu: 'clean', sep: true, name: 'Remove duplicates…', help: 'drop_duplicates', sub: 'drop_duplicates', run: dlg('drop_duplicates'), fills: 'cols',
      words: 'remove duplicates, duplicates, dedupe, deduplicate, unique rows, same rows twice, repeated rows, drop duplicates, delete duplicate rows, distinct' },
    { id: 'clean.drop_missing', menu: 'clean', name: 'Remove rows with empty cells…', help: 'drop_missing', sub: 'dropna', run: dlg('drop_missing'), fills: 'cols',
      words: 'delete empty rows, remove empty rows, remove blanks, drop blank rows, incomplete rows, dropna, rows with missing values, go to special blanks, delete rows with nothing' },
    { id: 'clean.fill_missing', menu: 'clean', name: 'Fill empty cells…', help: 'fill_missing', sub: 'fillna', run: dlg('fill_missing'), fills: 'cols',
      words: 'fill blanks, fill empty, fill missing, replace blanks, fillna, impute, fill with zero, fill with average, forward fill, missing values, empty cells, nan, null' },
    { id: 'clean.change_type', menu: 'clean', sep: true, name: 'Change data type…', help: 'change_type', sub: 'astype', run: dlg('change_type'), fills: 'cols',
      words: 'data type, change type, convert, number stored as text, text to number, text to date, format as date, astype, to integer, to text, dates are text, category, boolean, cast' },
    { id: 'clean.text', menu: 'clean', name: 'Clean text…', help: 'text', sub: 'str.strip, str.lower', run: dlg('text'), fills: 'cols',
      words: 'clean text, trim, remove spaces, extra spaces, upper case, lower case, proper case, capitalize, title case, strip, uppercase, lowercase, tidy text, whitespace' },
    { id: 'clean.replace', menu: 'clean', name: 'Find and replace…', help: 'replace', sub: 'replace', run: dlg('replace'), fills: 'cols',
      words: 'find and replace, replace, substitute, change text, swap, ctrl h, replace all, rename values' },
    { id: 'clean.split_column', menu: 'clean', name: 'Split a column…', help: 'split_column', sub: 'str.split', run: dlg('split_column'), fills: 'cols',
      words: 'split a column, split names, text to columns, split text, separate, first name last name, delimiter, comma separated, str.split, divide a column, one column into two' },
    { id: 'clean.merge_similar', common: false, menu: 'clean', name: 'Unify similar spellings…', help: 'merge_similar', sub: 'replace', run: (a) => d.mergeSimilar(a.opts?.cols?.[0] ?? pick(a)), needs: (a) => textCol(a),
      words: 'merge similar values, merge similar, unify spellings, similar values, spelling, typos in names, same name written differently, fuzzy, group spellings, clean names, inconsistent values, fix spelling' },
    { id: 'clean.tidy_names', common: false, menu: 'clean', name: 'Tidy column names…', help: 'tidy_names', sub: 'columns.str.strip', run: dlg('tidy_names'),
      words: 'tidy names, column names, headings, snake case, rename all columns, clean headers, spaces in headings, lower case headings, normalize column names' },
    { id: 'clean.header_row', common: false, menu: 'clean', name: 'Use first row as header', help: 'header_row', sub: 'columns = row 0', run: () => runOp('use_row_as_header', { row: 0 }),
      words: 'first row as header, header row, promote headers, column names from row, use row as headings, headings are in the first row' },
    { id: 'clean.fill_example', common: false, menu: 'clean', name: 'Fill by example', help: 'fill_example', sc: 'fill-example', sub: 'from your examples', run: () => d.fillByExample(d.grid.sel.ac),
      words: 'fill by example, flash fill, pattern, from examples, autofill pattern, ctrl e, extract part of text, combine names' },
    { id: 'clean.outliers', common: false, menu: 'clean', sep: true, name: 'Flag unusual values…', help: 'outliers', sub: 'IQR, z-score', run: dlg('flag_outliers'), fills: 'cols',
      words: 'outliers, unusual values, flag, anomalies, extreme values, z score, iqr, odd values, errors in data' },
    { id: 'clean.reduce_memory', common: false, menu: 'clean', name: 'Use less memory', help: 'reduce_memory', sub: 'astype, category', run: () => runOp('reduce_memory', {}),
      words: 'less memory, smaller, shrink, reduce memory, compress, big file, memory, downcast, category type, make it lighter' },
  ]);

  // ---- Reshape ---------------------------------------------------------------------------------------------
  define([
    { id: 'reshape.group', menu: 'reshape', name: 'Summarize by group…', help: 'group', sub: 'groupby', run: dlg('group'), fills: 'group',
      words: 'summarize by group, group by, groupby, subtotal, totals per, average per month, average per group, sum per category, total by, count per, average by, per region, aggregate, summary table, sumif, averageif, countif, how many per' },
    { id: 'reshape.pivot', menu: 'reshape', name: 'Pivot table…', help: 'pivot', sub: 'pivot_table', run: dlg('pivot'), fills: 'pivot',
      words: 'pivot table, pivottable, pivot, cross tab, crosstab, rows and columns, months across, cities down, average per month, summary by two columns, percent of total, percentage of total, share of total, matrix' },
    { id: 'reshape.unpivot', menu: 'reshape', name: 'Turn columns into rows…', help: 'unpivot', sub: 'melt', run: dlg('unpivot'),
      words: 'turn columns into rows, unpivot, melt, wide to long, columns to rows, reshape long, stack columns, months in columns, transpose some' },
    { id: 'reshape.transpose', menu: 'reshape', name: 'Rotate rows and columns…', help: 'transpose', sub: 'transpose', run: dlg('transpose'),
      words: 'rotate rows and columns, transpose, swap rows and columns, turn rows into columns, turn columns into rows, flip table, rotate table' },
    { id: 'reshape.join', menu: 'reshape', name: 'Combine two sheets…', help: 'join', sub: 'merge', run: dlg('join'), needs: second,
      words: 'combine two sheets, join, join two tables, merge, merge tables, inner join, left join, match rows, relate tables, add columns from another sheet, combine tables' },
    { id: 'reshape.lookup', menu: 'reshape', name: 'Look up from another sheet…', help: 'lookup', sub: 'lookup', run: dlg('lookup'), needs: second,
      words: 'look up, lookup, vlookup, xlookup, hlookup, index match, find in other sheet, bring a column over, match and take, tier, price list, bracket, approximate match' },
    { id: 'reshape.stack', common: false, menu: 'reshape', name: 'Append sheets…', help: 'stack', sub: 'concat', run: dlg('stack'), needs: second,
      words: 'stack sheets, append sheets, append, concat, concatenate, union, put sheets under each other, add rows from another sheet, combine months, append queries, one below the other' },
    { id: 'reshape.compare', common: false, menu: 'reshape', name: 'Compare two sheets…', help: 'compare', sub: 'what changed', run: dlg('compare'), needs: second,
      words: 'compare two sheets, compare, difference, what changed, diff, spreadsheet compare, old and new, changes between versions, added rows, removed rows, reconcile' },
    { id: 'reshape.running', menu: 'reshape', name: 'Running total or moving average…', help: 'running', sub: 'cumsum, rolling', run: dlg('running'), fills: 'cols',
      words: 'running total, cumulative sum, cumsum, moving average, rolling average, rolling mean, rank, change from previous row, percent change, growth, previous row, lag, year over year, cumulative' },
    { id: 'reshape.describe', common: false, menu: 'reshape', sep: true, name: 'Summary statistics…', help: 'describe', sub: 'describe', run: dlg('describe'),
      words: 'summary statistics, describe, statistics, mean median std, min max, data analysis, descriptive statistics, quick numbers, five number summary' },
    { id: 'reshape.value_counts', common: false, menu: 'reshape', name: 'Count values…', help: 'value_counts', sub: 'value_counts', run: dlg('value_counts'), fills: 'cols',
      words: 'count values, value counts, count how many, how many of each, frequency, countif, tally, most common, frequency table, distinct values' },
    { id: 'reshape.correlation', common: false, menu: 'reshape', name: 'Correlation…', help: 'correlation', sub: 'corr', run: dlg('correlation'),
      words: 'correlation, corr, correlate, related columns, which columns go together, pearson, correlation matrix, relationship between numbers' },
    { id: 'reshape.overview', menu: 'reshape', name: 'Overview of this sheet…', help: 'overview', sub: 'isna, nunique, memory', run: () => d.openOverview(),
      words: 'overview, info, shape, size of the sheet, how many rows, how many columns, empty cells, memory, summary of sheet, df.info' },
    { id: 'reshape.columns_table', common: false, menu: ['reshape', 'view'], name: 'Columns as a table…', help: 'columns_table', sub: 'type, blanks, spike', run: () => d.showColumns(),
      words: 'columns as a table, list of columns, column types, columns overview, wide sheet, find a column, blanks per column, what columns are there, data dictionary, profile' },
    { id: 'reshape.reset_index', common: false, menu: 'reshape', sep: true, name: 'Renumber the rows…', help: 'reset_index', sub: 'reset_index', run: dlg('reset_index'),
      words: 'renumber rows, reset index, row numbers, index, number the rows again, 0 1 2, fix row labels' },
    // Prepare: kept behind "More..."; found by search
    { id: 'prep.split_rows', help: 'split_rows', menu: 'reshape', common: false, sep: true, sub: 'for models', name: 'Split into train, validation and test…', run: dlg('split_rows'), about: 'Adds a column that says which part each row belongs to, for training and testing a model.',
      words: 'train test split, split into train validation test, training set, test set, holdout, validation set, split rows, machine learning, model, random split, stratified, split by time, prepare data, prepare for models, hold out' },
    { id: 'prep.transform', help: 'transform', menu: 'reshape', common: false, name: 'Scale or limit values…', run: dlg('transform'), fills: 'cols', about: 'Rescales number columns (standardize, 0 to 1, logarithm, rank) or cuts off extreme values.',
      words: 'scale values, standardize, normalize, z score, min max, minmax, clip, limit values, cap outliers, winsorize, winsorise, log transform, rank, robust scale, rescale, feature scaling, prepare data' },
    { id: 'prep.encode', help: 'encode', menu: 'reshape', common: false, name: 'Categories to numbers…', run: dlg('encode'), fills: 'cols', about: 'Turns text categories into numbers a model can use: one column per category, an order, frequencies or target means.',
      words: 'categories to numbers, one hot, onehot, dummies, get dummies, dummy variables, ordinal, label encoding, frequency encoding, target encoding, rare categories, encode, text to numbers for a model, prepare data' },
    { id: 'prep.sample', help: 'sample_rows', menu: 'reshape', common: false, name: 'Random sample…', run: dlg('sample_rows'), about: 'Takes a number or a share of the rows, chosen at random with a seed so that it can be repeated.',
      words: 'random sample, sample, pick random rows, shuffle, subset of rows, take 10 percent, sample rows, randomize, bootstrap, smaller copy' },
    { id: 'prep.relation', help: 'relation', menu: 'reshape', common: false, name: 'What goes with…', run: dlg('relation'), about: 'Makes a sheet that says how strongly each column goes with one column you choose, strongest first.',
      words: 'what goes with, relation to a column, which columns predict, feature importance, relationship with target, strength, association, correlation with target, cramers v, eta, drivers' },
  ]);

  // ---- Export code, Theme, Help ------------------------------------------------------------------------------
  define([
    { id: 'code.editor', menu: 'export', name: 'Continue in code editor', run: () => d.openInEditor(), about: 'Saves all steps as a Python script next to your data and opens it in your code editor.',
      words: 'continue in code editor, open in editor, vs code, vscode, cursor, zed, pycharm, sublime, ide, edit script' },
    { id: 'code.py', menu: 'export', name: 'Download script (.py)', run: () => d.exportScript('py', 'download'), about: 'Downloads all steps as a Python script you can run again.',
      words: 'download script, python script, py file, export code, save code, macro to steps, code, pandas code, script' },
    { id: 'code.ipynb', menu: 'export', name: 'Download notebook (.ipynb)', run: () => d.exportScript('ipynb', 'download'), about: 'Downloads all steps as a Jupyter notebook.',
      words: 'notebook, jupyter, ipynb, download notebook, export notebook, colab' },
    { id: 'code.copy', menu: 'export', name: 'Copy script', run: () => d.exportScript('py', 'copy'), about: 'Copies all steps as Python code to the clipboard.',
      words: 'copy script, copy code, clipboard code, copy python, paste into editor' },
    { id: 'code.folder', menu: 'export', sep: true, name: 'Save script to a folder…', run: () => d.saveDialog('script'), about: 'Writes the script into a folder you choose.',
      words: 'save script, script to folder, write py file, save code to folder' },
  ]);
  define([
    { id: 'theme.system', menu: ['theme', 'more'], at: { more: 1 }, section: { more: 'Theme' }, name: 'Same as the system', sheet: false, checked: () => d.theme() === 'system', run: () => d.setTheme('system'), about: 'Follows the light or dark setting of your computer.', words: 'theme, system theme, automatic theme, follow the system, appearance' },
    { id: 'theme.light', menu: ['theme', 'more'], at: { more: 2 }, name: 'Light', sheet: false, checked: () => d.theme() === 'light', run: () => d.setTheme('light'), about: 'Dark text on a light background.', words: 'light theme, light mode, bright, white background, day mode' },
    { id: 'theme.dark', menu: ['theme', 'more'], at: { more: 3 }, name: 'Dark', sheet: false, checked: () => d.theme() === 'dark', run: () => d.setTheme('dark'), about: 'Light text on a dark background.', words: 'dark theme, dark mode, night mode, black background, easier on the eyes' },
    { id: 'help.keys', menu: ['help', 'more'], at: { more: 4 }, section: { more: 'Help and view' }, name: 'Keyboard shortcuts', sc: 'help', sheet: false, run: () => d.shortcutsDialog(), about: 'Lists every shortcut, with a search.', words: 'keyboard shortcuts, keys, hotkeys, shortcuts, help, key bindings, cheat sheet' },
    { id: 'help.tips', menu: ['help', 'more'], at: { more: 5 }, name: 'Show tips', sheet: false, checkbox: true, checked: () => d.tipsOn(), sub: 'a note when you rest on an entry', plain: true, run: () => d.toggleTips(),
      about: 'Small notes that appear when you rest the pointer on a menu entry or a setting.', words: 'tips, tooltips, hints, help notes, show help, explain, turn off tips' },
    { id: 'help.codenames', menu: ['help', 'more'], at: { more: 6 }, name: 'Show code names', sheet: false, checkbox: true, checked: () => codeNames(), sub: 'the pandas name beside an entry', plain: true,
      run: () => { setCodeNames(!codeNames()); d.toast.info(codeNames() ? 'Code names are shown beside the entries.' : 'Code names are hidden. The tip of an entry still has them.'); },
      about: 'Shows the pandas name (groupby, melt, dropna...) beside the menu entries and in the title of a window. Off, the words say what it does; the tip of every entry always has the name.',
      words: 'code names, pandas names, function names, show pandas, python names, technical names, learn pandas, show the code word, groupby name' },
  ]);

  // ---- column menu -----------------------------------------------------------------------------------------------
  const fmtOf = (a) => d.grid.getFormat(pick(a));
  define([
    { id: 'col.sort_asc', menu: 'col', name: (a) => sortWords(a.s?.columns[pick(a)]?.kind)[0], help: 'sort_asc', run: (a) => runOp('sort', { by: [{ col: pick(a), asc: true }] }),
      words: 'sort a to z, sort ascending, smallest to largest, oldest first, low to high, order this column, sort the column' },
    { id: 'col.sort_desc', menu: 'col', name: (a) => sortWords(a.s?.columns[pick(a)]?.kind)[1], help: 'sort_desc', run: (a) => runOp('sort', { by: [{ col: pick(a), asc: false }] }),
      words: 'sort z to a, sort descending, largest to smallest, newest first, high to low, reverse order' },
    { id: 'col.filter', menu: 'col', name: 'Filter…', help: 'filter', sc: 'filter', run: (a) => openOpDialog('filter', { col: pick(a) }), searchable: false,
      words: 'filter this column, filter rows by this column, keep rows where this column' },
    { id: 'col.filter_menu', common: false, menu: 'col', name: 'Filter menu', help: 'filter_menu', sc: 'filter-menu', needs: one, run: (a) => { const el = d.grid.headEls.get(pick(a)); if (el) d.openPopover(d.grid, pick(a), el); },
      words: 'filter menu, tick values, untick values, pick values, drop down filter, list of values, autofilter arrow, value list, search values' },
    { id: 'col.colour_scale', common: false, menu: 'col', sep: true, name: 'Colour scale', help: 'colour_scale', show: (a) => a.cols.length === 1 && a.s.columns[pick(a)]?.kind === 'number', checked: (a) => fmtOf(a) === 'scale', run: (a) => d.grid.setFormat(pick(a), fmtOf(a) === 'scale' ? null : 'scale'),
      needs: (a) => (a.s.columns[pick(a)]?.kind === 'number' && a.cols.length === 1 ? '' : 'Select one number column first.'),
      words: 'colour scale, color scale, heat map colours, shade cells, conditional formatting, colour by size, gradient, color cells by value' },
    { id: 'col.data_bars', common: false, menu: 'col', name: 'Data bars', help: 'data_bars', show: (a) => a.cols.length === 1 && a.s.columns[pick(a)]?.kind === 'number', checked: (a) => fmtOf(a) === 'bars', run: (a) => d.grid.setFormat(pick(a), fmtOf(a) === 'bars' ? null : 'bars'),
      needs: (a) => (a.s.columns[pick(a)]?.kind === 'number' && a.cols.length === 1 ? '' : 'Select one number column first.'),
      words: 'data bars, bars in cells, in cell bars, conditional formatting bars, bar in each cell, databar' },
    { id: 'col.number_format', common: false, menu: 'col', name: 'Number format…', help: 'number_format', sub: 'percent, currency, decimals: only how it looks', plain: true, show: (a) => numberSel(a) === '', needs: numberSel,
      checked: (a) => (a.cols.some((c) => a.s.columns[c]?.format) ? true : undefined), run: (a) => d.openFormatDialog(a.cols, d.grid),
      words: 'number format, format cells, decimals, percent, currency, thousands separator, scientific, round for display, show as percent, dollars, euro, how many decimals, comma style' },
    { id: 'col.highlight', common: false, menu: 'col', name: 'Highlight cells…', help: 'highlight', show: (a) => a.cols.length === 1, needs: one, checked: (a) => (a.cols.length === 1 && d.grid.getHighlight(pick(a)) ? true : undefined), run: (a) => d.openHighlightDialog(d.grid, pick(a)),
      words: 'highlight cells, conditional formatting, colour cells, color rules, highlight duplicates, highlight values above, mark cells, highlight rules, cell colour' },
    { id: 'col.freeze', common: false, menu: 'col', sep: true, name: 'Freeze up to here', help: 'freeze', show: (a) => a.cols[a.cols.length - 1] + 1 !== d.grid.frozenCount(), run: (a) => d.grid.setFrozen(a.cols[a.cols.length - 1] + 1),
      about: 'Keeps the columns up to this one in view when you scroll sideways. The heading row always stays in view.',
      words: 'freeze, freeze panes, freeze top row, freeze first column, freeze columns, keep columns in view, lock columns, pin column, sticky column, lock header' },
    { id: 'col.unfreeze', menu: 'col', name: 'Unfreeze columns', help: 'unfreeze', show: () => d.grid.frozenCount() > 0, needs: () => (d.grid.frozenCount() > 0 ? '' : 'No column is frozen.'), run: () => d.grid.setFrozen(0),
      words: 'unfreeze, unfreeze panes, unlock columns, unpin columns, stop freezing' },
    { id: 'col.hide', menu: 'col', name: (a) => (a.cols.length > 1 ? `Hide ${a.cols.length} columns` : 'Hide column'), help: 'hide_column', sub: 'only in this view: the data and exports keep it', plain: true, needs: (a) => (a.cols.length >= d.grid.nCols ? 'At least one column must stay.' : ''), run: (a) => d.grid.hideColumns(a.cols),
      words: 'hide column, hide columns, hide, conceal, not show a column, remove from view, collapse column' },
    { id: 'col.show_hidden', menu: 'col', name: () => `Show hidden columns (${d.grid.hiddenCount()})`, help: 'show_hidden', show: () => d.grid.hiddenCount() > 0, needs: () => (d.grid.hiddenCount() ? '' : 'No column is hidden.'), run: () => d.grid.showHidden(),
      words: 'show hidden columns, unhide, unhide columns, bring back columns, reveal columns' },
    { id: 'col.rename', menu: 'col', sep: true, name: 'Rename', help: 'rename', needs: one, run: (a) => d.grid.startRename(pick(a)),
      words: 'rename column, rename, change heading, change column name, relabel, new name for column' },
    { id: 'col.duplicate', common: false, menu: 'col', name: 'Duplicate', help: 'duplicate', needs: one, run: (a) => runOp('duplicate_column', { col: pick(a) }),
      words: 'duplicate column, copy column, clone column, make a copy of a column' },
    { id: 'col.insert_left', menu: 'col', name: 'Insert column left', help: 'insert_left', needs: one, run: (a) => openOpDialog('add_column', { at: pick(a) }),
      words: 'insert column left, add column before, new column to the left, insert column, add column' },
    { id: 'col.insert_right', common: false, menu: 'col', name: 'Insert column right', help: 'insert_right', needs: one, run: (a) => openOpDialog('add_column', { at: a.cols[a.cols.length - 1] + 1 }),
      words: 'insert column right, add column after, new column to the right, add a column next to' },
    { id: 'col.move_left', common: false, menu: 'col', name: 'Move left', help: 'move_left', needs: (a) => one(a) || (pick(a) === 0 ? 'Already the first column.' : ''), run: (a) => runOp('move_column', { col: pick(a), to: pick(a) - 1 }).then((st) => st && d.grid.setSel(0, pick(a) - 1, a.s.rows - 1, pick(a) - 1, 'col')),
      words: 'move column left, move left, reorder columns, change column order, shift column' },
    { id: 'col.move_right', common: false, menu: 'col', name: 'Move right', help: 'move_right', needs: (a) => one(a) || (pick(a) >= a.s.columns.length - 1 ? 'Already the last column.' : ''), run: (a) => runOp('move_column', { col: pick(a), to: pick(a) + 1 }).then((st) => st && d.grid.setSel(0, pick(a) + 1, a.s.rows - 1, pick(a) + 1, 'col')),
      words: 'move column right, move right, reorder columns, change column order, shift column' },
    { id: 'col.change_type', menu: 'col', sep: true, name: 'Change data type…', help: 'change_type', run: dlg('change_type'), searchable: false,
      words: 'change data type of this column, convert this column, to number, to date, to text' },
    { id: 'col.fill_missing', menu: 'col', name: 'Fill empty cells…', help: 'fill_missing', run: dlg('fill_missing'), searchable: false, words: 'fill empty cells of this column, fill blanks in this column' },
    { id: 'col.fill_example', common: false, menu: 'col', name: 'Fill by example', help: 'fill_example', sc: 'fill-example', needs: one, run: (a) => d.fillByExample(pick(a)), searchable: false, words: 'fill this column by example, flash fill this column' },
    { id: 'col.text', common: false, menu: 'col', name: 'Clean text…', help: 'text', run: dlg('text'), searchable: false, words: 'clean text in this column, trim this column, upper case this column' },
    { id: 'col.merge_similar', common: false, menu: 'col', name: 'Unify similar spellings…', help: 'merge_similar', needs: (a) => one(a) || textCol(a), run: (a) => d.mergeSimilar(pick(a)), searchable: false, words: 'merge similar values in this column, unify spellings in this column, spellings of this column' },
    { id: 'col.freeze_values', menu: 'col', name: 'Replace formula with values', about: 'Turns a formula column into plain values. The numbers stay; the formula is no longer worked out again.',
      show: (a) => a.cols.some((c) => a.s.columns[c]?.formula), needs: (a) => (a.cols.some((c) => a.s.columns[c]?.formula) ? '' : 'Select a formula column first (its heading shows fx).'),
      run: (a) => mutation('freeze_columns', { sheet: a.s.name, cols: a.cols.filter((c) => a.s.columns[c]?.formula) }),
      words: 'replace formula with values, formula to values, paste values, paste as values, freeze formula, convert formula to value, keep the numbers, make static, stop recalculating, remove formula, hardcode' },
    { id: 'col.select_by_rule', help: 'select_by_rule', menu: 'col', common: false, name: 'Select columns by rule…', about: 'Selects the columns that are constant, nearly constant, mostly blank or a copy of another one, so that you can look at them and delete them.',
      run: (a) => d.showColumns({ rule: a.opts?.rule }),
      words: 'select by rule, constant columns, columns with one value, nearly constant, mostly blank columns, empty columns, duplicate columns, correlated columns, useless columns, columns to drop, near zero variance' },
    { id: 'col.delete', menu: 'col', sep: true, name: (a) => (a.cols.length > 1 ? `Delete ${a.cols.length} columns` : 'Delete column'), help: 'delete_column', danger: true, run: (a) => runOp('delete_columns', { cols: a.cols }),
      words: 'delete column, delete columns, remove column, drop column, remove a column, get rid of a column, drop columns' },
  ]);

  // ---- row and cell menus --------------------------------------------------------------------------------------
  define([
    { id: 'row.insert_above', menu: 'row', name: (a) => (nRows(a) > 1 ? `Insert ${nRows(a)} rows above` : 'Insert row above'), help: 'insert_row_above', needs: oneRange, run: (a) => runOp('insert_rows', { at: lastRange(a).r0 ?? a.row, count: nRows(a) }),
      words: 'insert row above, add row, new row above, insert rows, add a row, blank row above' },
    { id: 'row.insert_below', menu: 'row', name: (a) => (nRows(a) > 1 ? `Insert ${nRows(a)} rows below` : 'Insert row below'), help: 'insert_row_below', needs: oneRange, run: (a) => runOp('insert_rows', { at: lastRange(a).r1 + 1, count: nRows(a) }),
      words: 'insert row below, add row below, new row below, append a row, blank row below, add row at the end' },
    { id: 'row.header', common: false, menu: 'row', sep: true, name: 'Use this row as header', help: 'row_header', needs: (a) => oneRange(a) || (nRows(a) > 1 ? 'Select one row.' : ''), run: (a) => runOp('use_row_as_header', { row: lastRange(a).r0 }),
      words: 'use this row as header, row as headings, make row the column names, headers are in this row, promote row to header' },
    { id: 'row.copy', menu: 'row', name: 'Copy', help: 'copy', sc: 'copy', needs: oneRange, run: () => d.copyRemote(d.grid.selRange()),
      words: 'copy, copy cells, copy to clipboard, ctrl c, copy the selection' },
    { id: 'row.chart', menu: 'row', name: (a) => (nRows(a) > 1 ? 'Chart these rows' : 'Chart this row'), help: 'chart_row', sub: 'drawn across the number columns', plain: true, show: () => d.wideSheet(),
      needs: () => (d.wideSheet() ? '' : 'Needs a sheet with many number columns, where each row is a measurement.'), run: (a) => { const rows = []; for (const x of a.ranges) for (let r = x.r0; r <= x.r1 && rows.length < 500; r++) rows.push(r); d.openChartDialog({ rows }); },
      words: 'chart this row, chart rows, plot a row, row as a line, measurement across columns, spectrum, curve of a row' },
    { id: 'row.x_axis', menu: 'row', name: (a) => (d.grid.xRow() === lastRange(a)?.r0 && a.ranges.length === 1 && nRows(a) === 1 ? 'Stop using as x axis' : 'Use as x axis'), help: 'x_row', sub: 'the positions the other rows are drawn against', plain: true, show: () => d.wideSheet(),
      needs: (a) => (d.wideSheet() ? (oneRange(a) || (nRows(a) > 1 ? 'Select one row.' : '')) : 'Needs a sheet with many number columns.'), run: (a) => d.markXRow(d.grid.xRow() === lastRange(a)?.r0 ? null : lastRange(a)?.r0),
      words: 'use as x axis, x axis row, positions row, wavelength row, axis values, horizontal axis from a row' },
    { id: 'row.delete', menu: 'row', sep: true, name: (a) => (nRows(a) > 1 ? `Delete ${nRows(a)} rows` : 'Delete row'), help: 'delete_row', danger: true,
      run: async (a) => { for (const x of [...a.ranges].sort((p, q) => q.r0 - p.r0)) if (!(await runOp('delete_rows', { row0: x.r0, row1: x.r1 }))) return; },
      words: 'delete row, delete rows, remove row, remove rows, drop rows, get rid of a row' },
    { id: 'cell.copy', menu: 'cell', name: 'Copy', help: 'copy', sc: 'copy', needs: oneRange, run: () => d.copyRemote(d.grid.selRange()), searchable: false, words: 'copy, copy cells, ctrl c' },
    { id: 'cell.cut', menu: 'cell', name: 'Cut', help: 'cut', sc: 'copy:1', needs: oneRange, run: async () => { if (await d.copyRemote(d.grid.selRange())) d.clearRange(d.grid.selRanges()); }, words: 'cut, cut cells, move cells, ctrl x' },
    { id: 'cell.fill_down', menu: 'cell', name: 'Fill down', help: 'fill_down', sc: 'fill-down', run: () => d.fillDown(d.grid.selRanges()), words: 'fill down, copy down, repeat the value above, drag down, ctrl d, fill the cells below, same value below' },
    { id: 'cell.clear', menu: 'cell', name: 'Clear', help: 'clear', sc: 'clear', run: () => d.clearRange(d.grid.selRanges()), words: 'clear, clear cells, empty the cells, delete contents, erase, clear contents, delete key' },
    { id: 'cell.edit', common: false, menu: 'cell', sep: true, name: 'Edit cell', help: 'edit_cell', sc: 'edit', run: () => { d.grid.focus(); d.grid.beginEdit(null); }, words: 'edit cell, change a cell, type in a cell, f2, edit the value, edit formula' },
    { id: 'cell.full_value', menu: 'cell', name: 'Show full value…', help: 'full_value', needs: oneRange, run: () => d.showFullValue(d.grid.sel.ar, d.grid.sel.ac), words: 'show full value, long text, read the whole cell, cut off text, see everything in a cell, expand cell' },
    { id: 'cell.keep_equal', menu: 'cell', name: 'Keep rows equal to this value', help: 'keep_equal', needs: () => (d.grid.isCut(d.grid.sel.ar, d.grid.sel.ac) ? 'The text is too long to filter by.' : ''),
      run: () => { const r = d.grid.sel.ar, c = d.grid.sel.ac, val = d.grid.rawValue(r, c); return runOp('filter', { conditions: [{ col: c, op: val === '' ? 'blank' : 'eq', ...(val === '' ? {} : { value: val, match_case: true }) }], match: 'all' }); },
      words: 'keep rows equal to this value, filter by selection, filter by this cell, only rows like this one, same value as this cell' },
    { id: 'cell.insert_row', common: false, menu: 'cell', sep: true, name: 'Insert row above', help: 'insert_row_above', needs: oneRange, searchable: false, run: (a) => runOp('insert_rows', { at: a.row ?? lastRange(a).r0, count: 1 }), words: 'insert row above this cell, add a row here' },
    { id: 'cell.delete_row', menu: 'cell', name: 'Delete row', help: 'delete_row', danger: true, needs: oneRange, searchable: false, run: (a) => runOp('delete_rows', { row0: a.row ?? lastRange(a).r0, row1: a.row ?? lastRange(a).r0 }), words: 'delete the row of this cell, remove this row' },
  ]);

  // ---- the menu of one step --------------------------------------------------------------------------------------
  const noStep = (a) => (a.step ? '' : 'There is no step yet.');
  const here = (a) => noStep(a) || '';
  define([
    { id: 'step.go', common: false, menu: 'step', name: 'Go here', sub: 'marker after this step', plain: true, sheet: false, needs: (a) => noStep(a) || (a.nb.cursor === a.i + 1 ? 'The marker is already after this step.' : ''), run: (a) => a.nb.goto(a.i + 1),
      about: 'Shows the sheet as it was just after this step. Later steps wait.', words: 'go to this step, show this step, time travel, marker here, earlier version, how it looked after this step' },
    { id: 'step.insert_before', common: false, menu: 'step', name: 'Insert before', sheet: false, needs: here, run: (a) => a.nb.goto(a.i).then(() => a.nb.openInline()), about: 'Puts the marker before this step and opens a box to write a new step there.', words: 'insert a step before, add a step before, new step earlier, step in the middle, put a step before this one' },
    { id: 'step.insert_after', menu: 'step', name: 'Insert after', sheet: false, needs: here, run: (a) => a.nb.goto(a.i + 1).then(() => a.nb.openInline()), about: 'Puts the marker after this step and opens a box to write a new step there.', words: 'insert a step after, add a step after, new step here, step in the middle, put a step after this one' },
    { id: 'step.edit', menu: 'step', sep: true, name: 'Edit', sheet: false, needs: (a) => noStep(a) || (a.editable ? '' : 'This step is code. Use Edit code.'), run: (a) => a.nb.editStep?.(a.step), about: 'Opens the window of this step again with your choices, to change them.', words: 'edit step, change a step, change my choices, reopen the window, edit this step, modify step' },
    { id: 'step.copy_code', menu: 'step', name: 'Copy code', sheet: false, needs: here, run: async (a) => { try { await navigator.clipboard.writeText(a.step.code || ''); d.toast.info('Code of the step copied'); } catch { d.toast.error('The browser blocked clipboard access.'); } },
      about: 'Copies the pandas code of this step to the clipboard.', words: 'copy code, copy the code of a step, copy step code, copy pandas of this step, clipboard step' },
    { id: 'step.new_file', menu: 'step', name: 'Run the same steps on a new file\u2026', help: 'new_file', sheet: false, searchable: false, show: (a) => a.step?.op === 'open' && !!a.step.params?.path, run: (a) => d.newFile(a.step),
      words: 'run the same steps on a new file, new file, replace this file, same steps another file, replay on a new file' },
    { id: 'step.edit_code', menu: 'step', name: 'Edit code', sheet: false, needs: here, run: (a) => a.nb.els.get('s:' + a.step.id)?.el.querySelector('pre.code')?.click(), about: 'Changes the pandas code of this step by hand.', words: 'edit code, change the code, edit pandas, modify the python, edit the step as code' },
    { id: 'step.off', menu: 'step', name: (a) => (a.step?.status === 'off' ? 'Switch on' : 'Switch off'), sheet: false, needs: here, run: (a) => mutation('step_off', { id: a.step.id, off: a.step.status !== 'off' }),
      about: 'Leaves this step out without deleting it, or brings it back.', words: 'switch off a step, disable a step, skip a step, turn off, enable a step, switch on, ignore this step, comment out' },
    { id: 'step.split', common: false, menu: 'step', sep: true, name: 'Split into steps', sub: 'one step per statement or # %% block', plain: true, sheet: false, needs: (a) => noStep(a) || (a.splittable ? '' : 'This step is one statement.'), run: (a) => mutation('step_split', { id: a.step.id }),
      about: 'Makes each statement of a code step its own step, so that you can go to any of them.', words: 'split a step, one step per statement, break up code, divide a step, cells' },
    { id: 'step.join', common: false, menu: 'step', name: 'Join with next step', sheet: false, needs: (a) => noStep(a) || (a.i >= a.n - 1 ? 'This is the last step.' : ''), run: (a) => mutation('step_join', { id: a.step.id }),
      about: 'Joins this step and the next one into one.', words: 'join steps, merge steps, combine steps, make one step, merge with the next step' },
    { id: 'step.up', common: false, menu: 'step', sep: true, name: 'Move up', sc: 'step-move', sheet: false, needs: (a) => noStep(a) || (a.i === 0 ? 'This is the first step.' : ''), run: (a) => a.nb.move(a.step.id, a.i - 1),
      about: 'Runs this step earlier. The steps after it are worked out again.', words: 'move step up, run earlier, reorder steps, change the order of steps, earlier in the list' },
    { id: 'step.down', common: false, menu: 'step', name: 'Move down', sc: 'step-move:1', sheet: false, needs: (a) => noStep(a) || (a.i >= a.n - 1 ? 'This is the last step.' : ''), run: (a) => a.nb.move(a.step.id, a.i + 1),
      about: 'Runs this step later. The steps after it are worked out again.', words: 'move step down, run later, reorder steps, change the order of steps, later in the list' },
    { id: 'step.delete', menu: 'step', sep: true, name: 'Delete', danger: true, sheet: false, needs: here, run: (a) => mutation('step_delete', { id: a.step.id }),
      about: 'Removes this step. The later steps are worked out again; you can undo it.', words: 'delete step, remove a step, drop this step, get rid of a step, delete the last step' },
  ]);

  // ---- sheets (tabs), the bottom bar, the steps -------------------------------------------------------------------
  define([
    { id: 'sheet.rename', menu: 'tab', name: 'Rename…', run: () => openOpDialog('rename_sheet'), about: 'Gives the sheet another name. Formulas and steps follow it.', words: 'rename sheet, rename tab, sheet name, change the name of the sheet' },
    { id: 'sheet.duplicate', menu: 'tab', name: 'Duplicate…', run: () => openOpDialog('duplicate_sheet'), about: 'Makes a copy of the sheet.', words: 'duplicate sheet, copy sheet, copy tab, clone sheet, make a copy of the sheet' },
    { id: 'sheet.delete', menu: 'tab', name: 'Delete sheet', danger: true, sheet: false, needs: (a) => (a.s ? '' : 'There is no sheet.'), about: 'Removes the sheet. You can undo it.',
      run: async (a) => { const nm = a.sheet || a.s?.name; if (await d.confirmDialog('Delete sheet', `Delete the sheet "${nm}"? You can undo this.`, 'Delete', true)) runOp('delete_sheet', {}, { sheet: nm }); },
      words: 'delete sheet, remove sheet, remove tab, drop sheet, close sheet' },
    { id: 'sheet.new', menu: 'addsheet', name: 'New blank sheet…', sheet: false, run: () => openOpDialog('new_sheet'), about: 'Adds an empty sheet with the rows and columns you say.', words: 'new sheet, blank sheet, add a sheet, new tab, empty sheet, start from scratch, insert sheet, add worksheet' },
    { id: 'sheet.paste', menu: 'addsheet', name: 'Paste as new sheet', sheet: false, sub: 'Ctrl+V on an empty screen', plain: true, run: () => d.pasteAsSheet(), about: 'Turns a table copied from Excel or a web page into a sheet.', words: 'paste as new sheet, paste table, paste from excel, paste data, clipboard to sheet, copy from a web page' },
    { id: 'sheet.add_column', menu: 'sheet', name: 'Add a column (formula)…', sc: 'formula-col', run: (a) => openOpDialog('add_column', { ...(a.opts || {}), said: a.said }),
      about: 'Adds a column. A formula fills the whole column and stays live.', words: 'add column, new column, formula column, calculated column, add a formula, calculate, fill a formula down, new field, derived column, total column, price times quantity' },
    { id: 'find.find', menu: 'sheet', name: 'Find…', sc: 'find', run: () => d.openFind(), about: 'Looks for a word or number in the cells.', words: 'find, search in sheet, look for text, ctrl f, find a value, find text, locate' },
    { id: 'find.goto', menu: 'sheet', name: 'Go to a column or a row…', sc: 'goto-col', run: () => d.goToColumnDialog(), about: 'Jumps to a column by its name or to a row by its number.', words: 'go to, jump to column, find a column, name box, go to row, row number, ctrl g, navigate' },
    { id: 'find.select_all', menu: 'sheet', name: 'Select all', sc: 'select-all', run: () => { d.grid.focus(); d.grid.selectAll?.(); }, about: 'Selects every cell of the sheet.', words: 'select all, select everything, ctrl a, whole sheet' },
    { id: 'view.types', menu: ['view', 'more'], at: { more: 7 }, name: 'Show data types', help: 'show_types', checkbox: true, checked: () => d.typesOn(), run: () => d.toggleTypes(), words: 'show types, data types, column types under headings, what kind of column, dtype, show data type' },
    { id: 'view.rownums', menu: ['view', 'more'], at: { more: 8 }, checkbox: true, checked: () => d.grid.showsPositions(), name: 'Row numbers 1, 2, 3', show: () => d.grid.hasWholeIndex(), about: 'On: the rows are numbered 1, 2, 3 like in a spreadsheet. Off: the row labels the data came with (the pandas index).', help: 'row_numbers', needs: () => (d.grid.hasWholeIndex() ? '' : 'The rows have no whole-number labels.'), run: () => d.toggleRowNumbers(), words: 'row numbers, row labels, pandas index, 1 2 3, index labels, show row numbers, line numbers' },
    { id: 'view.wrap', menu: 'view', name: 'Wrap code lines', checkbox: true, sheet: false, checked: () => d.wrapOn(), run: () => d.toggleWrap(), about: 'Breaks long lines of the code panel at spaces instead of scrolling sideways.', words: 'wrap lines, wrap code, line breaks, long lines, scroll sideways, word wrap' },
    { id: 'steps.back', menu: 'steps', name: 'Move the marker one step back', sc: 'marker-back', sheet: false, run: () => d.notebook.moveMarker(-1), about: 'Shows the sheet as it was one step earlier; later steps wait.', words: 'one step back, earlier step, marker back, look at an earlier version, time travel, history, previous step' },
    { id: 'steps.forward', menu: 'steps', name: 'Move the marker one step forward', sc: 'marker-forward', sheet: false, run: () => d.notebook.moveMarker(1), about: 'Goes one step forward again.', words: 'one step forward, later step, marker forward, next step, redo step' },
    { id: 'steps.end', menu: 'steps', name: 'Go to the end of the steps', sc: 'marker-end', sheet: false, run: () => d.notebook.goto(d.notebook.state?.steps.length ?? 0), about: 'Brings the sheet to its latest state.', words: 'go to the end, latest step, back to now, end of the steps, newest, current state' },
    { id: 'steps.code', menu: 'steps', name: 'Write code in the steps panel', sc: 'grid-code', sheet: false, run: () => d.focusCode(), about: 'Moves to the box where you can write pandas code as a new step.', words: 'write code, type pandas, python box, code box, run code, custom code, df, write a step, console' },
  ]);

  // ---- things that are made fresh: number formats, kinds of chart, formulas, rules ----------------------------------
  const NUMBER_WORDS = {
    number: 'number format, number with decimals, two decimals, thousands separator, comma style, plain number',
    percent: 'percent, percentage, show as percent, per cent, percent format, 0.25 as 25%, ratio as percent',
    currency: 'currency, money, dollars, euro, price format, show as money, accounting, currency symbol',
    scientific: 'scientific, scientific notation, exponent, e notation, very large numbers, very small numbers',
  };
  const QUICK_OF = { number: 'Digit1', currency: 'Digit4', percent: 'Digit5', scientific: 'Digit6' };
  // The settings that wait in the "More options" of a window: found by their names, they open the window with the setting shown and marked.
  // ---- found by search only: what people ask for in their own words (more words are in synonyms.js) ----------------
  define([
    { id: 'view.totals', name: 'Total of a column', sub: 'sum, average and count in the bar at the bottom', plain: true, where: 'Bar at the bottom',
      about: 'Selects the column; the bar at the bottom then shows its sum, average and count.',
      needs: (a) => (a.s && a.s.columns.some((c) => c.kind === 'number') ? '' : 'Needs a number column.'),
      run: (a) => {
        const s = a.s, at = a.cols?.length ? a.cols[0] : d.grid.sel.ac;
        const c = s.columns[at]?.kind === 'number' ? at : s.columns.findIndex((x) => x.kind === 'number');
        d.grid.select(0, c, Math.max(0, s.rows - 1), c); d.grid.focus();
        toast.info(`${s.columns[c].label} is selected. Its sum, average and count are in the bar at the bottom.`, 7000);
      },
      words: 'sum of column, column total, autosum, total of a column, add up, sum a column' },
    { id: 'text.join', name: 'Join text columns…', sub: 'a formula with CONCAT', plain: true, where: 'Add a column: the formula CONCAT',
      about: 'Adds a column that puts the text of two or more columns together, for example first name and last name.',
      run: (a) => {
        const s = a.s, pickc = a.cols?.length > 1 ? a.cols : s.columns.map((c, i) => (c.kind === 'text' || c.kind === 'category' ? i : -1)).filter((i) => i >= 0).slice(0, 2);
        const formula = pickc.length > 1 ? `=CONCAT(${pickc.map((i) => `[${s.columns[i].label}]`).join(', " ", ')})` : '=CONCAT()';
        return openOpDialog('add_column', { formula, said: 'The formula joins the columns with a space between. Change the columns or the space, then press the button.' });
      },
      words: 'concatenate, concat, join text, join columns, merge columns, combine columns, put together' },
    { id: 'session.reopen', name: 'Reopen last session', sheet: false, where: 'Start screen, or the search',
      about: 'Opens the file and the steps you had when you last left.',
      needs: () => (ctx.state?.recoverable ? '' : 'There is no earlier session to reopen, or something is open already.'),
      run: () => mutation('recover', {}),
      words: 'reopen last session, continue where i left off, resume, last session, recover' },
    { id: 'chart.picture', name: 'Export chart picture…', where: 'Chart window: the Picture button',
      about: 'Opens the chart, then the window for the picture: size, resolution (such as 300 dpi), background, PNG, SVG or PDF.',
      run: (a) => d.atEndFirst('Chart', () => d.openChartDialog({ preset: { kind: 'bar', ...kindDefault('bar', a.s), ...(a.opts?.preset || {}) }, picture: true })),
      words: 'export picture, figure for a thesis, 300 dpi, picture of the chart, save chart as picture, png, svg, pdf' },
    ...NOT_HERE.map((n) => ({ id: n.id, info: true, near: n.near, name: n.name, sheet: false, where: 'Not in the app', about: n.text, best: n.best, words: n.words, run: () => toast.info(n.text, 9000) })),
  ]);

  const SETTING_WORDS = {
    into: 'result sheet, output sheet, new sheet, put the result in a new sheet, name of the result sheet, keep the original, do not replace this sheet',
    match_case: 'case sensitive, upper and lower case, capital letters, lowercase, uppercase',
    whole_cell: 'whole cell, exact match, entire cell, match the whole cell only',
    validate: 'expect, check the keys, one to one, many to one, unique keys, validate',
    indicator: 'where each row came from, source column, indicator, which sheet',
    match: 'approximate match, next smaller, next larger, tiers, brackets, vlookup true, not found',
    tolerance: 'tolerance, difference allowed, numbers may differ, rounding, how close',
    as_text: 'compare as text, 1 and "1", text numbers',
    ignore: 'leave out columns, ignore columns, skip columns in the comparison',
    source_column: 'which sheet a row came from, source, origin column',
    var_name: 'names column, variable name, heading column, melt var name',
    value_name: 'values column, value name, number column, melt value name',
    drop: 'leave out columns, drop columns, do not keep',
    seed: 'random seed, same again, reproducible, same rows again',
    shuffle: 'shuffle, mix the rows, random order',
    by: 'separately for each, per group, within each group, group by',
    flag: 'mark empty cells, indicator column, which cells were empty',
    fit_mode: 'learn from, training rows only, leak, fit on train, no leakage',
    fit_col: 'learn from column, training column', fit_value: 'training value, train',
    smoothing: 'smoothing, trust, target encoding', other: 'name for rare ones, other category', drop_first: 'leave out the first category, dummy variable trap',
    name: 'name of the new column', cols: 'which columns, only these columns',
  };
  const SURFACE = [
    { id: 'save.separator', name: 'Separator', where: 'Save data › More options', words: 'delimiter, semicolon, tab, comma separated, csv separator, csv settings', about: 'The character between the cells of a CSV file: comma, semicolon, tab or bar.', run: () => d.atEndFirst('Save', () => d.saveDialog('data', { reveal: 'separator' })) },
    { id: 'save.decimal', name: 'Decimal sign', where: 'Save data › More options', words: 'decimal point, decimal comma, comma as decimal, 1,5, european numbers, csv settings', about: 'Whether a CSV file writes 1.5 or 1,5.', run: () => d.atEndFirst('Save', () => d.saveDialog('data', { reveal: 'decimal' })) },
    { id: 'save.encoding', name: 'Encoding', where: 'Save data › More options', words: 'utf-8, utf-8-sig, cp1252, accents, charset, special characters, excel in europe', about: 'How the letters of a CSV file are stored, so that accents survive.', run: () => d.atEndFirst('Save', () => d.saveDialog('data', { reveal: 'encoding' })) },
    { id: 'save.preset', name: 'Ready-made CSV settings', where: 'Save data › More options', words: 'excel in europe, standard csv, csv preset, csv for excel', about: 'Standard, or the semicolon and decimal comma that Excel in Europe expects.', run: () => d.atEndFirst('Save', () => d.saveDialog('data', { reveal: 'preset' })) },
    { id: 'open.replace', name: 'Replace the current document', where: 'Open › More options', sheet: false, words: 'replace document, instead of adding sheets, start over, replace everything', about: 'Opens the file in place of what is open now, instead of adding its sheets.', run: () => d.openFileDialog({ reveal: 'replace' }) },
    { id: 'excel.summary', name: 'A summary page in the Excel workbook', where: 'Excel workbook › More options', words: 'summary page, front page, overview sheet, table of contents', about: 'Adds a first page to the workbook that lists the sheets and what is in them.', run: () => d.excelDialog({ reveal: 'summary' }) },
    { id: 'excel.split', name: 'Split long sheets in the Excel workbook', where: 'Excel workbook › More options', words: 'too long, over a million rows, 1048576 rows, split sheets, row limit', about: 'A sheet that has more rows than Excel can hold is split into several sheets instead of being refused.', run: () => d.excelDialog({ reveal: 'split' }) },
  ];
  provide(() => SURFACE.map((c) => ({ sheet: true, ...c, common: false, setting: true  })));
  let settingCmds = null;
  provide(() => (settingCmds?.length ? settingCmds : (settingCmds = dialogSettings().map((x) => ({
    id: `setting.${x.op}.${x.key}`, name: `${x.title}: ${x.name}`, settingName: x.name, where: `${x.title} window › More options`, common: false, setting: true,
    needs: ['join', 'lookup', 'stack', 'compare'].includes(x.op) ? second : undefined,
    words: [SETTING_WORDS[x.key] || '', x.title.toLowerCase(), 'setting, option'].filter(Boolean).join(', '),
    about: x.help || `A setting of “${x.title}”. It waits in More options; the search opens the window with it shown.`,
    run: (a) => openOpDialog(x.op, { reveal: x.key, cols: a.cols }),
  })))));

  // The settings of the chart window that are not in sight at first: the quick row's More menu, the Combine and Panels settings and the Labels and style group.
  const CHART_SETTINGS = [
    ['log_y', 'Logarithmic Y axis', 'line', 'log axis, log scale, logarithmic, log y, log scale y, powers of ten, huge differences, exponential growth', 'Draws the up and down axis in powers of ten, so that very small and very large values can be seen together.'],
    ['log_x', 'Logarithmic X axis', 'scatter', 'log x, log axis x, logarithmic x axis, log scale x', 'Draws the sideways axis in powers of ten. Only where X holds numbers.'],
    ['errors', 'Error bars', 'bar', 'error bars, standard error, confidence interval, uncertainty, whiskers, spread', 'Draws a bar for the spread around each value: standard error, deviation, a confidence interval or a column of your own.'],
    ['fit', 'Fit the value axis to most values', 'line', 'fit to most values, zoom the axis, ignore extreme values, outliers in a chart, flat chart because of one value', 'Draws the value axis from the 1st to the 99th percentile, so that a few extreme values do not flatten the rest.'],
    ['agg', 'Combine rows by (sum, average, count...)', 'bar', 'combine rows, add up rows, aggregate, sum or average, group rows, count rows, summarize rows in a chart', 'Chooses how the rows behind each bar or point are combined.'],
    ['panelMode', 'Panels: several small charts', 'line', 'panels, small multiples, facets, one chart for each value, separate charts, trellis', 'Draws one small chart for each value column or each value of a column.'],
    ['rowMode', 'One row across columns', 'line', 'row as a line, row across columns, spectrum, measurement row, plot a row', 'Draws one or more rows of a wide sheet as a line across its columns.'],
    ['legend', 'Legend position', 'line', 'legend, move the legend, hide the legend, key of the chart, legend inside', 'Where the names of the series are written, or none.'],
    ['palette', 'Chart colours', 'bar', 'palette, colours of the chart, colour theme, blues, greys, own colours', 'Chooses the colours of the series.'],
    ['grid', 'Grid lines', 'line', 'grid lines, gridlines, horizontal lines, vertical lines, no grid', 'Which lines run behind the chart.'],
    ['ymin', 'Axis limits: Y from and to', 'line', 'axis limits, y from, y to, y minimum, y maximum, start at zero, axis range, zoom y', 'Where the up and down axis starts and ends.'],
    ['ref_line', 'Reference line', 'line', 'reference line, target line, average line, horizontal line at, threshold line, goal line', 'Draws a line at a number, the mean or the median.'],
    ['x_rotation', 'Turn the X labels', 'bar', 'rotate labels, slanted labels, vertical labels, labels overlap, turn the x labels, upright', 'Turns the labels along the sideways axis.'],
    ['subtitle', 'Chart subtitle', 'line', 'subtitle, second title line, source line, note under the title', 'A smaller line under the title.'],
    ['font_size', 'Chart text size', 'line', 'font size, text size, bigger text, smaller text in a chart', 'The size of the text in the picture.'],
    ['width', 'Chart picture size', 'line', 'chart size, picture size, width and height, inches, bigger chart', 'The width and height of the picture in inches.'],
  ];
  provide(() => CHART_SETTINGS.map(([key, name, kind, words, about]) => ({
    id: 'chart.setting.' + key, name: 'Chart: ' + name, settingName: name, where: 'Chart window › ' + (['log_y', 'log_x', 'errors', 'fit'].includes(key) ? 'More menu under the picture' : ['agg', 'panelMode', 'rowMode'].includes(key) ? 'More options' : 'Labels and style'),
    common: false, setting: true, words, about,
    run: (a) => d.atEndFirst('Chart', () => d.openChartDialog({ preset: { kind, ...kindDefault(kind, a.s) }, reveal: key })),
  })));

  provide(() => RULES.map(([rule, label]) => ({
    id: 'rule.' + rule, where: WHERE_RULE, name: 'Select columns: ' + label.split(':')[0].toLowerCase(), about: label.replace(/^[^:]+: /, 'Selects the columns that are: ').replace(/\.$/, '') + '. They are ticked in the columns table, ready to look at or delete.',
    common: false, fn_family: true, run: () => d.showColumns({ rule }),
    words: { constant: 'constant columns, one value, same in every row, empty columns, useless columns, columns to drop', nearly_constant: 'nearly constant, almost the same, near zero variance, one value almost everywhere, columns to drop',
      mostly_blank: 'mostly blank, mostly empty, columns with many blanks, sparse columns, missing columns', correlated: 'copies of another column, duplicate columns, correlated, same information twice, redundant columns, collinear' }[rule],
  })));
  provide(() => FORMAT_KINDS.map(([kind, label]) => ({
    id: 'format.' + (kind || 'plain'), menu: undefined, where: 'Column menu: Number format', name: kind ? `Show numbers as ${label.toLowerCase()}` : 'Show numbers plain, as they are', common: kind === null,
    about: kind ? `Writes the numbers of the selected columns as ${label.toLowerCase()}. Only how it looks: the data is not changed.` : 'Removes the number format of the selected columns.',
    sc: kind ? 'fmt-number' : undefined, needs: (a) => numberSel(a), fn_family: true,
    words: kind ? NUMBER_WORDS[kind] || label.toLowerCase() : 'plain numbers, remove number format, clear format, reset format, general',
    run: (a) => d.setNumberFormat(a.cols, kind ? QUICK[QUICK_OF[kind]] || { kind } : null),
  })));

  const CHART_WORDS = {
    line: 'line chart, line graph, trend over time, over time, time series, trendline, progress',
    bar: 'bar chart, column chart, bars, compare categories, histogram of categories, vertical bars',
    barh: 'horizontal bar chart, bar chart sideways, ranking, long names, top 10',
    area: 'area chart, filled line, stacked area, area graph, parts adding up',
    scatter: 'scatter plot, scatter chart, xy chart, two numbers against each other, correlation plot, dots, relationship between two columns, regression, trendline',
    hist: 'histogram, distribution, how values are spread, frequency distribution, density, bins, shape of the values, bell curve',
    box: 'box plot, boxplot, box and whisker, spread by group, quartiles, median and outliers',
    pie: 'pie chart, share, parts of a whole, percent of total chart, donut, slices',
    heatmap: 'heatmap, heat map, colour grid, correlation heatmap, matrix of colours',
  };
  provide(() => CHART_KINDS.map(([kind, label]) => ({
    id: 'chart.' + kind, where: WHERE_CHART, name: `Chart: ${label}`, help: 'chart_' + kind, kind, fn_family: true,
    run: (a) => { if (a.said) d.toast.info(a.said, 9000); d.atEndFirst('Chart', () => d.openChartDialog({ preset: { kind, ...kindDefault(kind, a.s), ...(a.opts?.preset || {}) } })); },
    fills: (p, s) => FILL.chart(p, s, kind), words: CHART_WORDS[kind] || label.toLowerCase(),
  })));

  provide(() => (ctx.functions || []).map((f) => ({
    id: 'fx.' + f.name, where: 'Formula in Add column', name: `${f.name}(${f.args || ''})`, about: f.help ? f.help[0].toUpperCase() + f.help.slice(1) : '', fn_family: true, dynamic: true,
    words: [f.name.toLowerCase(), f.name.toLowerCase() + ' formula', 'formula', 'function', f.help || ''].join(', '),
    run: (a) => d.formulaColumn(f, a),
  })));
}

const WHERE_CHART = 'Chart button: choose the kind';
const WHERE_RULE = 'Columns table: Select by rule';

// A start for a chart of a kind, from the columns of the sheet (when no words named any).
function kindDefault(kind, s) {
  const cols = s?.columns || [];
  const num = cols.findIndex((c) => c.kind === 'number');
  const cat = cols.findIndex((c) => c.kind === 'text' || c.kind === 'category');
  const date = cols.findIndex((c) => c.kind === 'date');
  const nums = cols.map((c, i) => (c.kind === 'number' ? i : -1)).filter((i) => i >= 0);
  switch (kind) {
    case 'hist': case 'box': return num >= 0 ? { y: [num] } : {};
    case 'scatter': return nums.length >= 2 ? { x: nums[0], y: [nums[1]] } : {};
    case 'line': case 'area': return date >= 0 && num >= 0 ? { x: date, y: [num] } : num >= 0 ? { y: [num] } : {};
    case 'pie': case 'bar': case 'barh': return cat >= 0 ? { x: cat, y: num >= 0 ? [num] : [], agg: num >= 0 ? 'sum' : 'count' } : {};
    default: return {};
  }
}
