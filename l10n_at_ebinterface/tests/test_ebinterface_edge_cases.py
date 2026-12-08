# Copyright 2026 ffriedolin
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from copy import deepcopy
from decimal import Decimal

from lxml import etree

from odoo import Command
from odoo.tests import tagged
from odoo.tools import file_open

from odoo.addons.account.tests.common import AccountTestInvoicingCommon

from ..models.account_edi_xml_ebinterface import schema_error
from .common import BILLER_VAT, INVOICE_DATE, MODULE


@tagged("post_install", "-at_install")
class TestEbinterfaceEdgeCases(AccountTestInvoicingCommon):
    """Branches, VAT numbers, reverse charge, rounding and automatic posting."""

    chart_template = "at"
    country_code = "AT"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.builder = cls.env["account.edi.xml.ebinterface"].with_context(lang="en_US")
        cls.journal = cls.company_data["default_journal_purchase"]
        cls.company = cls.env.company
        cls.company.vat = "ATU23456784"
        cls.vendor = cls.env["res.partner"].create(
            {
                "name": "Testlieferant Birkenfeld",
                "email": "birkenfeld@example.invalid",
                "country_id": cls.env.ref("base.at").id,
                "vat": BILLER_VAT,
                "supplier_rank": 1,
                "is_company": True,
            }
        )
        with file_open(f"{MODULE}/tests/data/invoice_6p0.xml", "rb") as source:
            cls.xml = source.read()

    def _tree(self, ref):
        tree = etree.fromstring(self.xml)
        tree.find("{*}InvoiceNumber").text = ref
        return tree

    def _draft(self, **values):
        return self.builder.env["account.move"].create(
            {"journal_id": self.journal.id, "move_type": "in_invoice", **values}
        )

    def _decode(self, tree, bill):
        self.assertFalse(schema_error(tree))
        data = {"type": "xml", "xml_tree": tree}
        decoder = bill._get_edi_decoder(data, new=False)
        self.assertTrue(decoder(bill, data, new=False))
        self.assertEqual(bill.ref, tree.findtext("{*}InvoiceNumber"))
        self.assertTrue(bill.invoice_line_ids)

    def test_decode_replaces_manual_draft_line(self):
        bill = self._draft(
            partner_id=self.vendor.id,
            invoice_line_ids=[
                self._prepare_invoice_line(name="Manuelle Testzeile", price_unit=37)
            ],
        )
        self.assertEqual(bill.invoice_line_ids.mapped("name"), ["Manuelle Testzeile"])

        tree = self._tree("PR-ENTWURFSZEILEN")
        self._decode(tree, bill)

        self.assertEqual(
            bill.invoice_line_ids.mapped("name"), [tree.findtext(".//{*}Description")]
        )
        self.assertEqual(
            (bill.amount_untaxed, bill.amount_tax, bill.amount_total), (60, 12, 72)
        )
        self.assertEqual(bill.amount_residual, 72)
        self.assertNotIn("differ", " ".join(bill.message_ids.mapped("body")))
        self.assertFalse(bill.l10n_at_ebi_requires_review)

    def test_rolled_back_import_does_not_block_autopost(self):
        self.company.autopost_bills = True
        self.vendor.autopost_bills = "always"
        bill = self._draft(
            partner_id=self.vendor.id,
            invoice_date=INVOICE_DATE,
            ref="PR-MANUELLER-BELEG",
            invoice_line_ids=[self._prepare_invoice_line(price_unit=37)],
        )
        tree = self._tree("PR-ZURUECKGEROLLT")
        tree.set("ManualProcessing", "true")
        with self.assertRaisesRegex(RuntimeError, "Rollback"), self.env.cr.savepoint():
            self._decode(tree, bill)
            bill._autopost_bill()
            self.assertEqual(bill.state, "draft")
            self.env.flush_all()
            raise RuntimeError("Rollback")

        self.assertEqual(bill.ref, "PR-MANUELLER-BELEG")
        self.assertEqual(bill.invoice_line_ids.price_unit, 37)
        bill._autopost_bill()
        self.assertEqual(bill.state, "posted")

    def test_autopost_after_savepoint_retry(self):
        self.company.autopost_bills = True
        self.vendor.autopost_bills = "always"
        control = self._draft()
        self._decode(self._tree("PR-KONTROLLE"), control)
        control._autopost_bill()
        self.assertEqual(control.state, "posted")

        bill = self._draft()
        tree = self._tree("PR-WIEDERHOLUNG")
        tree.set("ManualProcessing", "true")
        with self.assertRaisesRegex(RuntimeError, "Rollback"), self.env.cr.savepoint():
            self._decode(tree, bill)
            bill._autopost_bill()
            self.assertEqual(bill.state, "draft")
            raise RuntimeError("Rollback")
        self.assertFalse(bill.invoice_line_ids)
        del tree.attrib["ManualProcessing"]
        self._decode(tree, bill)
        self.assertEqual(bill.partner_id, self.vendor)
        self.assertFalse(bill.duplicated_ref_ids)
        bill._autopost_bill()
        self.assertEqual(bill.state, "posted")

    def test_manual_processing_on_scheduled_draft(self):
        self.journal.autocheck_on_post = True
        for ref, manual in (("PR-FREI", False), ("PR-PRUEFEN", True)):
            bill = self._draft(
                auto_post="at_date", date=INVOICE_DATE, invoice_date=INVOICE_DATE
            )
            tree = self._tree(ref)
            if manual:
                tree.set("ManualProcessing", "true")
                flagged = bill
            else:
                control = bill
            self._decode(tree, bill)
            self.assertEqual(bill.partner_id, self.vendor)
            self.assertEqual(bill.amount_total, 72)
        self.builder.env["account.move"]._autopost_draft_entries()
        self.assertEqual(control.state, "posted")
        self.assertEqual(flagged.state, "draft")

    def test_journal_upload_marks_only_the_requested_bill(self):
        self.company.autopost_bills = True
        self.vendor.autopost_bills = "always"
        attachments = self.env["ir.attachment"]
        refs = ("PR-STAPEL-A", "PR-STAPEL-B", "PR-STAPEL-C")
        for ref in refs:
            tree = self._tree(ref)
            if ref == refs[1]:
                tree.set("ManualProcessing", "1")
            attachments |= attachments.create(
                {
                    "name": ref + ".xml",
                    "raw": etree.tostring(tree),
                    "mimetype": "application/xml",
                }
            )
        bills = self.journal.with_context(
            default_move_type="in_invoice"
        )._create_document_from_attachment(attachments.ids)
        self.assertEqual(len(bills), 3)
        self.assertEqual(
            {bill.ref: bill.state for bill in bills},
            {refs[0]: "posted", refs[1]: "draft", refs[2]: "posted"},
        )

    def test_vat_exemption_uses_effective_taxes(self):
        tax = self.env["account.chart.template"].ref(
            "account_tax_template_sales_20_code022"
        )
        tax.tax_scope = False
        group = self.group_of_taxes(tax, type_tax_use="sale")
        self.company.vat = False
        invoice = self._create_invoice(
            partner_id=self.vendor,
            invoice_line_ids=[
                self._prepare_invoice_line(price_unit=100, tax_ids=group)
            ],
        )
        self.assertEqual(invoice.amount_tax, 20)
        errors = self.builder._check_ebinterface_export(invoice)
        self.assertIn("Enter the invoicing company's VAT number.", errors)

    def test_copied_reverse_charge_cannot_be_used_for_acquisition(self):
        tax = self.env["account.chart.template"].ref(
            "account_tax_template_purchase_rev_charge_1a"
        )
        copied = tax.copy({"name": "Teststeuer Bauleistung"})
        self.assertTrue(copied.has_negative_factor)
        self.assertFalse(copied.get_external_id().get(copied.id))
        position = self.env["account.fiscal.position"].create(
            {
                "name": "Testzuordnung Bauleistung",
                "tax_ids": [
                    Command.create(
                        {
                            "tax_src_id": self.company.account_purchase_tax_id.id,
                            "tax_dest_id": copied.id,
                        }
                    )
                ],
            }
        )
        bill = self._draft(fiscal_position_id=position.id)
        self.assertEqual(bill.tax_country_id.code, "AT")
        self.assertFalse(self.builder._get_ebinterface_purchase_tax(bill, 0, "AE"))
        self.assertFalse(self.builder._get_ebinterface_purchase_tax(bill, 0, "K"))
        position.tax_ids.tax_dest_id = tax
        self.assertEqual(self.builder._get_ebinterface_purchase_tax(bill, 0, "AE"), tax)

    def test_supplier_vat_suffix_from_different_country(self):
        # Valid German national number, also the suffix of a valid Belgian VAT.
        self.vendor.with_context(no_vat_validation=True).write(
            {"vat": "123450118", "country_id": self.env.ref("base.de").id}
        )
        self.assertEqual(self.vendor.vat, "123450118")
        tree = self._tree("PR-UID")
        tree.find("{*}Biller/{*}VATIdentificationNumber").text = "BE0123450118"
        tree.find("{*}Biller/{*}Address/{*}Country").set("CountryCode", "BE")
        tree.find("{*}Biller/{*}Address/{*}Country").text = "Belgium"
        tree.find("{*}Biller/{*}Address/{*}Email").text = self.vendor.email
        logs = []
        supplier = self.builder._retrieve_ebinterface_supplier(
            self._draft(), tree, logs
        )
        self.assertFalse(supplier)
        self.assertTrue(logs)

    def test_supplier_with_identically_formatted_vat(self):
        raw = "ATU 12345675"
        # base_vat would normalize a number entered in Odoo, but not imported ones.
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE res_partner SET vat = %s WHERE id = %s", (raw, self.vendor.id)
        )
        self.env.invalidate_all()
        self.assertEqual(self.vendor.vat, raw)
        partners = self.env["res.partner"]
        core_match = partners._retrieve_partner(vat=raw, company=self.company)
        self.assertEqual(core_match, self.vendor)
        tree = self._tree("PR-SCHREIBWEISE")
        tree.find("{*}Biller/{*}VATIdentificationNumber").text = raw
        logs = []
        supplier = self.builder._retrieve_ebinterface_supplier(
            self._draft(), tree, logs
        )
        self.assertEqual(supplier, self.vendor)
        self.assertEqual(logs, [])

    def _branch_invoice(self):
        branch = self.env["res.company"].create(
            {"name": "Testfiliale", "parent_id": self.company.id, "vat": BILLER_VAT}
        )
        user = self.env["res.users"].create(
            {
                "name": "Testbuchhaltung Filiale",
                "login": "filialpruefung@example.invalid",
                "company_id": branch.id,
                "company_ids": [Command.set(branch.ids)],
                "groups_id": [
                    Command.set([self.env.ref("account.group_account_user").id])
                ],
            }
        )
        self.env.invalidate_all()
        moves = (
            self.env["account.move"]
            .with_user(user)
            .with_context(allowed_company_ids=branch.ids)
        )
        return moves.new(
            {
                "company_id": branch.id,
                "move_type": "in_invoice",
                "fiscal_position_id": False,
            }
        )

    def test_branch_user_reads_own_biller_vat(self):
        bill = self._branch_invoice()
        builder = self.builder.with_env(bill.env)
        self.assertEqual(builder._get_ebinterface_supplier_vat(bill), BILLER_VAT)

    def test_branch_user_recognises_own_recipient_vat(self):
        bill = self._branch_invoice()
        tree = self._tree("PR-FILIALE")
        tree.find("{*}InvoiceRecipient/{*}VATIdentificationNumber").text = BILLER_VAT
        logs = []
        self.builder.with_env(bill.env)._check_ebinterface_recipient(bill, tree, logs)
        self.assertEqual(logs, [])

    def test_historical_recipient_registration(self):
        registration = self.env["account.fiscal.position"].create(
            {
                "name": "Frühere Testregistrierung",
                "country_id": self.env.ref("base.de").id,
                "foreign_vat": "DE123450118",
            }
        )
        bill = self._draft()
        tree = self._tree("PR-ALTREGISTRIERUNG")
        recipient = tree.find("{*}InvoiceRecipient/{*}VATIdentificationNumber")
        recipient.text = registration.foreign_vat
        logs = []
        self.builder._check_ebinterface_recipient(bill, tree, logs)
        self.assertEqual(logs, [])
        registration.active = False
        self.builder._check_ebinterface_recipient(bill, tree, logs)
        self.assertFalse(any("another VAT number" in log for log in logs))

    def test_rounded_quantities_do_not_hide_offsetting_line_amounts(self):
        precision = self.env["decimal.precision"].search(
            [("name", "=", "Product Unit of Measure")]
        )
        precision.ensure_one()
        precision.digits = 2
        tree = self._tree("PR-MENGEN")
        first = tree.find(".//{*}ListLineItem")
        first.remove(first.find("{*}ReductionAndSurchargeListLineItemDetails"))
        first.find("{*}UnitPrice").attrib.clear()
        first.find("{*}UnitPrice").text = "100"
        second = deepcopy(first)
        first.addnext(second)
        expected = {}
        for item, name, qty, net, tax in (
            (first, "Testmenge A", "1.004", "100.40", "20.08"),
            (second, "Testmenge B", "0.996", "99.60", "19.92"),
        ):
            item.find("{*}Description").text = name
            item.find("{*}Quantity").text = qty
            item.find("{*}LineItemAmount").text = net
            item.find("{*}TaxItem/{*}TaxableAmount").text = net
            item.find("{*}TaxItem/{*}TaxAmount").text = tax
            expected[name] = float(net)
        tree.find("{*}Tax/{*}TaxItem/{*}TaxableAmount").text = "200.00"
        tree.find("{*}Tax/{*}TaxItem/{*}TaxAmount").text = "40.00"
        for tag in ("TotalGrossAmount", "PayableAmount"):
            tree.find("{*}" + tag).text = "240.00"
        bill = self._draft()
        self._decode(tree, bill)
        self.assertEqual(bill.amount_total, 240)
        actual = {line.name: line.price_subtotal for line in bill.invoice_line_ids}
        self.assertEqual(actual.keys(), expected.keys())
        notes = " ".join(bill.message_ids.mapped("body"))
        for name, amount in expected.items():
            self.assertTrue(
                actual[name] == amount or name in notes,
                (name, actual[name], amount, notes),
            )

    def test_replaced_tax_groups_with_identical_totals(self):
        self.company.autopost_bills = True
        self.vendor.autopost_bills = "always"
        control = self._draft()
        self._decode(self._tree("PR-STEUER-KONTROLLE"), control)
        control._autopost_bill()
        self.assertEqual(control.state, "posted")
        tree = self._tree("PR-STEUERGRUPPEN")
        first = tree.find("{*}Tax/{*}TaxItem")
        second = deepcopy(first)
        first.addnext(second)
        for item, rate, category, tax in (
            (first, "10.00", "AA", "3.00"),
            (second, "30.00", "S", "9.00"),
        ):
            item.find("{*}TaxableAmount").text = "30.00"
            percent = item.find("{*}TaxPercent")
            percent.text = rate
            percent.set("TaxCategoryCode", category)
            item.find("{*}TaxAmount").text = tax
        bill = self._draft()
        self._decode(tree, bill)
        self.assertEqual(bill.amount_tax, 12)
        self.assertEqual(bill.invoice_line_ids.tax_ids.amount, 20)
        self.assertEqual(bill.partner_id, self.vendor)
        bill._autopost_bill()
        self.assertEqual(bill.state, "draft")

    def test_negative_credit_memo_with_included_purchase_tax_and_adjustments(self):
        taxes = self.env["account.tax"].search(
            [
                ("company_id", "=", self.company.id),
                ("type_tax_use", "=", "purchase"),
                ("amount", "=", 20),
                ("amount_type", "=", "percent"),
            ]
        )
        taxes.price_include_override = "tax_included"
        tree = self._tree("PR-GUTSCHRIFT")
        tree.set("DocumentType", "CreditMemo")
        item = tree.find(".//{*}ListLineItem")
        item.find("{*}Quantity").text = "-2"
        adjustments = item.find("{*}ReductionAndSurchargeListLineItemDetails")
        reduction = adjustments.find("{*}ReductionListLineItem")
        reduction.find("{*}BaseAmount").text = "-80.00"
        reduction.find("{*}Amount").text = "-20.00"
        ns = f"{{{etree.QName(tree).namespace}}}"
        surcharge = etree.SubElement(adjustments, ns + "SurchargeListLineItem")
        etree.SubElement(surcharge, ns + "BaseAmount").text = "-60.00"
        etree.SubElement(surcharge, ns + "Amount").text = "-4.00"
        item.find("{*}LineItemAmount").text = "-64.00"
        for tax_item in (item.find("{*}TaxItem"), tree.find("{*}Tax/{*}TaxItem")):
            tax_item.find("{*}TaxableAmount").text = "-64.00"
            tax_item.find("{*}TaxAmount").text = "-12.80"
        for tag in ("TotalGrossAmount", "PayableAmount"):
            tree.find("{*}" + tag).text = "-76.80"
        bill = self._draft()
        self._decode(tree, bill)
        self.assertEqual(bill.move_type, "in_invoice")
        self.assertTrue(bill.invoice_line_ids.tax_ids.price_include)
        self.assertEqual(bill.invoice_line_ids.price_subtotal, 64)
        self.assertEqual(bill.amount_total, 76.8)
        self.assertNotIn("differ", " ".join(bill.message_ids.mapped("body")))

    def test_other_vatable_tax_is_not_a_line_formula_error(self):
        tree = self._tree("PR-ZUSATZSTEUER")
        item = tree.find(".//{*}ListLineItem")
        adjustments = item.find("{*}ReductionAndSurchargeListLineItemDetails")
        ns = f"{{{etree.QName(tree).namespace}}}"
        other = etree.SubElement(adjustments, ns + "OtherVATableTaxListLineItem")
        etree.SubElement(other, ns + "TaxableAmount").text = "60.00"
        etree.SubElement(other, ns + "TaxPercent", TaxCategoryCode="S").text = "10.00"
        etree.SubElement(other, ns + "TaxAmount").text = "6.00"
        etree.SubElement(other, ns + "TaxID").text = "PR-ZUSATZ"
        item.find("{*}LineItemAmount").text = "66.00"
        for tax_item in (item.find("{*}TaxItem"), tree.find("{*}Tax/{*}TaxItem")):
            tax_item.find("{*}TaxableAmount").text = "66.00"
            tax_item.find("{*}TaxAmount").text = "13.20"
        for tag in ("TotalGrossAmount", "PayableAmount"):
            tree.find("{*}" + tag).text = "79.20"
        bill = self._draft()
        self._decode(tree, bill)
        notes = " ".join(bill.message_ids.mapped("body"))
        self.assertIn("Additional taxes", notes)
        self.assertNotIn("differs from quantity and price", notes)

    def test_discount_amount_visible_when_percent_also_given(self):
        tree = self._tree("PR-SKONTO")
        conditions = tree.find("{*}PaymentConditions")
        ns = f"{{{etree.QName(tree).namespace}}}"
        discount = etree.SubElement(conditions, ns + "Discount")
        for tag, value in (
            ("PaymentDate", "2025-01-18"),
            ("Percentage", "2.00"),
            ("Amount", "1.73"),
        ):
            etree.SubElement(discount, ns + tag).text = value
        bill = self._draft()
        self._decode(tree, bill)
        notes = " ".join(bill.message_ids.mapped("body"))
        self.assertIn("2025-01-18", notes)
        self.assertIn("1.73", notes)

    def test_piece_unit_from_ebinterface_appendix(self):
        tree = self._tree("PR-EINHEIT")
        tree.find(".//{*}Quantity").set("Unit", "STK")
        bill = self._draft()
        self._decode(tree, bill)
        unit = bill.invoice_line_ids.product_uom_id
        notes = " ".join(bill.message_ids.mapped("body"))
        self.assertTrue(unit == self.env.ref("uom.product_uom_unit") or "STK" in notes)

    def test_allocated_cent_with_signed_quantity_and_price(self):
        bill = self._draft()
        for qty, gross_price in ((-3, 21.53), (3, -21.53), (-3, -21.53)):
            with self.subTest(quantity=qty, price=gross_price):
                sign = 1 if qty * gross_price > 0 else -1
                subtotal = sign * Decimal("53.39")
                line = self.env["account.move.line"].new(
                    {
                        "move_id": bill.id,
                        "name": "Testposition",
                        "quantity": qty,
                        "price_unit": gross_price,
                    }
                )
                base = {
                    "record": line,
                    "tax_details": {"taxes_data": [{"price_include": True}]},
                }
                item = self.builder._add_ebinterface_line(
                    etree.Element("items"), bill, base, float(subtotal), 21
                )
                quantity = Decimal(item.findtext("{*}Quantity"))
                price = item.find("{*}UnitPrice")
                divisor = Decimal(price.get("BaseQuantity", "1"))
                self.assertGreater(divisor, 0)
                self.assertEqual(quantity * Decimal(price.text) / divisor, subtotal)
                ratios = (quantity / divisor, Decimal(price.text) / divisor)
                self.assertTrue(any(value == round(value, 4) for value in ratios))
