- Submission through the web service of e-Rechnung.gv.at, electronic signatures.
- ebInterface 5.0, 6.0 export and 7.0, document types other than invoice and credit
  note, SEPA direct debit, attachments inside the XML.
- Order references per line, required by e-Rechnung.gv.at for order numbers with ten
  digits.
- Additional taxes (`OtherVATableTax`, `OtherTax`), `BelowTheLineItem`, prepayments
  and several VAT taxes per line on import. They are reported for a manual check.
- Export of a line with a price below half a cent and a full discount: the line
  formula of the XML can differ by a cent.
