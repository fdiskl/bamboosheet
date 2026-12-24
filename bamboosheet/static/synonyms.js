// What people type to find a command, in one place. commands.js reads this next to the `words` of each command.
//
//   words  more things a person might type: everyday phrases, names from Excel, and the same in German, Spanish, French and Russian.
//          Accents do not matter (hinzufügen = hinzufugen). A word of one letter off still finds it.
//   best   phrases that say clearly what is wanted. Typed as a whole (in this order), they put the command first.
//
// Commands that the app does not have are listed in NOT_HERE: the search answers them in plain words and points at what is near.

export const SYNONYMS = {
  // ---- the totals of a column, and of groups ----
  'view.totals': {
    best: 'sum of column, sum of a column, sum of the column, sum column, column sum, column total, column totals, total of column, total of a column, add up a column, add up the column, autosum, auto sum, sum of, sum up, summe, suma, somme, сумма',
    words: 'sum, total, add up, adding up, totals, column sum, summe, spaltensumme, summe der spalte, suma, suma de la columna, somme, somme de la colonne, сумма, сумма столбца, итого',
  },
  'reshape.group': {
    best: 'average, mean, avg, total per, totals per, sum per, average per, mean per, count per, per group, by group, per region, per category, standard deviation, std dev, stdev, average per group, mean and standard deviation, group by, mittelwert, durchschnitt, standardabweichung, promedio, desviacion estandar, moyenne, ecart type, среднее, стандартное отклонение',
    words: 'total per region, mean and standard deviation per group, standard deviation per group, std per group, sd per group, variance per group, average per group, mean per group, sum per group, mittelwert pro gruppe, summe pro gruppe, gruppieren, nach gruppe, agrupar, suma por grupo, promedio por grupo, grouper, par groupe, moyenne par groupe, группировка, по группам, среднее по группам',
  },
  'reshape.pivot': {
    best: 'pivot, pivot table, pivottable, tabla dinamica, tableau croise dynamique, сводная таблица, pivot tabelle, pivottabelle',
    words: 'pivot, pivot tabelle, pivottabelle, tabla dinamica, tableau croise dynamique, сводная таблица, сводная',
  },
  'reshape.value_counts': {
    words: 'anzahl, zahlen, haufigkeit, contar, cuantos, frecuencia, nombre de, compter, combien, fréquence, количество, сколько, частота',
  },
  'reshape.describe': { words: 'statistik, kennzahlen, estadisticas, resumen estadistico, statistiques, résumé, статистика, описательная статистика' },
  'reshape.lookup': {
    best: 'sverweis, xverweis, buscarv, buscarx, recherchev, recherchex, впр',
    words: 'sverweis, xverweis, buscarv, buscarx, recherchev, recherchex, впр, просмотр, nachschlagen, buscar, rechercher',
  },
  'reshape.join': {
    words: 'zusammenfuhren, tabellen verbinden, verbinden, combinar tablas, unir tablas, fusionner, joindre, объединить таблицы, соединить таблицы',
  },
  'reshape.stack': {
    words: 'untereinander, tabellen anhangen, blätter anhängen, anadir hojas, apilar, ajouter des feuilles, empiler, добавить листы, объединить листы',
  },

  // ---- clean ----
  'clean.drop_missing': {
    best: 'delete blank rows, delete empty rows, remove blank rows, remove empty rows, remove missing, remove missing values, delete missing values, drop missing, drop blank rows, leere zeilen loschen, leere zeilen entfernen, eliminar filas vacias, supprimer les lignes vides, удалить пустые строки',
    words: 'blank rows, empty rows, missing values, leere zeilen, fehlende werte, filas vacias, valores faltantes, lignes vides, valeurs manquantes, пустые строки, пропуски',
  },
  'clean.fill_missing': {
    words: 'leere zellen fullen, fehlende werte ersetzen, rellenar celdas vacias, remplir les cellules vides, заполнить пустые ячейки, пустые ячейки, leere zellen, celdas vacias, cellules vides',
  },
  'clean.drop_duplicates': {
    best: 'doppelte entfernen, duplikate entfernen, doppelte loschen, eliminar duplicados, supprimer les doublons, удалить дубликаты, remove duplicates',
    words: 'doppelte, duplikate, doppelte zeilen, duplicados, doublons, дубликаты, повторы, doppelte werte',
  },
  'clean.change_type': { words: 'datentyp, typ andern, tipo de datos, cambiar tipo, type de données, changer le type, тип данных, изменить тип' },
  'clean.text': { words: 'text bereinigen, leerzeichen entfernen, mayusculas, minusculas, limpiar texto, nettoyer le texte, majuscules, minuscules, очистить текст, пробелы' },
  'clean.replace': {
    best: 'suchen und ersetzen, ersetzen, buscar y reemplazar, reemplazar, rechercher et remplacer, remplacer, найти и заменить, заменить',
    words: 'suchen und ersetzen, ersetzen, buscar y reemplazar, reemplazar, rechercher remplacer, remplacer, найти заменить, заменить',
  },
  'clean.split_column': { words: 'text in spalten, spalte teilen, spalte trennen, texto en columnas, dividir columna, convertir le texte en colonnes, diviser la colonne, текст по столбцам, разделить столбец' },
  'clean.outliers': { words: 'ausreisser, ausreißer, valores atipicos, valeurs aberrantes, выбросы' },

  // ---- prepare ----
  'prep.transform': {
    best: 'normalize, normalise, normalization, normalisation, standardize, standardise, rescale, scale, normalisieren, skalieren, normalizar, normaliser, нормализовать',
    words: 'normalize, normalise, standardise, rescale, scale to 0 and 1, z score, minmax',
  },
  'prep.encode': { words: 'kategorien in zahlen, dummy variablen, codificar categorias, variables ficticias, encodage, variables indicatrices, категории в числа' },
  'prep.sample': { words: 'zufallsstichprobe, stichprobe, muestra aleatoria, echantillon aleatoire, случайная выборка, выборка' },

  // ---- rows and columns ----
  'rows.sort': {
    best: 'sort, sortieren, sortierung, ordenar, trier, сортировка, сортировать, cheapest, most expensive, cheapest products, lowest price, highest price, priciest, order by',
    words: 'cheapest, cheap, most expensive, priciest, lowest first, highest first, top, bottom, best, worst, sortieren, aufsteigend, absteigend, ordenar, ascendente, descendente, trier, croissant, décroissant, сортировка, по возрастанию, по убыванию',
  },
  'rows.filter': {
    best: 'filter, filtern, filtrar, filtrer, фильтр, фильтровать',
    words: 'filtern, nur zeilen, filtrar, solo filas, filtrer, seulement les lignes, фильтр, отфильтровать',
  },
  'sheet.add_column': {
    best: 'add column, add a column, new column, new field, spalte hinzufugen, neue spalte, anadir columna, agregar columna, nueva columna, ajouter une colonne, nouvelle colonne, добавить столбец, новый столбец',
    words: 'add column, add a column, spalte hinzufugen, neue spalte, berechnete spalte, anadir columna, agregar columna, ajouter une colonne, добавить столбец, формула',
  },
  'text.join': {
    best: 'concatenate, concat, join text, join text columns, join columns, combine text, combine columns, merge columns, glue columns, put two columns together, first and last name together, verketten, zusammenfugen, texte verbinden, concatenar, unir texto, concatener, объединить текст, склеить',
    words: 'concatenate, concat, join text, join columns, merge columns, combine columns, put together, verketten, spalten verbinden, concatenar, unir columnas, concatener, joindre des colonnes, склеить столбцы, объединить столбцы',
  },
  'col.insert_left': { words: 'spalte einfugen, insertar columna, inserer une colonne, вставить столбец' },
  'col.rename': { words: 'umbenennen, spalte umbenennen, renombrar, cambiar nombre, renommer, переименовать' },
  'col.delete': {
    best: 'spalte loschen, spalte entfernen, eliminar columna, borrar columna, supprimer la colonne, supprimer colonne, удалить столбец',
    words: 'spalte loschen, spalte entfernen, eliminar columna, borrar columna, supprimer la colonne, удалить столбец',
  },
  'row.delete': { words: 'zeile loschen, zeilen loschen, eliminar fila, borrar fila, supprimer la ligne, удалить строку' },
  'col.highlight': {
    best: 'colour red, color red, colour cells, color cells, colour if, color if, colour red if, color red if, make red, turn red, mark red, mark cells, highlight, markieren, hervorheben, resaltar, surligner, mettre en évidence, выделить, подсветить, bedingte formatierung',
    words: 'colour red if less than, color red if, red if, mark cells that, bedingte formatierung, formato condicional, mise en forme conditionnelle, условное форматирование, zellen farben, colorear celdas, colorer les cellules, выделить цветом',
  },
  'col.number_format': {
    best: 'number format, zahlenformat, formato de numero, format de nombre, числовой формат',
    words: 'zahlenformat, formato de numero, formato de celdas, format de nombre, числовой формат, формат ячеек',
  },
  'col.freeze': { words: 'fixieren, zeile fixieren, fenster fixieren, inmovilizar, immobiliser, закрепить' },

  // ---- file, undo, session ----
  'edit.undo': {
    best: 'undo, i made a mistake, made a mistake, my mistake, mistake, oops, ruckgangig, rückgängig, deshacer, annuler, отменить, отмена',
    words: 'undo, mistake, i made a mistake, oops, wrong, go back, take back, ruckgangig, deshacer, annuler, отменить',
  },
  'edit.redo': { words: 'wiederherstellen, wiederholen, rehacer, rétablir, refaire, повторить' },
  'session.reopen': {
    best: 'reopen last session, reopen the last session, reopen, continue where i left off, continue where i stopped, where i left off, last session, previous session, pick up where i left off, resume, letzte sitzung, weitermachen, sitzung wieder offnen, reabrir, ultima sesion, rouvrir la derniere session, dernière session, продолжить, последний сеанс',
    words: 'reopen last session, continue, resume, left off, last time, yesterday, previous session, recover, recovery, restore, last session, letzte sitzung, ultima sesion, dernière session, последний сеанс, wiederherstellen der sitzung',
  },
  'file.open': { best: 'open, offnen, öffnen, abrir, ouvrir, открыть', words: 'offnen, abrir, ouvrir, открыть, datei offnen, abrir archivo, ouvrir un fichier, открыть файл' },
  'file.save': { best: 'save, speichern, guardar, enregistrer, сохранить', words: 'speichern, guardar, enregistrer, сохранить, datei speichern, guardar archivo' },
  'file.excel': {
    best: 'save as excel, to excel, excel workbook, workbook',
    words: 'print, print out, to print, printing, pdf, page setup, drucken, imprimir, imprimer, печать, печатать',
  },
  'chart.picture': {
    best: 'export picture, export chart picture, figure for thesis, figure for a paper, figure for publication, figure for the thesis, 300 dpi, dpi, high resolution picture, picture of the chart, save chart as picture, save the chart as picture, chart as png, chart as pdf, chart as svg, pdf of the chart, bild exportieren, diagramm speichern, exportar imagen, exporter l image, экспорт рисунка',
    words: 'export picture, figure, figure for thesis, thesis, paper, publication, 300 dpi, 600 dpi, resolution, png, svg, pdf, picture, image, save chart, abbildung, bild exportieren, imagen, image du graphique, картинка, рисунок',
  },
  'find.find': { words: 'suchen, finden, buscar, rechercher, trouver, найти, поиск' },
  'chart.new': { best: 'diagramm, grafik, grafico, gráfico, graphique, диаграмма, график', words: 'diagramm, grafik, grafico, gráfico, graphique, диаграмма, график' },
  'chart.hist': { best: 'histogram, histogramm, histograma, histogramme, гистограмма', words: 'histogramm, histograma, histogramme, гистограмма, verteilung' },
  'chart.box': { words: 'boxplot, kastendiagramm, diagrama de caja, boite a moustaches, ящик с усами' },
  'chart.pie': { words: 'kreisdiagramm, tortendiagramm, grafico circular, grafico de sectores, camembert, secteurs, круговая диаграмма' },
  'chart.line': { words: 'liniendiagramm, grafico de lineas, courbe, graphique en lignes, линейный график' },
  'chart.bar': { words: 'balkendiagramm, saulendiagramm, grafico de barras, graphique en barres, столбчатая диаграмма' },
  'chart.scatter': { words: 'streudiagramm, punktdiagramm, grafico de dispersion, nuage de points, точечная диаграмма' },
  'format.percent': { words: 'prozent, porcentaje, pourcentage, проценты' },
  'fx.IF': { best: 'wenn, si, если', words: 'wenn, si, если, if then, wenn dann' },
  'fx.SUMIFS': { words: 'summewenns, sumar.si.conjunto, somme.si.ens, суммесли' },
  'fx.AVERAGE': { words: 'mittelwert, promedio, moyenne, среднее' },
  'fx.STDEV': { words: 'standardabweichung, desviacion estandar, ecart type, ecart-type, стандартное отклонение' },
};

