# Copyright 2026 ffriedolin
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import re
from collections import defaultdict
from decimal import Decimal
from functools import lru_cache
from math import isclose, ulp

from lxml import etree
from stdnum import iban

from odoo import models
from odoo.exceptions import UserError
from odoo.tools import file_open, float_round, html2plaintext

NAMESPACES = {
    f"http://www.ebinterface.at/schema/{version}/": version
    for version in ("6p0", "6p1")
}
NAMESPACE_61 = "http://www.ebinterface.at/schema/6p1/"
INVOICE_TAGS = {f"{{{namespace}}}Invoice" for namespace in NAMESPACES}
NO_VAT_NUMBER = "ATU00000000"


@lru_cache(maxsize=len(NAMESPACES))
def _schema(namespace):
    version = NAMESPACES[namespace]
    with file_open(f"l10n_at_ebinterface/data/{version}/Invoice.xsd", "rb") as source:
        return etree.XMLSchema(etree.parse(source))


def schema_error(tree):
    try:
        _schema(etree.QName(tree).namespace).assertValid(tree)
    except (etree.DocumentInvalid, etree.XMLSchemaValidateError) as error:
        last_error = error.error_log.last_error
        return last_error.message if last_error is not None else str(error)


def normalize_vat(vat):
    vat = re.sub(r"\W", "", vat or "").upper()
    return "" if vat == NO_VAT_NUMBER else vat


def _element(parent, name, value=None, **attributes):
    node = etree.SubElement(parent, f"{{{NAMESPACE_61}}}{name}", **attributes)
    if value is not None:
        node.text = str(value)
    return node


def _decimal(value, digits=2):
    rounded = float_round(value, precision_digits=digits)
    return f"{rounded or 0:.{digits}f}"


