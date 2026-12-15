# Copyright 2026 ffriedolin
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from copy import deepcopy

from lxml import etree

from odoo import Command
from odoo.tests import tagged

from .. import uninstall_hook
from ..models.res_partner import EBINTERFACE_FORMAT
from .common import INVOICE_DATE, EbinterfaceCommon


def set_tax(node, base, rate, category, amount):
    node.find("{*}TaxableAmount").text = base
    percent = node.find("{*}TaxPercent")
    percent.text = rate
    percent.set("TaxCategoryCode", category)
    node.find("{*}TaxAmount").text = amount


def set_totals(tree, gross):
    for tag in ("TotalGrossAmount", "PayableAmount"):
        tree.find("{*}" + tag).text = gross


@tagged("post_install", "-at_install")
class TestEbinterfaceImportCases(EbinterfaceCommon):
    """VAT by rate and category, rounding tolerance, numbers, currencies, export."""

    def _set_receiver_chf_rate(self):
        chf = self.setup_other_currency("CHF")
        self.env["res.currency.rate"].create(
            {
                "name": INVOICE_DATE,
                "currency_id": chf.id,
                "company_id": self.receiver.id,
                "rate": 2.0,
            }
        )

    def test_offsetting_vat_amounts_block_autopost(self):
        tree = self._tree()
        item = tree.find(".//{*}ListLineItem")
        other = deepcopy(item)
        item.addnext(other)
        set_tax(other.find("{*}TaxItem"), "60.00", "10", "AA", "6.00")
        high = tree.find("{*}Tax/{*}TaxItem")
        low = deepcopy(other.find("{*}TaxItem"))
        high.addnext(low)
        set_totals(tree, "138.00")
        self._autopost()
        self.assertEqual(self._bill(tree).state, "posted")

        tree.find("{*}InvoiceNumber").text = "TEST-GRUPPENBETRAEGE"
        high.find("{*}TaxAmount").text = "11.50"
        low.find("{*}TaxAmount").text = "6.50"
        bill = self._bill(tree)
        self.assertEqual((bill.amount_untaxed, bill.amount_tax), (120, 18))
        self.assertEqual(bill.state, "draft")

    def test_zero_rate_category_mismatch_requires_review(self):
        tree = self._tree()
        for tax in tree.findall(".//{*}TaxItem"):
            set_tax(tax, "60.00", "0", "O", "0.00")
        set_totals(tree, "60.00")
        self._autopost()
        self.assertEqual(self._bill(tree).state, "posted")
        tree.find("{*}InvoiceNumber").text = "TEST-NULLGRUPPE"
        percent = tree.find("{*}Tax/{*}TaxItem/{*}TaxPercent")
        percent.set("TaxCategoryCode", "AE")
        bill = self._bill(tree)
        self.assertEqual(bill.amount_total, 60)
        self.assertEqual(bill.state, "draft")

    def test_zero_rate_purchase_tax_requires_unique_candidate(self):
        taxes = self.env["account.tax"].with_company(self.receiver)
        taxes.search(
            [
                *taxes._check_company_domain(self.receiver),
                ("country_id", "=", self.receiver.account_fiscal_country_id.id),
                ("type_tax_use", "=", "purchase"),
                ("amount_type", "=", "percent"),
                ("amount", "=", 0),
            ]
        ).active = False
        template = self.chart.with_company(self.receiver).ref(
            "account_tax_template_purchase_eu_0_code071"
        )
        first = template.copy({"name": "Teststeuer Null A", "active": True})
        second = template.copy({"name": "Teststeuer Null B", "active": False})
        self._autopost()
        for category in ("E", "G"):
            with self.subTest(category=category):
                tree = self._tree()
                for tax in tree.findall(".//{*}TaxItem"):
                    set_tax(tax, "60.00", "0", category, "0.00")
                set_totals(tree, "60.00")
                ref = tree.find("{*}InvoiceNumber")

                second.active = False
                ref.text = f"TEST-NULL-EINDEUTIG-{category}"
                bill = self._bill(tree)
                self.assertEqual(bill.invoice_line_ids.tax_ids, first)
                self.assertEqual(bill.amount_total, 60)
                self.assertEqual(bill.state, "posted")

                second.active = True
                ref.text = f"TEST-NULL-MEHRDEUTIG-{category}"
                bill = self._bill(tree)
                self.assertFalse(bill.invoice_line_ids.tax_ids)
                self.assertEqual(bill.amount_total, 60)
                self.assertEqual(bill.state, "draft")
                notes = " ".join(bill.message_ids.mapped("body"))
                self.assertIn("Multiple 0% purchase taxes", notes)
                self.assertIn(first.name, notes)
                self.assertIn(second.name, notes)

    def test_global_rounding_uses_booked_base(self):
        self.receiver.tax_calculation_rounding_method = "round_globally"
        tree = self._tree()
        item = tree.find(".//{*}ListLineItem")
        item.remove(item.find("{*}ReductionAndSurchargeListLineItemDetails"))
        item.find("{*}Quantity").text = "12.12"
        price = item.find("{*}UnitPrice")
        price.attrib.pop("BaseQuantity")
        price.text = "12.12"
        item.find("{*}LineItemAmount").text = "146.89"
        set_tax(item.find("{*}TaxItem"), "146.89", "20", "S", "29.38")
        item.addnext(deepcopy(item))
        set_tax(tree.find("{*}Tax/{*}TaxItem"), "293.78", "20", "S", "58.76")
        set_totals(tree, "352.54")
        bill = self._bill(tree)
        self.assertEqual((bill.amount_untaxed, bill.amount_total), (293.78, 352.54))

    def test_included_tax_base_cent(self):
        self.env["account.tax"].with_company(self.receiver).search(
            [
                ("company_id", "=", self.receiver.id),
                ("type_tax_use", "=", "purchase"),
                ("amount", "=", 20),
            ]
        ).price_include_override = "tax_included"
        tree = self._tree()
        tree.find("{*}Tax/{*}TaxItem/{*}TaxableAmount").text = "60.01"
        set_totals(tree, "72.01")
        bill = self._bill(tree)
        self.assertTrue(bill.invoice_line_ids.tax_ids.price_include)
        self.assertEqual((bill.amount_untaxed, bill.amount_tax), (60.01, 12.0))

    def test_reverse_charge_lines_survive_ordinary_vat_correction(self):
        rc = self.chart.with_company(self.receiver).ref(
            "account_tax_template_purchase_rev_charge_1a"
        )
        self.assertTrue(rc.has_negative_factor)
        positions = self.env["account.fiscal.position"].with_company(self.receiver)
        position = positions.create(
            {
                "name": "Testzuordnung Bauleistungen",
                "company_id": self.receiver.id,
                "tax_ids": [
                    Command.create(
                        {
                            "tax_src_id": self.receiver.account_purchase_tax_id.id,
                            "tax_dest_id": rc.id,
                        }
                    )
                ],
            }
        )
        self.vendor.with_company(self.receiver).property_account_position_id = position
        tree = self._tree()
        item = tree.find(".//{*}ListLineItem")
        reverse = deepcopy(item)
        item.addnext(reverse)
        set_tax(reverse.find("{*}TaxItem"), "60.00", "0", "AE", "0.00")
        group = tree.find("{*}Tax/{*}TaxItem")
        group.addnext(deepcopy(reverse.find("{*}TaxItem")))
        group.find("{*}TaxAmount").text = "12.01"
        set_totals(tree, "132.01")
        bill = self._bill(tree)
        rc_lines = bill.line_ids.filtered(lambda line: line.tax_line_id == rc)
        self.assertEqual(sorted(rc_lines.mapped("amount_currency")), [-12.0, 12.0])
        self.assertEqual((bill.amount_tax, bill.amount_total), (12.01, 132.01))

    def test_rounding_line_does_not_increase_tax_tolerance(self):
        tree = self._tree()
        set_tax(tree.find("{*}Tax/{*}TaxItem"), "60.01", "20", "S", "12.02")
        set_totals(tree, "72.03")
        self._autopost()
        bill = self._bill(tree)
        self.assertEqual(bill.amount_untaxed, 60.01)
        self.assertEqual(bill.amount_tax, 12.00)
        self.assertEqual(bill.state, "draft")

    def test_one_yen_exceeds_single_xml_line_cent_tolerance(self):
        self.setup_other_currency("JPY", rounding=1)
        tree = self._tree()
        tree.set("InvoiceCurrency", "JPY")
        tree.find("{*}Tax/{*}TaxItem/{*}TaxableAmount").text = "61"
        set_totals(tree, "73")
        bill = self._bill(tree)
        self.assertEqual(bill.currency_id.name, "JPY")
        self.assertEqual(bill.amount_untaxed, 60)
        self.assertEqual(len(bill.invoice_line_ids), 1)

    def test_negative_foreign_invoice_rounding_without_supplier(self):
        self._set_receiver_chf_rate()
        tree = self._tree()
        tree.set("InvoiceCurrency", "CHF")
        tree.find("{*}Biller/{*}VATIdentificationNumber").text = "ATU00000000"
        item = tree.find(".//{*}ListLineItem")
        item.remove(item.find("{*}ReductionAndSurchargeListLineItemDetails"))
        item.find("{*}Quantity").text = "-2"
        item.find("{*}LineItemAmount").text = "-80.00"
        set_tax(item.find("{*}TaxItem"), "-80.00", "20", "S", "-16.00")
        set_tax(tree.find("{*}Tax/{*}TaxItem"), "-80.01", "20", "S", "-16.01")
        set_totals(tree, "-96.02")
        bill = self._bill(tree)
        self.assertFalse(bill.partner_id)
        self.assertEqual((bill.move_type, bill.state), ("in_refund", "draft"))
        self.assertEqual(bill.currency_id.name, "CHF")
        self.assertEqual((bill.amount_tax, bill.amount_residual), (16.01, 96.02))
        tax = bill.line_ids.filtered("tax_line_id")
        self.assertEqual(tax.amount_currency, -16.01)
        self.assertEqual(tax.currency_rate, 2.0)
        self.assertEqual(tax.balance, -8.01)

    def test_canonical_vat_only_match(self):
        tree = self._tree()
        tree.find("{*}Biller/{*}VATIdentificationNumber").text = "ATU-12345675"
        bill = self._bill(tree)
        self.assertEqual(bill.partner_id, self.vendor)

    def test_different_eur_vat_on_chf_bill_requires_review(self):
        self._set_receiver_chf_rate()
        tree = self._tree()
        tree.set("InvoiceCurrency", "CHF")
        self._autopost()
        control = self._bill(tree)
        self.assertEqual(control.company_currency_id.name, "EUR")
        self.assertEqual(abs(control.amount_tax_signed), 6.0)
        self.assertEqual(control.state, "posted")
        tree.find("{*}InvoiceNumber").text = "TEST-FREMDWAEHRUNG"
        tax_item = tree.find("{*}Tax/{*}TaxItem")
        amount = etree.SubElement(
            tax_item,
            etree.QName(etree.QName(tree).namespace, "AccountingCurrencyAmount"),
            Currency="EUR",
        )
        amount.text = "6.28"
        bill = self._bill(tree)
        self.assertEqual(bill.amount_tax, 12)
        self.assertTrue(abs(bill.amount_tax_signed) == 6.28 or bill.state == "draft")

    def test_blank_invoice_number_requires_review(self):
        self._autopost()
        tree = self._tree()
        self.assertEqual(self._bill(tree).state, "posted")
        tree.find("{*}InvoiceNumber").text = " "
        bill = self._bill(tree)
        self.assertFalse(bill.ref)
        self.assertEqual(bill.partner_id, self.vendor)
        self.assertEqual(bill.state, "draft")

    def test_format_change_omits_old_mail_attachment(self):
        invoice = self._invoice()
        self.sender._generate_and_send_invoices(invoice, sending_methods={"manual"})
        attachment = invoice.l10n_at_ebi_xml_id
        self.assertTrue(attachment)
        settings = self.sender._get_default_sending_settings(
            invoice, sending_methods={"email"}, invoice_edi_format=False
        )
        files = self.sender._get_mail_params(invoice, settings)["attachments"]
        self.assertNotIn((attachment.name, attachment.raw), files)

    def test_empty_tax_group_requires_biller_vat(self):
        empty_group = self.group_of_taxes(self.env["account.tax"], type_tax_use="sale")
        invoice = self._invoice([self._line(100, empty_group)])
        invoice.company_id.partner_id.vat = False
        self.assertFalse(empty_group.flatten_taxes_hierarchy())
        self.assertIn(
            "Enter the invoicing company's VAT number.",
            self.builder._check_ebinterface_export(invoice),
        )

    def test_uninstall_clears_format_in_both_companies(self):
        partners = [
            self.customer.with_company(company)
            for company in (self.env.company, self.receiver)
        ]
        for partner in partners:
            partner.invoice_edi_format_store = EBINTERFACE_FORMAT
        self.env.flush_all()
        self.env.invalidate_all()
        self.assertEqual(
            [partner.invoice_edi_format_store for partner in partners],
            [EBINTERFACE_FORMAT, EBINTERFACE_FORMAT],
        )
        uninstall_hook(self.env)
        self.env.invalidate_all()
        for partner in partners:
            self.assertFalse(partner.invoice_edi_format_store)
