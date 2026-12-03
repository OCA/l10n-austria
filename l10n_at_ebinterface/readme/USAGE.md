**Send:** post the invoice and use **Send & Print**.

**Import:** upload the XML in the vendor bills, drop it on a draft bill or send it to
the email alias of the purchase journal. The chatter lists everything that needs a
check, for example an unknown supplier or different totals. Such bills are not posted
automatically.

If the base or the VAT of a rate differs from the XML by a few cents, a line *Rounding
difference (ebInterface)* is added and the VAT is set to the amount of the XML. Larger
differences are only reported. The payment term of the supplier takes precedence over
the due date of the XML.