// Things people ask for that the app does not do. The search says so, plainly, and lists what is near (by command id).
// text: what to tell. near: the commands that come next in the list.
export const NOT_HERE = [
  {
    id: 'none.stats', name: 'Statistical tests are not in the app',
    text: 'There is no t-test, ANOVA or other test of significance here. Near: Summary statistics (mean, spread), Summarize by group (mean and standard deviation per group), Chart: Box plot to compare groups, and Correlation.',
    best: 't test, t-test, ttest, anova, significant difference, significance, significant, p value, p-value, chi square, chi squared, hypothesis test, hypothesis, mann whitney, wilcoxon, confidence interval test, signifikanz, signifikanter unterschied, varianzanalyse, significativo, diferencia significativa, difference significative, значимость, значимое различие, дисперсионный анализ',
    words: 'test, tests, statistic test, significant difference, signifikanz, prueba t, test t, t критерий',
    near: ['reshape.describe', 'reshape.group', 'chart.box', 'reshape.correlation'],
  },
  {
    id: 'none.print', name: 'Printing is not in the app',
    text: 'The app has no print. Save an Excel workbook and print it from Excel, or save a chart as a picture (PNG, SVG or PDF).',
    best: 'print, printing, print out, print this, print the sheet, printer, pdf, as pdf, to pdf, save as pdf, drucken, ausdrucken, imprimir, imprimer, печать, печатать, распечатать',
    words: 'print, printing, printer, pdf, page setup, drucken, imprimir, imprimer, печать',
    near: ['file.excel', 'chart.picture'],
  },
  {
    id: 'none.bold', name: 'Bold and other text styles are not in the app',
    text: 'Cells have no bold, italic or font. What can change how cells look: Number format, Highlight cells, Colour scale.',
    best: 'bold, italic, underline, font, fonts, font size, font colour, font color, text colour, text color, strikethrough, fett, kursiv, negrita, cursiva, gras, italique, жирный, курсив',
    words: 'bold, italic, underline, font, fett, kursiv, negrita, cursiva, gras, жирный, курсив',
    near: ['col.number_format', 'col.highlight', 'col.colour_scale'],
  },
  {
    id: 'none.email', name: 'E-mail is not in the app',
    text: 'The app does not send e-mail or make mailing lists. Near: Remove duplicates (each address once), Filter rows (only the rows you want), Save data (a file to attach).',
    best: 'email, e-mail, emails, e mail, email list, mailing list, send email, send an email, mail merge, newsletter, e-mail liste, correo, correo electronico, courriel, почта, рассылка',
    words: 'email, e-mail, mail, mailing, newsletter, correo, courriel, почта',
    near: ['clean.drop_duplicates', 'rows.filter', 'file.save'],
  },
];
