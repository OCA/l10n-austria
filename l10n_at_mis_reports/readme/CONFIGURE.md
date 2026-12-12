Install the Austrian chart of accounts and create an MIS report instance for the
desired company and financial year.

Assign exactly one position tag to each profit and loss account. Use either
the corresponding Austrian chart tag or a tag prefixed with `UGB P&L`.
For a finer breakdown, replace the Austrian chart tag with the appropriate
UGB tag. For example, replace `GuV EBIT6I` with `UGB P&L · Salaries` to
show an account separately under wages and salaries. Add any missing
position tags to migrated charts before using the report. The control row
checks for missing position tags. Multiple position tags can cause double
counting and are not flagged.

Check the tags of the Austrian chart before using the report and replace
them where needed. In the Odoo template, the accounts for disposals and
write-ups of financial assets (8140 to 8211) carry `GuV FIN10` or
`GuV FIN11`; replace them with `GuV FIN13` (income) or `GuV FIN14`
(expenses). Account 4860 carries `GuV EBIT1`; replace it with
`UGB P&L · c) Remaining other operating income` unless exchange rate
gains should be shown as revenue. Accounts 8901 and 8990 have no position
tag and show up in the control row until one is assigned.

Use accounts dedicated to the respective reserve movements and assign the
position tags. Book releases as credits and allocations as debits on
these accounts.

Set up a separate equity account for prior-year profit or loss carried
forward and assign `UGB P&L · Profit or loss carried forward`. Its closing
balance should contain only the booked carryforward, after any distribution
of the prior-year result. Keep the current-year result and reserve movements
on separate accounts.

The template uses the standard MIS Builder company selection. A separate
report for a branch posting on accounts belonging to its parent company needs
support for those shared accounts in MIS Builder.
