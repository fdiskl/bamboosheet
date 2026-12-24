# Preparing data for machine learning

BambooSheet gets a table ready for a model. It does not train models. These commands are under **Analyze > More**, and Ctrl+K finds them by name.

## Split first

**Split into train, validation and test** adds a column that says which part each row belongs to. You can split:

- at random, the same way every time;
- keeping the share of each class;
- by group, so that all rows of one patient or customer stay in the same part;
- by time, so that the model is tested on later data than it learned from.

## Then fill, scale and encode

- **Fill empty cells** can use the average or median, for each group separately if you wish, and can mark the cells it filled.
- **Scale or limit values** brings columns to a similar range, takes logarithms, or cuts extreme values.
- **Categories to numbers** turns text into columns of 0 and 1, or into codes, and can join rare values into "Other".

Each has a setting **Learn from**. Choose the training rows. The averages, ranges and categories are then taken from the training part only and used for the other parts, so your test result is not flattered by data the model should not have seen.

## Check

- **What goes with what** shows which columns are related to the one you want to predict. A column that fits almost perfectly is often the answer in disguise.
- The columns table shows what is still empty or still text.

Save the table, or use **Export code** and put the script in front of your training code.
