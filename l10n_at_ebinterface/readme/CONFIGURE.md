1. On the customer, select **ebInterface 6.1 (Austria)** as **eInvoice format**. The
   customer's **Reference** is exported as customer number.
2. Complete VAT number, address and email of the company, and a bank account with IBAN.
3. Put the legal wording for exempt and reverse-charge taxes in their **Legal Notes**.

Automatic matching of Austrian reverse-charge and intra-Community acquisition
taxes requires the original `l10n_at` tax template XML ID. If only copied or custom
taxes are configured for these imports, review the bills manually. On export, the
template-specific ebInterface categories for Austrian 0% sales taxes also depend
on these XML IDs.

e-Rechnung.gv.at (Austrian federal government) also requires the order reference in
**Customer Reference** and the supplier number assigned by the authority. The module
does not check these rules; use the test upload of e-Rechnung.gv.at first.