class AccountEdiXmlEbinterface(models.AbstractModel):
    _name = "account.edi.xml.ebinterface"
    _inherit = "account.edi.common"
    _description = "ebInterface 6.1 (Austria)"

    def _export_invoice_filename(self, invoice):
        return f"{invoice.name.replace('/', '_')}_ebinterface.xml"

    def _check_ebinterface_export(self, invoice):
        supplier = invoice.company_id.partner_id
        customer = self._get_ebinterface_customer_address(invoice)
        errors = []
        if not self._get_ebinterface_supplier_vat(
            invoice
        ) and not self._is_ebinterface_vat_exempt(invoice):
            errors.append(self.env._("Enter the invoicing company's VAT number."))
        for partner in (supplier, customer):
            if (
                not all(
                    (value or "").strip()
                    for value in (
                        partner.name,
                        partner.street,
                        partner.zip,
                        partner.city,
                    )
                )
                or not partner.country_id.code
            ):
                errors.append(
                    self.env._(
                        "Complete the invoicing address of %(partner)s "
                        "(name, street, postal code, city and country).",
                        partner=partner.display_name,
                    )
                )
        if not (supplier.email or "").strip():
            errors.append(self.env._("Enter the invoicing company's email address."))
        if not invoice.invoice_date or not invoice.name or invoice.name == "/":
            errors.append(self.env._("Set the invoice number and invoice date."))
        lines = invoice.invoice_line_ids.filtered(
            lambda line: line.display_type == "product"
        )
        if not lines:
            errors.append(self.env._("Add at least one invoice line."))
        for line in lines:
            quantity = line.quantity
            rounded = float(_decimal(quantity, 4))
            # Allow the adjacent float produced by binary arithmetic (e.g. 0.1 + 0.2).
            if not isclose(quantity, rounded, rel_tol=0, abs_tol=ulp(rounded)):
                errors.append(
                    self.env._(
                        "The quantity on '%s' has more than four decimal places.",
                        line.name,
                    )
                )
        term = invoice.invoice_payment_term_id
        immediate_discount = (
            term.early_discount and term.early_pay_discount_computation == "mixed"
        )
        if immediate_discount or invoice.line_ids.filtered_domain(
            [("display_type", "=", "epd")]
        ):
            errors.append(
                self.env._(
                    "ebInterface does not support early payment discounts "
                    "with VAT reduction at invoicing."
                )
            )
        if invoice.currency_id.decimal_places > 2:
            errors.append(
                self.env._("ebInterface totals support at most two decimal places.")
            )
        if self._ebinterface_uses_bank_transfer(invoice) and not iban.is_valid(
            invoice.partner_bank_id.sanitized_acc_number or ""
        ):
            errors.append(self.env._("Select a bank account with a valid IBAN."))
        return errors

    def _get_ebinterface_customer_address(self, invoice):
        partner = invoice.partner_id
        if partner.type == "invoice" or partner.street:
            return partner
        return partner.commercial_partner_id

    def _get_ebinterface_supplier_vat(self, invoice):
        # As on the PDF, a foreign registration takes precedence. A branch without its
        # own number uses the one of its closest parent company.
        # Users of the branch may have no access to it.
        companies = invoice.company_id.sudo().parent_ids[::-1]
        vat = invoice.fiscal_position_id.foreign_vat or next(
            (vat for vat in companies.mapped("vat") if (vat or "").strip(" /")), ""
        )
        return vat.strip(" /")

    def _is_ebinterface_vat_exempt(self, invoice):
        customer = invoice.commercial_partner_id
        supplier = invoice.company_id.partner_id
        lines = invoice.invoice_line_ids.filtered(
            lambda line: line.display_type == "product"
        )
        return bool(lines) and all(
            line.tax_ids.flatten_taxes_hierarchy()
            and all(
                not tax.amount
                and self._get_ebinterface_tax_category(
                    customer, supplier, tax, invoice
                )[1]
                == "E"
                for tax in line.tax_ids.flatten_taxes_hierarchy()
            )
            for line in lines
        )

    def _get_ebinterface_supplier_number(self, supplier, customer, invoice=None):
        """Return the number the customer has assigned to the supplier.

        Hook for glue modules, see ``l10n_at_ebinterface_partner_identification``.
        """
        return False

    def _ebinterface_uses_bank_transfer(self, invoice):
        return not invoice.currency_id.is_zero(invoice.amount_residual) and (
            invoice.move_type == "out_invoice" or bool(invoice.partner_bank_id)
        )

    def _export_invoice(self, invoice):
        invoice.ensure_one()
        invoice = invoice.with_company(invoice.company_id).with_context(
            lang=invoice.partner_id.lang or self.env.lang,
        )
        self = self.with_env(invoice.env)
        if errors := self._check_ebinterface_export(invoice):
            return None, errors
        try:
            tree = self._build_ebinterface_invoice(invoice)
        except (UserError, ValueError) as error:
            return None, [str(error)]
        if error := schema_error(tree):
            return None, [self.env._("ebInterface 6.1 XSD validation: %s", error)]
        return etree.tostring(tree, encoding="UTF-8", xml_declaration=True), []

    def _build_ebinterface_invoice(self, invoice):
        is_refund = invoice.move_type == "out_refund"
        supplier = invoice.company_id.partner_id
        customer = invoice.commercial_partner_id
        tree = etree.Element(
            f"{{{NAMESPACE_61}}}Invoice",
            nsmap={None: NAMESPACE_61},
            GeneratingSystem="Odoo",
            DocumentType="CreditMemo" if is_refund else "Invoice",
            InvoiceCurrency=invoice.currency_id.name,
            Language=(invoice.partner_id.lang or self.env.lang or "en")[:2],
        )
        _element(tree, "InvoiceNumber", invoice.name)
        _element(tree, "InvoiceDate", invoice.invoice_date)
        if is_refund and (original := invoice.reversed_entry_id):
            related = _element(tree, "RelatedDocument")
            _element(related, "InvoiceNumber", original.name)
            if original.invoice_date:
                _element(related, "InvoiceDate", original.invoice_date)
            _element(related, "DocumentType", "Invoice")

        delivery = _element(tree, "Delivery")
        _element(delivery, "Date", invoice.delivery_date or invoice.invoice_date)
        biller = self._add_ebinterface_party(
            tree,
            "Biller",
            supplier,
            supplier,
            vat=self._get_ebinterface_supplier_vat(invoice),
        )
        if supplier_number := self._get_ebinterface_supplier_number(
            supplier, customer, invoice
        ):
            _element(biller, "InvoiceRecipientsBillerID", supplier_number)
        recipient = self._add_ebinterface_party(
            tree,
            "InvoiceRecipient",
            customer,
            self._get_ebinterface_customer_address(invoice),
            vat=(customer.vat or "").strip(" /"),
            order_id=invoice.ref,
        )
        if customer.ref:
            _element(recipient, "BillersInvoiceRecipientID", customer.ref)

        self._add_ebinterface_lines_and_totals(tree, invoice, customer, supplier)
        self._add_ebinterface_payment(tree, invoice)
        return tree

    def _add_ebinterface_party(
        self, tree, tag, partner, contact, *, vat, order_id=None
    ):
        party = _element(tree, tag)
        _element(party, "VATIdentificationNumber", vat or NO_VAT_NUMBER)
        if order_id and order_id.strip():
            _element(_element(party, "OrderReference"), "OrderID", order_id.strip())

        address = _element(party, "Address")
        _element(address, "Name", partner.name)
        street = " ".join(filter(None, (contact.street, contact.street2)))
        _element(address, "Street", street)
        _element(address, "Town", contact.city)
        _element(address, "ZIP", contact.zip)
        country = contact.country_id
        _element(address, "Country", country.name, CountryCode=country.code)
        if email := contact.email or partner.email:
            _element(address, "Email", email)
        return party

    def _get_ebinterface_tax_category(self, customer, supplier, tax, invoice):
        if not tax:
            return 0.0, "O", self.env._("Outside the scope of VAT")
        codes = self._get_tax_unece_codes(customer, supplier, tax)
        category = codes["tax_category_code"]
        if tax.has_negative_factor:
            category = "AE"
        elif not tax.amount and invoice.tax_country_id.code == "AT":
            template = tax.get_external_id().get(tax.id, "").partition("_")[2]
            if (
                template.startswith("account_tax_template_sales_rev_charge_")
                or template == "account_tax_template_sales_eu_0_services"
            ):
                category = "AE"
            elif template.startswith("account_tax_template_sales_eu_0_"):
                category = "K"
            elif template.startswith("account_tax_template_sales_non_eu_0_"):
                category = "O" if template.endswith("_services") else "G"
            elif template.startswith("account_tax_template_sales_0_"):
                category = "E"
        elif (
            category == "S"
            and invoice.tax_country_id.code == "AT"
            and tax.amount in (4.9, 7.0, 10.0, 13.0)
        ):
            category = "AA"

        return (
            0.0 if tax.has_negative_factor else tax.amount,
            category,
            self._get_ebinterface_tax_comment(tax, category, codes),
        )

    def _get_ebinterface_tax_comment(self, tax, category, codes):
        if tax.amount and not tax.has_negative_factor:
            return None
        reasons = {
            "AE": self.env._("Reverse charge"),
            "E": self.env._("VAT exemption"),
            "G": self.env._("Export outside the EU"),
            "K": self.env._("Intra-Community supply"),
            "O": self.env._("Outside the scope of VAT"),
        }
        note = html2plaintext(tax.invoice_legal_notes or "").strip()
        return (
            note or reasons.get(category) or codes["tax_exemption_reason"] or tax.name
        )

    def _get_ebinterface_tax_data(self, invoice, base_line, customer, supplier):
        details = base_line["tax_details"]["taxes_data"]
        taxes = self.env["account.tax"].browse(
            list(dict.fromkeys(entry["tax"].id for entry in details))
        )
        name = base_line.get("name") or base_line["record"].display_name
        if len(taxes) > 1 or (taxes and taxes.amount_type != "percent"):
            raise UserError(
                self.env._(
                    "ebInterface requires a single percentage VAT per line. "
                    "Check the taxes on '%s'.",
                    name,
                )
            )
        amount = sum(entry["tax_amount_currency"] for entry in details)
        company_amount = sum(entry["tax_amount"] for entry in details)
        rate, category, comment = self._get_ebinterface_tax_category(
            customer, supplier, taxes, invoice
        )
        if rate < 0 or rate != float(_decimal(rate)):
            raise UserError(
                self.env._(
                    "The VAT rate on '%s' cannot be represented in ebInterface.", name
                )
            )
        if not rate and not invoice.currency_id.is_zero(amount):
            raise UserError(
                self.env._("The line '%(line)s' has VAT at a zero rate.", line=name)
            )
        return (rate, category), amount, company_amount, comment

    def _add_ebinterface_lines_and_totals(self, tree, invoice, customer, supplier):
        currency = invoice.currency_id
        base_lines, _tax_lines = invoice._get_rounded_base_and_tax_lines()
        item_list = _element(_element(tree, "Details"), "ItemList")
        groups = defaultdict(
            lambda: {"base": 0.0, "tax": 0.0, "company_tax": 0.0, "comments": set()}
        )
        for base_line in base_lines:
            if base_line["special_type"] == "cash_rounding":
                continue
            key, amount, company_amount, comment = self._get_ebinterface_tax_data(
                invoice, base_line, customer, supplier
            )
            group = groups[key]
            group["tax"] += amount
            group["company_tax"] += company_amount
            if comment:
                group["comments"].add(comment)
            line = base_line["record"]
            subtotal = invoice.direction_sign * line.amount_currency
            group["base"] += subtotal
            item = self._add_ebinterface_line(
                item_list, invoice, base_line, subtotal, key[0]
            )
            self._add_ebinterface_tax(
                item, invoice, key, subtotal, amount, company_amount, comment
            )
            _element(item, "LineItemAmount", _decimal(subtotal))

        tax_tree = _element(tree, "Tax")
        for key, group in groups.items():
            self._add_ebinterface_tax(
                tax_tree,
                invoice,
                key,
                group["base"],
                group["tax"],
                group["company_tax"],
                "\n".join(sorted(group["comments"])),
            )
        tax_amount = sum(group["tax"] for group in groups.values())
        if currency.compare_amounts(tax_amount, invoice.amount_tax):
            raise UserError(
                self.env._("The ebInterface VAT breakdown differs from the invoice.")
            )

        untaxed = sum(group["base"] for group in groups.values())
        gross = currency.round(untaxed + tax_amount)
        _element(tree, "TotalGrossAmount", _decimal(gross))
        prepaid = currency.round(invoice.amount_total - invoice.amount_residual)
        if prepaid:
            _element(tree, "PrepaidAmount", _decimal(prepaid))
        rounding = currency.round(invoice.amount_total - gross)
        if rounding:
            _element(tree, "RoundingAmount", _decimal(rounding))
        _element(tree, "PayableAmount", _decimal(invoice.amount_residual))

    def _add_ebinterface_line(self, parent, invoice, base_line, subtotal, rate):
        line = base_line["record"]
        item = _element(parent, "ListLineItem")
        _element(item, "Description", line.name or line.product_id.display_name or "")
        unit = self._get_uom_unece_code(line.product_uom_id)
        if unit == "C62" and line.product_uom_id != self.env.ref(
            "uom.product_uom_unit", raise_if_not_found=False
        ):
            # ebInterface accepts free text for units without a UNECE code.
            unit = line.product_uom_id.name or unit
        _element(item, "Quantity", _decimal(line.quantity, 4), Unit=unit)

        # A line can have at most one percentage tax, and its unit price is net.
        included = any(
            tax["price_include"] for tax in base_line["tax_details"]["taxes_data"]
        )
        price = Decimal(str(line.price_unit))
        base_quantity = 1 + Decimal(str(rate)).scaleb(-2) if included else Decimal(1)
        unit_price = price / base_quantity
        currency = invoice.currency_id
        if (
            line.quantity
            and not line.discount
            and currency.compare_amounts(line.quantity * float(unit_price), subtotal)
        ):
            # Global rounding may move a cent to this line.
            price = Decimal(_decimal(subtotal)).copy_abs()
            base_quantity = Decimal(_decimal(line.quantity, 4)).copy_abs()
            if subtotal * line.quantity < 0:
                price = -price
            unit_price = price / base_quantity
        if unit_price == round(unit_price, 4):
            _element(item, "UnitPrice", f"{unit_price:.4f}")
        else:
            # Scale the numerator and denominator together to fit Decimal4Type.
            scale = max(0, -price.normalize().as_tuple().exponent - 4)
            _element(
                item,
                "UnitPrice",
                f"{price.scaleb(scale):.4f}",
                BaseQuantity=f"{base_quantity.scaleb(scale):.4f}",
            )
        if line.discount:
            adjustments = _element(item, "ReductionAndSurchargeListLineItemDetails")
            reduction = _element(adjustments, "ReductionListLineItem")
            base_amount = invoice.currency_id.round(line.quantity * float(unit_price))
            _element(reduction, "BaseAmount", _decimal(base_amount))
            _element(reduction, "Percentage", _decimal(line.discount))
            _element(reduction, "Amount", _decimal(base_amount - subtotal))

        return item

    def _add_ebinterface_tax(
        self, parent, invoice, key, base, amount, company_amount, comment
    ):
        rate, category = key
        tax = _element(parent, "TaxItem")
        _element(tax, "TaxableAmount", _decimal(base))
        _element(tax, "TaxPercent", _decimal(rate), TaxCategoryCode=category)
        _element(tax, "TaxAmount", _decimal(amount))
        if invoice.currency_id.name != "EUR":
            if invoice.company_currency_id.name != "EUR":
                company_amount = invoice.currency_id._convert(
                    amount,
                    self.env.ref("base.EUR"),
                    invoice.company_id,
                    invoice.invoice_date,
                )
            accounting_amount = _decimal(company_amount)
            _element(tax, "AccountingCurrencyAmount", accounting_amount, Currency="EUR")
        if comment:
            _element(tax, "Comment", comment)

    def _add_ebinterface_payment(self, tree, invoice):
        method = _element(tree, "PaymentMethod")
        if self._ebinterface_uses_bank_transfer(invoice):
            bank = invoice.partner_bank_id
            transfer = _element(method, "UniversalBankTransaction")
            beneficiary = _element(transfer, "BeneficiaryAccount")
            if bank.bank_id.bic:
                _element(beneficiary, "BIC", bank.bank_id.bic)
            _element(beneficiary, "IBAN", bank.sanitized_acc_number)
            owner = bank.acc_holder_name or bank.partner_id.name
            _element(beneficiary, "BankAccountOwner", owner)
            if invoice.payment_reference:
                _element(transfer, "PaymentReference", invoice.payment_reference)
        else:
            _element(method, "NoPayment")

        conditions = _element(tree, "PaymentConditions")
        if invoice.invoice_date_due:
            _element(conditions, "DueDate", invoice.invoice_date_due)
        term = invoice.invoice_payment_term_id
        if term.early_discount:
            discount = _element(conditions, "Discount")
            discount_date = term._get_last_discount_date(invoice.invoice_date)
            _element(discount, "PaymentDate", discount_date)
            base = (
                invoice.amount_total
                if term.early_pay_discount_computation == "included"
                else invoice.amount_untaxed
            )
            _element(discount, "BaseAmount", _decimal(base))
            if float(_decimal(term.discount_percentage)):
                _element(discount, "Percentage", _decimal(term.discount_percentage))
            if term_line := invoice.line_ids.filtered("discount_date")[:1]:
                amount = invoice.direction_sign * (
                    term_line.discount_amount_currency - term_line.amount_currency
                )
                _element(discount, "Amount", _decimal(amount))
