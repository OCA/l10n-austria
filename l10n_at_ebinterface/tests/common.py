# Copyright 2026 ffriedolin
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from datetime import date

from lxml import etree

from odoo.tools import file_open

from odoo.addons.account.tests.common import AccountTestInvoicingCommon

from ..models.res_partner import EBINTERFACE_FORMAT

IBAN = "AT611904300234573201"
BILLER_VAT = "ATU12345675"
INVOICE_DATE = date(2025, 1, 8)
MODULE = "l10n_at_ebinterface"


class EbinterfaceCommon(AccountTestInvoicingCommon):
    """Companies, partners and helpers for ebInterface tests."""

    chart_template = "at"

    @classmethod
    @AccountTestInvoicingCommon.setup_country("at")
    def setUpClass(cls):
        super().setUpClass()
        company = cls.company_data["company"]
        receiver_data = cls.setup_other_company(name="Testfirma Wolkenwerk")
        cls.receiver = receiver_data["company"]
        cls.purchase_journal = receiver_data["default_journal_purchase"]
        address = {
            "street": "Fiktivgasse 10",
            "zip": "1000",
            "city": "Testort",
            "country_id": cls.env.ref("base.at").id,
        }
        company.partner_id.write(
            {
                **address,
                "name": "Testfirma Fliederwerk",
                "email": "ausgang@example.invalid",
                "vat": BILLER_VAT,
            }
        )
        cls.customer = (
            cls.env["res.partner"]
            .with_company(company)
            .create(
                {
                    **address,
                    "name": "Testkunde Wolkenwerk",
                    "is_company": True,
                    "email": "kunde@example.invalid",
                    "vat": "ATU23456784",
                    "ref": "TEST-KUNDE",
                    "invoice_edi_format": EBINTERFACE_FORMAT,
                }
            )
        )
        cls.vendor = (
            cls.env["res.partner"]
            .with_company(cls.receiver)
            .create(
                {
                    **address,
                    "name": "Test-Kreditor laut Stammdaten",
                    "is_company": True,
                    "email": "kreditor@example.invalid",
                    "company_id": cls.receiver.id,
                    "vat": BILLER_VAT,
                    "supplier_rank": 1,
                }
            )
        )
        bank = cls.env["res.bank"].create({"name": "Prüfbank", "bic": "TESTATWW"})
        cls.bank = cls.env["res.partner.bank"].create(
            {
                "acc_number": IBAN,
                "acc_holder_name": "Testfirma Fliederwerk",
                "allow_out_payment": True,
                "partner_id": company.partner_id.id,
                "bank_id": bank.id,
            }
        )
        cls.chart = cls.env["account.chart.template"].with_company(company)
        cls.tax_20 = cls.chart.ref("account_tax_template_sales_20_code022")
        cls.builder = cls.env["account.edi.xml.ebinterface"]
        cls.sender = cls.env["account.move.send"]
        with file_open(f"{MODULE}/tests/data/invoice_6p0.xml", "rb") as source:
            cls.xml_60 = source.read()

    def _invoice(self, line_commands=None, **values):
        if values.get("move_type", "out_invoice") == "out_invoice":
            values.setdefault("partner_bank_id", self.bank.id)
        return self._create_invoice(
            invoice_date=INVOICE_DATE,
            post=True,
            partner_id=self.customer,
            ref="TEST-BESTELLUNG",
            invoice_line_ids=line_commands or [self._line(100)],
            **values,
        )

    def _line(self, price_unit, tax=None, **values):
        return self._prepare_invoice_line(
            name="Testleistung",
            price_unit=price_unit,
            tax_ids=self.tax_20 if tax is None else tax,
            **values,
        )

    def _export_tree(self, invoice):
        xml, errors = self.builder._export_invoice(invoice)
        self.assertFalse(errors)
        return self._validate(xml, "6p1")

    def _validate(self, xml, version):
        tree = etree.fromstring(xml)
        with file_open(f"{MODULE}/data/{version}/Invoice.xsd", "rb") as source:
            etree.XMLSchema(etree.parse(source)).assertValid(tree)
        return tree

    def _upload(self, xml, from_alias=False):
        move_model = self.env["account.move"].with_company(self.receiver)
        journal = self.purchase_journal.with_env(move_model.env)
        attachment = move_model.env["ir.attachment"].create(
            {
                "name": "test-ebinterface.xml",
                "raw": xml,
                "mimetype": "application/xml",
            }
        )
        if from_alias:
            bill = move_model.create(
                {"move_type": "in_invoice", "journal_id": journal.id}
            )
            result = bill.with_context(from_alias=True)._check_and_decode_attachment(
                attachment
            )
            self.assertTrue(result)
            return bill
        journal = journal.with_context(default_move_type="in_invoice")
        return journal._create_document_from_attachment(attachment.ids)

    def _assert_totals(self, tree, invoice):
        line_amounts = tree.findall(".//{*}ListLineItem/{*}LineItemAmount")
        taxes = tree.findall("{*}Tax/{*}TaxItem/{*}TaxAmount")
        net = sum(float(node.text) for node in line_amounts)
        tax = sum(float(node.text) for node in taxes)
        self.assertAlmostEqual(net, invoice.amount_untaxed)
        self.assertAlmostEqual(tax, invoice.amount_tax)
        self.assertAlmostEqual(
            float(tree.findtext("{*}TotalGrossAmount")), invoice.amount_total
        )
        self.assertAlmostEqual(
            float(tree.findtext("{*}PayableAmount")), invoice.amount_residual
        )

    def _tree(self):
        return etree.fromstring(self.xml_60)

    def _bill(self, tree):
        data = etree.tostring(tree)
        self._validate(data, "6p0")
        return self._upload(data)

    def _autopost(self):
        self.receiver.autopost_bills = True
        self.vendor.autopost_bills = "always"
