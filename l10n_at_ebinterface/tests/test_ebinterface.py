# Copyright 2026 ffriedolin
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from copy import deepcopy
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from os import environ
from pathlib import Path
from unittest.mock import patch

from lxml import etree

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import tagged

from ..models.res_partner import EBINTERFACE_FORMAT
from .common import BILLER_VAT, IBAN, INVOICE_DATE, EbinterfaceCommon


@tagged("post_install", "-at_install")
class TestEbinterface(EbinterfaceCommon):
    def test_export_invoice(self):
        invoice = self._invoice(delivery_date=date(2025, 1, 7))
        tree = self._export_tree(invoice)
        self._assert_totals(tree, invoice)
        self.assertEqual(invoice.amount_tax, 20.0)
        self.assertEqual(tree.get("DocumentType"), "Invoice")
        self.assertEqual(tree.findtext("{*}Delivery/{*}Date"), "2025-01-07")
        self.assertNotIn("BaseQuantity", tree.find(".//{*}UnitPrice").attrib)
        biller = tree.find("{*}Biller")
        recipient = tree.find("{*}InvoiceRecipient")
        self.assertIsNone(biller.find("{*}InvoiceRecipientsBillerID"))
        self.assertEqual(
            recipient.findtext("{*}OrderReference/{*}OrderID"), "TEST-BESTELLUNG"
        )
        customer_number = recipient.findtext("{*}BillersInvoiceRecipientID")
        self.assertEqual(customer_number, "TEST-KUNDE")
        transfer = tree.find("{*}PaymentMethod/{*}UniversalBankTransaction")
        self.assertEqual(transfer.findtext("{*}BeneficiaryAccount/{*}IBAN"), IBAN)
        self.assertEqual(transfer.findtext("{*}BeneficiaryAccount/{*}BIC"), "TESTATWW")
        payment_reference = transfer.findtext("{*}PaymentReference")
        self.assertEqual(payment_reference, invoice.payment_reference)
        due_date = tree.findtext("{*}PaymentConditions/{*}DueDate")
        self.assertEqual(due_date, str(invoice.invoice_date_due))

    def test_federal_schema_is_not_bundled(self):
        data_dir = Path(__file__).resolve().parents[1] / "data"
        self.assertFalse((data_dir / "bund" / "ebinterface-6.1-bund.xsd").is_file())

    def test_export_meets_federal_schema(self):
        """e-Rechnung.gv.at requires the order reference and the supplier number."""
        schema_path = Path(environ.get("L10N_AT_EBINTERFACE_BUND_XSD", ""))
        if not schema_path.is_absolute() or not schema_path.is_file():
            self.skipTest(
                "Set L10N_AT_EBINTERFACE_BUND_XSD to the absolute path of an "
                "existing ebInterface 6.1 federal XSD from e-Rechnung.gv.at."
            )
        invoice = self._invoice()
        builder = type(self.builder)
        with patch.object(
            builder, "_get_ebinterface_supplier_number", return_value="TEST-LIEF-1"
        ):
            xml, errors = self.builder._export_invoice(invoice)
        self.assertFalse(errors)
        tree = etree.fromstring(xml)
        etree.XMLSchema(etree.parse(str(schema_path))).assertValid(tree)
        self.assertEqual(
            tree.findtext("{*}Biller/{*}InvoiceRecipientsBillerID"), "TEST-LIEF-1"
        )

    def test_export_mixed_rates_and_discount(self):
        invoice = self._invoice(
            [
                self._line(100, discount=25),
                Command.create({"display_type": "line_note", "name": "Testnotiz"}),
                self._line(40, self.chart.ref("account_tax_template_sales_10_code029")),
                self._line(50, self.chart.ref("account_tax_template_sales_13_code006")),
            ]
        )
        tree = self._export_tree(invoice)
        self._assert_totals(tree, invoice)
        items = tree.findall(".//{*}ListLineItem")
        self.assertEqual(len(items), 3)
        discount = items[0].find(".//{*}ReductionListLineItem")
        self.assertEqual(discount.findtext("{*}Percentage"), "25.00")
        self.assertEqual(discount.findtext("{*}Amount"), "25.00")
        groups = {
            float(item.findtext("{*}TaxPercent")): (
                item.find("{*}TaxPercent").get("TaxCategoryCode"),
                float(item.findtext("{*}TaxAmount")),
            )
            for item in tree.findall("{*}Tax/{*}TaxItem")
        }
        expected = {20.0: ("S", 15.0), 10.0: ("AA", 4.0), 13.0: ("AA", 6.5)}
        self.assertEqual(groups, expected)

    def test_export_global_rounding(self):
        self.env.company.tax_calculation_rounding_method = "round_globally"
        included_tax = self.tax_20.copy(
            {"name": "Test 20% incl.", "price_include_override": "tax_included"}
        )
        invoice = self._invoice([self._line(21.53, included_tax) for _ in range(3)])
        tree = self._export_tree(invoice)
        self._assert_totals(tree, invoice)
        unit_price = tree.find(".//{*}ListLineItem/{*}UnitPrice")
        self.assertEqual(Decimal(unit_price.text), Decimal("21.53"))
        self.assertEqual(Decimal(unit_price.get("BaseQuantity")), Decimal("1.2"))
        self.assertEqual(
            tree.findtext("{*}Tax/{*}TaxItem/{*}TaxableAmount"),
            f"{invoice.amount_untaxed:.2f}",
        )

    def test_round_trip_high_precision_unit_price(self):
        precision = self.env["decimal.precision"].search(
            [("name", "=", "Product Price")]
        )
        precision.digits = 6
        invoice = self._invoice([self._line(0.012345, quantity=20000)])
        tree = self._export_tree(invoice)
        item = tree.find(".//{*}ListLineItem")
        price = item.find("{*}UnitPrice")
        quantity = Decimal(item.findtext("{*}Quantity"))
        subtotal = Decimal(item.findtext("{*}LineItemAmount"))
        self.assertEqual(subtotal, Decimal("246.90"))
        effective_price = Decimal(price.text) / Decimal(price.get("BaseQuantity"))
        self.assertEqual(quantity * effective_price, subtotal)

        bill = self._upload(etree.tostring(tree))
        self.assertEqual(bill.invoice_line_ids.quantity, 20000)
        self.assertAlmostEqual(bill.invoice_line_ids.price_unit, 0.012345, places=6)
        self.assertEqual(bill.amount_untaxed, invoice.amount_untaxed)
        self.assertEqual(bill.amount_tax, invoice.amount_tax)
        self.assertEqual(bill.amount_total, invoice.amount_total)

    def test_quantity_with_binary_rounding_noise_passes_export_check(self):
        invoice = self._invoice([self._line(20, quantity=0.3)])
        line = invoice.invoice_line_ids
        # A normal ORM write rounds the quantity to the configured UoM precision.
        self.env.cache.set(line, line._fields["quantity"], 0.1 + 0.2)
        self.assertFalse(self.builder._check_ebinterface_export(invoice))

    def test_quantity_with_more_than_four_decimals_blocks_sending(self):
        precision = self.env["decimal.precision"].search(
            [("name", "=", "Product Unit of Measure")]
        )
        precision.digits = 6
        invoice = self._invoice([self._line(20, quantity=1.23451)])
        self.assertEqual(invoice.invoice_line_ids.quantity, 1.23451)
        with self.assertRaisesRegex(UserError, "quantity.*more than four"):
            self.sender._generate_and_send_invoices(invoice, sending_methods={"manual"})
        self.assertFalse(invoice.l10n_at_ebi_xml_id)

    def test_export_reduced_seven_and_standard_nineteen_percent(self):
        tax_7 = self.chart.ref("account_tax_template_sales_self_add7_code007")
        tax_19 = self.chart.ref("account_tax_template_sales_19_code037")
        invoice = self._invoice([self._line(100, tax_7), self._line(100, tax_19)])
        tree = self._export_tree(invoice)
        self._assert_totals(tree, invoice)
        groups = {
            Decimal(node.text): node.get("TaxCategoryCode")
            for node in tree.findall("{*}Tax/{*}TaxItem/{*}TaxPercent")
        }
        self.assertEqual(groups, {7: "AA", 19: "S"})

    def test_export_reverse_charge(self):
        tax = self.chart.ref("account_tax_template_sales_rev_charge_0_code021")
        tree = self._export_tree(self._invoice([self._line(100, tax)]))
        for item in tree.findall(".//{*}TaxItem"):
            self.assertEqual(item.find("{*}TaxPercent").get("TaxCategoryCode"), "AE")
            self.assertEqual(item.findtext("{*}TaxAmount"), "0.00")
            self.assertTrue(item.findtext("{*}Comment"))

    def test_export_credit_memo(self):
        original = self._invoice()
        invoice = self._invoice(move_type="out_refund", reversed_entry_id=original.id)
        tree = self._export_tree(invoice)
        self._assert_totals(tree, invoice)
        self.assertEqual(tree.get("DocumentType"), "CreditMemo")
        original_number = tree.findtext("{*}RelatedDocument/{*}InvoiceNumber")
        self.assertEqual(original_number, original.name)

    def test_export_early_payment_discount(self):
        term = self.env["account.payment.term"].create(
            {
                "name": "Fiktiver Skonto",
                "early_discount": True,
                "discount_days": 10,
                "discount_percentage": 2,
                "early_pay_discount_computation": "included",
                "line_ids": [
                    Command.create(
                        {"value": "percent", "value_amount": 100, "nb_days": 30}
                    )
                ],
            }
        )
        invoice = self._invoice(invoice_payment_term_id=term.id)
        tree = self._export_tree(invoice)
        self._assert_totals(tree, invoice)
        discount = tree.find("{*}PaymentConditions/{*}Discount")
        self.assertEqual(discount.findtext("{*}PaymentDate"), "2025-01-18")
        self.assertEqual(discount.findtext("{*}Percentage"), "2.00")
        self.assertEqual(discount.findtext("{*}Amount"), "2.40")

    def test_mixed_early_payment_discount_blocks_sending(self):
        term = self.env["account.payment.term"].create(
            {
                "name": "Fiktiver Skonto mit sofortigem Steuerabzug",
                "early_discount": True,
                "early_pay_discount_computation": "mixed",
            }
        )
        invoice = self._invoice(invoice_payment_term_id=term.id)
        settings = self.sender._get_default_sending_settings(
            invoice, sending_methods={"manual"}
        )
        alerts = self.sender._get_alerts(invoice, {invoice: settings})
        alert = alerts[f"l10n_at_ebi_{invoice.id}"]
        self.assertEqual(alert["level"], "danger")
        self.assertIn("VAT reduction at invoicing", alert["message"])
        with self.assertRaisesRegex(UserError, "VAT reduction at invoicing"):
            self.sender._generate_and_send_invoices(invoice, sending_methods={"manual"})
        self.assertFalse(invoice.l10n_at_ebi_xml_id)

    def test_export_foreign_currency(self):
        chf = self.setup_other_currency("CHF")
        invoice = self._invoice(currency_id=chf.id)
        tree = self._export_tree(invoice)
        self._assert_totals(tree, invoice)
        self.assertEqual(tree.get("InvoiceCurrency"), "CHF")
        eur_vat = tree.find("{*}Tax/{*}TaxItem/{*}AccountingCurrencyAmount")
        self.assertEqual(eur_vat.get("Currency"), "EUR")
        self.assertAlmostEqual(float(eur_vat.text), abs(invoice.amount_tax_signed))

    def test_missing_vat_blocks_sending(self):
        invoice = self._invoice()
        invoice.company_id.partner_id.vat = False
        settings = self.sender._get_default_sending_settings(
            invoice, sending_methods={"manual"}
        )
        alerts = self.sender._get_alerts(invoice, {invoice: settings})
        self.assertEqual(alerts[f"l10n_at_ebi_{invoice.id}"]["level"], "danger")
        self.assertIn("VAT number", alerts[f"l10n_at_ebi_{invoice.id}"]["message"])
        with self.assertRaisesRegex(UserError, "VAT number"):
            self.sender._generate_and_send_invoices(invoice, sending_methods={"manual"})
        self.assertFalse(invoice.l10n_at_ebi_xml_id)

    def test_xsd_error_blocks_sending(self):
        invoice = self._invoice()
        invoice.ref = "X" * 256
        with self.assertRaisesRegex(UserError, "XSD validation"):
            self.sender._generate_and_send_invoices(invoice, sending_methods={"manual"})
        self.assertFalse(invoice.l10n_at_ebi_xml_id)

    def test_round_trip_between_companies(self):
        invoice = self._invoice([self._line(100, quantity=2, discount=25)])
        xml, errors = self.builder._export_invoice(invoice)
        self.assertFalse(errors)
        bill = self._upload(xml)
        self.assertEqual(bill.state, "draft")
        self.assertEqual(bill.partner_id, self.vendor)
        self.assertEqual(bill.company_id, self.receiver)
        self.assertEqual(bill.ref, invoice.name)
        self.assertEqual(bill.invoice_date, invoice.invoice_date)
        self.assertEqual(bill.invoice_date_due, invoice.invoice_date_due)
        self.assertEqual(bill.invoice_line_ids.name, invoice.invoice_line_ids.name)
        self.assertEqual(bill.invoice_line_ids.quantity, 2)
        self.assertEqual(bill.invoice_line_ids.price_unit, 100)
        self.assertEqual(bill.invoice_line_ids.discount, 25)
        self.assertEqual(
            bill.invoice_line_ids.tax_ids, self.receiver.account_purchase_tax_id
        )
        self.assertEqual(bill.amount_tax, invoice.amount_tax)
        self.assertEqual(bill.amount_total, invoice.amount_total)
        self.assertEqual(bill.partner_bank_id.sanitized_acc_number, IBAN)
        self.assertFalse(bill.partner_bank_id.allow_out_payment)

    def test_import_60_from_alias(self):
        self._validate(self.xml_60, "6p0")
        bill = self._upload(self.xml_60, from_alias=True)
        self.assertEqual(bill.partner_id, self.vendor)
        self.assertEqual(bill.ref, "TEST-60-001")
        self.assertEqual(bill.invoice_date_due, date(2025, 2, 7))
        self.assertEqual(bill.currency_id.name, "EUR")
        self.assertEqual(bill.invoice_line_ids.name, "Testwartung")
        self.assertEqual(bill.invoice_line_ids.price_unit, 40)
        self.assertEqual(bill.invoice_line_ids.discount, 25)
        self.assertEqual(bill.invoice_line_ids.tax_ids.type_tax_use, "purchase")
        self.assertEqual(bill.amount_total, 72.0)

    def test_import_credit_memo(self):
        tree = etree.fromstring(self.xml_60)
        tree.set("DocumentType", "CreditMemo")
        bill = self._upload(etree.tostring(tree))
        self.assertEqual(bill.move_type, "in_refund")
        self.assertEqual(bill.amount_total, 72.0)

    def test_import_document_and_line_adjustments(self):
        invoice = self._invoice([self._line(50, quantity=2, discount=10)])
        tree = self._export_tree(invoice)
        namespace = etree.QName(tree).namespace
        item = tree.find(".//{*}ListLineItem")
        adjustments = item.find("{*}ReductionAndSurchargeListLineItemDetails")
        adjustments.find("{*}ReductionListLineItem/{*}Percentage").text = "50"
        adjustments.append(
            etree.fromstring(f"""
                <SurchargeListLineItem xmlns="{namespace}">
                    <BaseAmount>100.00</BaseAmount>
                    <Percentage>5.00</Percentage>
                </SurchargeListLineItem>
            """)
        )
        item.find("{*}LineItemAmount").text = "95.00"
        item.find("{*}TaxItem/{*}TaxableAmount").text = "95.00"
        item.find("{*}TaxItem/{*}TaxAmount").text = "19.00"

        tax = tree.find("{*}Tax")
        tax.addprevious(
            etree.fromstring(f"""
                <ReductionAndSurchargeDetails xmlns="{namespace}">
                    <Reduction>
                        <BaseAmount>95.00</BaseAmount>
                        <Percentage>10.00</Percentage>
                        <Amount>20.00</Amount>
                        <Comment>Testabschlag</Comment>
                        <TaxItem>
                            <TaxableAmount>20.00</TaxableAmount>
                            <TaxPercent TaxCategoryCode="S">20.00</TaxPercent>
                        </TaxItem>
                    </Reduction>
                    <Surcharge>
                        <BaseAmount>100.00</BaseAmount>
                        <Percentage>5.00</Percentage>
                        <Comment>Testaufschlag</Comment>
                        <TaxItem>
                            <TaxableAmount>5.00</TaxableAmount>
                            <TaxPercent TaxCategoryCode="S">20.00</TaxPercent>
                        </TaxItem>
                    </Surcharge>
                    <OtherVATableTax>
                        <TaxableAmount>100.00</TaxableAmount>
                        <TaxPercent TaxCategoryCode="AA">4.00</TaxPercent>
                        <TaxAmount>4.00</TaxAmount>
                        <TaxID>TEST</TaxID>
                    </OtherVATableTax>
                </ReductionAndSurchargeDetails>
            """)
        )
        tax.find("{*}TaxItem/{*}TaxableAmount").text = "80.00"
        tax.find("{*}TaxItem/{*}TaxAmount").text = "16.00"
        tax.append(
            etree.fromstring(f"""
                <TaxItem xmlns="{namespace}">
                    <TaxableAmount>100.00</TaxableAmount>
                    <TaxPercent TaxCategoryCode="AA">4.00</TaxPercent>
                    <TaxAmount>4.00</TaxAmount>
                </TaxItem>
            """)
        )
        tree.find("{*}Details").append(
            etree.fromstring(f"""
                <BelowTheLineItem xmlns="{namespace}">
                    <Description>Testbetrag außerhalb der Steuerbasis</Description>
                    <LineItemAmount>2.00</LineItemAmount>
                </BelowTheLineItem>
            """)
        )
        tree.find("{*}TotalGrossAmount").text = "100.00"
        tree.find("{*}PayableAmount").text = "102.00"
        xml = etree.tostring(tree)
        self._validate(xml, "6p1")
        bill = self._upload(xml)
        subtotals = {line.name: line.price_subtotal for line in bill.invoice_line_ids}
        expected = {"Testleistung": 95, "Testabschlag": -20, "Testaufschlag": 5}
        self.assertEqual(subtotals, expected)
        self.assertEqual(
            bill.invoice_line_ids.tax_ids, self.receiver.account_purchase_tax_id
        )
        self.assertEqual(bill.amount_untaxed, 80)
        self.assertEqual(bill.amount_tax, 16)
        self.assertEqual(bill.amount_total, 96)
        notes = " ".join(bill.message_ids.mapped("body"))
        self.assertIn("Additional taxes subject to VAT", notes)
        self.assertIn("Below-the-line items", notes)

    def test_import_totals_mismatch(self):
        tree = etree.fromstring(self.xml_60)
        tree.find("{*}PayableAmount").text = "71.99"
        bill = self._upload(etree.tostring(tree))
        self.assertEqual(bill.amount_total, 72.0)
        self.assertTrue(
            any("totals differ" in body for body in bill.message_ids.mapped("body"))
        )

    def test_import_invalid_xsd_and_unknown_supplier(self):
        tree = etree.fromstring(self.xml_60)
        tree.attrib.pop("GeneratingSystem")
        tree.find("{*}Biller/{*}VATIdentificationNumber").text = "ATU87654324"
        bill = self._upload(etree.tostring(tree))
        self.assertFalse(bill.partner_id)
        self.assertEqual(bill.amount_total, 72.0)
        notes = " ".join(bill.message_ids.mapped("body"))
        self.assertIn("XSD validation", notes)
        self.assertIn("No supplier was found", notes)

    def test_send_attaches_ebinterface_xml(self):
        invoice = self._invoice()
        settings = self.sender._get_default_sending_settings(
            invoice, sending_methods={"email"}
        )
        self.assertEqual(settings["invoice_edi_format"], EBINTERFACE_FORMAT)
        filename = f"{invoice.name.replace('/', '_')}_ebinterface.xml"
        self.assertTrue(
            any(
                attachment["name"] == filename and attachment["placeholder"]
                for attachment in settings["mail_attachments_widget"]
            )
        )
        files = self.sender._generate_and_send_invoices(
            invoice, sending_methods={"manual"}
        )
        attachment = invoice.l10n_at_ebi_xml_id
        self.assertIn(attachment, files)
        self.assertEqual(attachment.name, filename)
        self._validate(attachment.raw, "6p1")
        mail_files = self.sender._get_mail_params(invoice, settings)["attachments"]
        self.assertIn((filename, attachment.raw), mail_files)
        self.sender._generate_and_send_invoices(invoice, sending_methods={"manual"})
        self.assertEqual(invoice.l10n_at_ebi_xml_id, attachment)

    def test_autopost_prepaid_bill_with_wrong_residual(self):
        self._autopost()
        tree = self._tree()
        gross = tree.find("{*}TotalGrossAmount")
        prepaid = etree.Element(gross.tag.replace("TotalGrossAmount", "PrepaidAmount"))
        prepaid.text = "12.00"
        gross.addnext(prepaid)
        tree.find("{*}PayableAmount").text = "60.00"
        bill = self._bill(tree)
        self.assertEqual(bill.partner_id, self.vendor)
        self.assertTrue(bill.state == "draft" or bill.amount_residual == 60.0)

    def test_manual_processing_prevents_autopost(self):
        self._autopost()
        tree = self._tree()
        tree.set("ManualProcessing", "true")
        bill = self._bill(tree)
        self.assertEqual(bill.partner_id, self.vendor)
        self.assertEqual(bill.state, "draft")

    def test_different_recipient_prevents_autopost(self):
        self._autopost()
        tree = self._tree()
        tree.find("{*}InvoiceRecipient/{*}VATIdentificationNumber").text = "ATU34567894"
        self.receiver.partner_id.vat = "ATU23456784"
        self.assertEqual(self._bill(tree).state, "draft")

    def test_supplier_email_cannot_override_conflicting_vat(self):
        tree = self._tree()
        tree.find("{*}Biller/{*}VATIdentificationNumber").text = "ATU34567894"
        tree.find("{*}Biller/{*}Address/{*}Email").text = self.vendor.email
        bill = self._bill(tree)
        self.assertFalse(bill.partner_id)
        self.assertIn("another VAT number", "".join(bill.message_ids.mapped("body")))

    def test_unknown_document_type_does_not_fill_invoice(self):
        tree = self._tree()
        tree.set("DocumentType", "Testangebot")
        journal = self.purchase_journal
        move = (
            self.env["account.move"]
            .with_company(self.receiver)
            .create(
                {
                    "move_type": "in_invoice",
                    "journal_id": journal.id,
                }
            )
        )
        data = {"type": "xml", "xml_tree": tree}
        decoder = move._get_edi_decoder(data, new=True)
        self.assertTrue(decoder)
        self.assertFalse(decoder(move, data, new=True))
        self.assertFalse(move.invoice_line_ids)

    def test_global_rounding_line_formula(self):
        self.env.company.tax_calculation_rounding_method = "round_globally"
        included = self.tax_20.copy(
            {
                "name": "Teststeuer inklusiv",
                "amount": 21.0,
                "price_include_override": "tax_included",
            }
        )
        invoice = self._invoice([self._line(21.53, included) for _ in range(2)])
        tree = self._export_tree(invoice)
        items = tree.findall(".//{*}ListLineItem")
        self.assertEqual(
            [item.findtext("{*}LineItemAmount") for item in items], ["17.80", "17.79"]
        )
        for item in items:
            price = item.find("{*}UnitPrice")
            amount = (
                Decimal(item.findtext("{*}Quantity"))
                * Decimal(price.text)
                / Decimal(price.get("BaseQuantity", "1"))
            )
            for adjustment in item.findall(".//{*}ReductionListLineItem/{*}Amount"):
                amount -= Decimal(adjustment.text)
            for adjustment in item.findall(".//{*}SurchargeListLineItem/{*}Amount"):
                amount += Decimal(adjustment.text)
            self.assertEqual(
                Decimal(item.findtext("{*}LineItemAmount")),
                amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP),
            )

    def test_foreign_vat_matches_invoice(self):
        position = self.env["account.fiscal.position"].create(
            {
                "name": "Testregistrierung Deutschland",
                "company_id": self.env.company.id,
                "country_id": self.env.ref("base.de").id,
                "foreign_vat": "DE123456788",
            }
        )
        invoice = self._invoice(
            [self._line(100, self.env["account.tax"])],
            fiscal_position_id=position.id,
        )
        tree = self._export_tree(invoice)
        self.assertEqual(
            tree.findtext("{*}Biller/{*}VATIdentificationNumber"), position.foreign_vat
        )

    def test_exempt_biller_without_vat(self):
        exempt = self.chart.ref("account_tax_template_sales_0_code016")
        invoice = self._invoice([self._line(100, exempt)])
        invoice.company_id.partner_id.vat = False
        tree = self._export_tree(invoice)
        self.assertEqual(
            tree.findtext("{*}Biller/{*}VATIdentificationNumber"), "ATU00000000"
        )

    def test_copied_sales_tax_uses_generic_export_category(self):
        original = self.chart.ref("account_tax_template_sales_rev_charge_0_code021")
        copied = original.copy({"name": "Teststeuer Ausgang"})
        invoice = self._invoice([self._line(20, original), self._line(30, copied)])

        tree = self._export_tree(invoice)
        rates = tree.findall(".//{*}ListLineItem/{*}TaxItem/{*}TaxPercent")
        self.assertEqual([rate.get("TaxCategoryCode") for rate in rates], ["AE", "E"])

    def test_tax_template_requirement_is_documented(self):
        addon_dir = Path(__file__).resolve().parents[1]
        for filename in ("readme/CONFIGURE.md", "README.rst"):
            with self.subTest(filename=filename):
                documentation = (addon_dir / filename).read_text(encoding="utf-8")
                text = " ".join(documentation.replace("`", "").split())
                self.assertIn("requires the original l10n_at tax template XML ID", text)

    def test_acquisition_does_not_use_construction_reverse_charge(self):
        chart = self.chart.with_company(self.receiver)
        domestic_rc = chart.ref("account_tax_template_purchase_rev_charge_1a")
        self.assertTrue(domestic_rc.has_negative_factor)
        position = (
            self.env["account.fiscal.position"]
            .with_company(self.receiver)
            .create(
                {
                    "name": "Testzuordnung Bauleistungen",
                    "company_id": self.receiver.id,
                    "tax_ids": [
                        Command.create(
                            {
                                "tax_src_id": self.receiver.account_purchase_tax_id.id,
                                "tax_dest_id": domestic_rc.id,
                            }
                        )
                    ],
                }
            )
        )
        self.vendor.with_company(self.receiver).property_account_position_id = position
        tree = self._tree()
        for item in tree.findall(".//{*}TaxItem"):
            percent = item.find("{*}TaxPercent")
            percent.set("TaxCategoryCode", "K")
            percent.text = "0.00"
            item.find("{*}TaxAmount").text = "0.00"
        for tag in ("TotalGrossAmount", "PayableAmount"):
            tree.find("{*}" + tag).text = "60.00"
        bill = self._bill(tree)
        self.assertEqual(bill.fiscal_position_id, position)
        self.assertFalse(bill.invoice_line_ids.tax_ids)
        self.assertIn("No purchase tax", "".join(bill.message_ids.mapped("body")))

    def test_import_line_amount_differences_do_not_cancel_unnoticed(self):
        tree = self._tree()
        first = tree.find(".//{*}ListLineItem")
        second = deepcopy(first)
        first.addnext(second)
        for item, name, net, tax in (
            (first, "Testposten A", "59.00", "11.80"),
            (second, "Testposten B", "61.00", "12.20"),
        ):
            item.find("{*}Description").text = name
            item.find("{*}LineItemAmount").text = net
            item.find("{*}TaxItem/{*}TaxableAmount").text = net
            item.find("{*}TaxItem/{*}TaxAmount").text = tax
        group = tree.find("{*}Tax/{*}TaxItem")
        group.find("{*}TaxableAmount").text = "120.00"
        group.find("{*}TaxAmount").text = "24.00"
        for tag in ("TotalGrossAmount", "PayableAmount"):
            tree.find("{*}" + tag).text = "144.00"
        bill = self._bill(tree)
        self.assertEqual(bill.amount_total, 144.0)
        by_name = {line.name: line.price_subtotal for line in bill.invoice_line_ids}
        if by_name["Testposten A"] != 59.0 or by_name["Testposten B"] != 61.0:
            notes = " ".join(bill.message_ids.mapped("body"))
            self.assertIn("Testposten A", notes)
            self.assertIn("Testposten B", notes)

    def test_zero_base_quantity_requires_review(self):
        tree = self._tree()
        tree.find(".//{*}UnitPrice").set("BaseQuantity", "0")
        # A silent substitution of 1 would even match all four header amounts.
        tree.find(".//{*}UnitPrice").text = "40.00"
        self._autopost()
        self.assertEqual(self._bill(tree).state, "draft")

    def test_import_unit_of_measure(self):
        tree = self._tree()
        tree.find(".//{*}Quantity").set("Unit", "KGM")
        bill = self._bill(tree)
        self.assertEqual(
            bill.invoice_line_ids.product_uom_id, self.env.ref("uom.product_uom_kgm")
        )

    def test_import_delivery_date(self):
        bill = self._bill(self._tree())
        self.assertEqual(bill.delivery_date, date(2025, 1, 7))

    def test_import_discount_terms_remain_visible(self):
        tree = self._tree()
        due = tree.find("{*}PaymentConditions/{*}DueDate")
        discount = etree.Element(due.tag.replace("DueDate", "Discount"))
        for tag, value in (("PaymentDate", "2025-01-18"), ("Percentage", "2.00")):
            etree.SubElement(discount, due.tag.replace("DueDate", tag)).text = value
        due.addnext(discount)
        bill = self._bill(tree)
        self.assertIn("2025-01-18: 2.00 %", "".join(bill.message_ids.mapped("body")))

    def _rounded_tree(self, base="60.01", tax="12.01", document_type="Invoice"):
        """The supplier rounds its VAT breakdown in another way than Odoo."""
        tree = self._tree()
        tree.set("DocumentType", document_type)
        group = tree.find("{*}Tax/{*}TaxItem")
        group.find("{*}TaxableAmount").text = base
        group.find("{*}TaxAmount").text = tax
        gross = f"{float(base) + float(tax):.2f}"
        for tag in ("TotalGrossAmount", "PayableAmount"):
            tree.find("{*}" + tag).text = gross
        return tree

    def test_import_rounding_difference_matches_xml(self):
        self._autopost()
        for document_type in ("Invoice", "CreditMemo"):
            with self.subTest(document_type=document_type):
                tree = self._rounded_tree(document_type=document_type)
                tree.find("{*}InvoiceNumber").text = f"TEST-RUNDUNG-{document_type}"
                bill = self._bill(tree)
                self.assertEqual(
                    (bill.amount_untaxed, bill.amount_tax, bill.amount_total),
                    (60.01, 12.01, 72.02),
                )
                rounding = bill.invoice_line_ids.filtered(
                    lambda line: line.name == "Rounding difference (ebInterface)"
                )
                self.assertEqual(rounding.price_subtotal, 0.01)
                self.assertEqual(rounding.tax_ids, bill.invoice_line_ids[0].tax_ids)
                notes = " ".join(bill.message_ids.mapped("body"))
                self.assertIn("Rounding difference of", notes)
                self.assertIn("VAT of 20.0% adjusted by", notes)
                self.assertNotIn("totals differ", notes)
                self.assertNotIn("VAT breakdown differs", notes)
                # Notes on rounding need no review.
                self.assertEqual(bill.state, "posted")

    def test_import_rounding_of_tax_only(self):
        bill = self._bill(self._rounded_tree(base="60.00", tax="12.01"))
        self.assertEqual((bill.amount_untaxed, bill.amount_tax), (60.0, 12.01))
        self.assertEqual(len(bill.invoice_line_ids), 1)

    def test_import_large_difference_is_not_rounded(self):
        self._autopost()
        bill = self._bill(self._rounded_tree(base="60.10", tax="12.02"))
        self.assertEqual((bill.amount_untaxed, bill.amount_tax), (60.0, 12.0))
        self.assertEqual(len(bill.invoice_line_ids), 1)
        notes = " ".join(bill.message_ids.mapped("body"))
        self.assertIn("VAT breakdown differs", notes)
        self.assertIn("totals differ", notes)
        self.assertEqual(bill.state, "draft")

    def test_import_keeps_payment_term_of_supplier(self):
        term = self.env.ref("account.account_payment_term_15days")
        self.vendor.with_company(self.receiver).property_supplier_payment_term_id = term
        bill = self._bill(self._tree())
        self.assertEqual(bill.invoice_payment_term_id, term)
        self.assertEqual(bill.invoice_date_due, date(2025, 1, 23))
        self.assertIn("2025-02-07", " ".join(bill.message_ids.mapped("body")))

    def test_custom_weight_unit_is_not_exported_as_piece(self):
        kg = self.env.ref("uom.product_uom_kgm")
        unit = self.env["uom.uom"].create(
            {
                "name": "Testgewicht zu zwei Kilogramm",
                "category_id": kg.category_id.id,
                "uom_type": "bigger",
                "factor_inv": 2.0,
            }
        )
        tree = self._export_tree(
            self._invoice([self._line(50, product_uom_id=unit.id)])
        )
        self.assertEqual(tree.find(".//{*}Quantity").get("Unit"), unit.name)

    def test_domestic_account_without_iban_requires_review(self):
        self._autopost()
        tree = self._tree()
        bank = tree.find(".//{*}BeneficiaryAccount")
        iban = bank.find("{*}IBAN")
        bank.remove(iban)
        number = etree.Element(iban.tag.replace("IBAN", "BankAccountNr"))
        number.text = "1234567"
        bank.find("{*}BIC").addnext(number)
        bill = self._bill(tree)
        self.assertTrue(
            bill.state == "draft"
            or bill.partner_bank_id.sanitized_acc_number == number.text
        )

    def test_unknown_currency_does_not_autopost_in_eur(self):
        self._autopost()
        tree = self._tree()
        tree.set("InvoiceCurrency", "QQQ")
        self.assertFalse(
            self.env["res.currency"]
            .with_context(active_test=False)
            .search([("name", "=", "QQQ")])
        )
        self.assertEqual(self._bill(tree).state, "draft")

    def test_tiny_early_discount_does_not_export_zero_percent(self):
        term = self.env["account.payment.term"].create(
            {
                "name": "Testskonto Bruchteil",
                "early_discount": True,
                "early_pay_discount_computation": "included",
                "discount_days": 10,
                "discount_percentage": 0.004,
                "line_ids": [
                    Command.create(
                        {
                            "value": "percent",
                            "value_amount": 100,
                            "nb_days": 30,
                        }
                    )
                ],
            }
        )
        invoice = self._invoice([self._line(10000)], invoice_payment_term_id=term.id)
        tree = self._export_tree(invoice)
        discount = tree.find("{*}PaymentConditions/{*}Discount")
        self.assertEqual(Decimal(discount.findtext("{*}Amount")), Decimal("0.48"))
        self.assertIsNone(discount.find("{*}Percentage"))

    def test_export_branch_uses_parent_vat(self):
        branch = self.env["res.company"].create(
            {
                "name": "Testfiliale",
                "parent_id": self.env.company.id,
                "country_id": self.env.ref("base.at").id,
                "street": "Testgasse 9",
                "zip": "1000",
                "city": "Testort",
                "email": "filiale@example.invalid",
            }
        )
        self.cr.precommit.run()
        self.assertFalse(branch.vat)
        invoice = (
            self.env["account.move"]
            .with_company(branch)
            .create(
                {
                    "move_type": "out_invoice",
                    "partner_id": self.customer.id,
                    "invoice_date": INVOICE_DATE,
                    "partner_bank_id": self.bank.id,
                    "invoice_line_ids": [self._line(100)],
                }
            )
        )
        invoice.action_post()
        self.assertEqual(invoice.company_id, branch)
        tree = self._export_tree(invoice)
        biller = tree.find("{*}Biller")
        self.assertEqual(biller.findtext("{*}VATIdentificationNumber"), BILLER_VAT)
        branch.vat = "ATU34567894"
        tree = self._export_tree(invoice)
        biller = tree.find("{*}Biller")
        self.assertEqual(biller.findtext("{*}VATIdentificationNumber"), branch.vat)

    def test_export_cash_rounding(self):
        account = self.company_data["default_account_revenue"]
        for strategy, gross, rounding in (
            ("add_invoice_line", "119.99", "0.01"),
            ("biggest_tax", "120.00", None),
        ):
            cash_rounding = self.env["account.cash.rounding"].create(
                {
                    "name": strategy,
                    "rounding": 0.05,
                    "strategy": strategy,
                    "rounding_method": "HALF-UP",
                    "profit_account_id": account.id,
                    "loss_account_id": account.id,
                }
            )
            invoice = self._invoice(
                [self._line(99.99)], invoice_cash_rounding_id=cash_rounding.id
            )
            tree = self._export_tree(invoice)
            self.assertEqual(tree.findtext("{*}TotalGrossAmount"), gross)
            self.assertEqual(tree.findtext("{*}RoundingAmount"), rounding)
            self.assertEqual(tree.findtext("{*}PayableAmount"), "120.00")

    def test_import_price_included_tax(self):
        # Taxes excluded from the price are preferred, so include all candidates.
        self.env["account.tax"].search(
            [
                ("company_id", "=", self.receiver.id),
                ("type_tax_use", "=", "purchase"),
                ("amount", "=", 20),
            ]
        ).price_include_override = "tax_included"
        tree = self._export_tree(self._invoice([self._line(50, quantity=2)]))
        namespace = etree.QName(tree).namespace
        tree.find("{*}Tax").addprevious(
            etree.fromstring(f"""
                <ReductionAndSurchargeDetails xmlns="{namespace}">
                    <Reduction>
                        <BaseAmount>100.00</BaseAmount>
                        <Amount>20.00</Amount>
                        <TaxItem>
                            <TaxableAmount>20.00</TaxableAmount>
                            <TaxPercent TaxCategoryCode="S">20.00</TaxPercent>
                        </TaxItem>
                    </Reduction>
                </ReductionAndSurchargeDetails>
            """)
        )
        tree.find("{*}Tax/{*}TaxItem/{*}TaxableAmount").text = "80.00"
        tree.find("{*}Tax/{*}TaxItem/{*}TaxAmount").text = "16.00"
        tree.find("{*}TotalGrossAmount").text = "96.00"
        tree.find("{*}PayableAmount").text = "96.00"
        bill = self._upload(etree.tostring(tree))
        self.assertTrue(bill.invoice_line_ids.tax_ids.price_include)
        self.assertEqual(bill.amount_untaxed, 80)
        self.assertEqual(bill.amount_tax, 16)
        self.assertNotIn("differ", "".join(bill.message_ids.mapped("body")))

    def test_import_prefers_trusted_bank_account(self):
        trusted = self.env["res.partner.bank"].create(
            {
                "acc_number": "AT483200000012345864",
                "partner_id": self.vendor.id,
                "allow_out_payment": True,
            }
        )
        tree = self._tree()
        account = tree.find(".//{*}BeneficiaryAccount")
        other = deepcopy(account)
        other.find("{*}IBAN").text = trusted.acc_number
        account.addnext(other)
        self.assertEqual(self._bill(tree).partner_bank_id, trusted)
