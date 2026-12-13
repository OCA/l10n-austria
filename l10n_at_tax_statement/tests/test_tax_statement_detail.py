# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from base64 import b64decode
from decimal import Decimal
from unittest.mock import patch

from freezegun import freeze_time
from lxml import etree

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged
from odoo.tools.translate import xml_translate

from .common import FinanzOnlineCase

REPORT = "l10n_at_tax_statement.action_tax_statement_report"


@tagged("post_install", "-at_install")
@freeze_time("2026-11-29")
class TestTaxStatementDetail(FinanzOnlineCase):
    def _draft_rows(self, statement):
        rows = statement._get_u30_data(with_details=True)[1]
        by_document = {(row["code"], row["move_id"]): row for row in rows}
        self.assertEqual(len(by_document), len(rows))
        return by_document

    def _mock_pdf(self, pdf):
        return patch.object(
            type(self.env["ir.actions.report"]),
            "_render_qweb_pdf",
            return_value=(pdf, "pdf"),
        )

    def test_sales_positions_grouped_by_document_and_rate(self):
        sale20 = "sales_20_code022"
        invoice = self._invoice(
            "2026-06-04",
            sale20,
            100,
            extra_lines=[(sale20, 70, "4000"), ("sales_20_katalog022", 30, "4001")],
        )
        mixed = self._invoice(
            "2026-06-05",
            sale20,
            300,
            extra_lines=[("sales_10_code029", 60, "4001")],
        )
        rows = self._draft_rows(self._statement())
        self.assertEqual(
            set(rows), {("KZ022", invoice.id), ("KZ022", mixed.id), ("KZ029", mixed.id)}
        )
        row = rows["KZ022", invoice.id]
        self.assertEqual(row["account_codes"], "4000, 4001")
        self.assertEqual(row["rate"], "20%")
        self.assertEqual((row["base_amount"], row["tax_amount"]), (200, 40))
        self.assertEqual(rows["KZ022", mixed.id]["base_amount"], 300)
        self.assertEqual(rows["KZ029", mixed.id]["base_amount"], 60)
        self.assertEqual(rows["KZ029", mixed.id]["tax_amount"], 6)
        self.assertEqual(rows["KZ029", mixed.id]["rate"], "10%")

    def test_purchase_and_reverse_charge_refunds(self):
        domestic = "purchase_20_code060"
        ref = "SYNTHETIC-BILL-001"
        bill = self._invoice("2026-06-05", domestic, 150, "in_invoice", ref=ref)
        refund = self._invoice("2026-06-06", domestic, 40, "in_refund")
        reverse_charge = "purchase_rev_charge_19_2_25_5"
        rc_bill = self._invoice("2026-06-07", reverse_charge, 150, "in_invoice")
        rc_refund = self._invoice("2026-06-08", reverse_charge, 40, "in_refund")
        rows = self._draft_rows(self._statement())
        self.assertEqual(len(rows), 6)
        self.assertEqual(
            rows["KZ060", bill.id]["label"], f"{self.partner.name} – {ref}"
        )
        for code, document, base, tax in (
            ("KZ060", bill, 150, 30),
            ("KZ060", refund, -40, -8),
            ("KZ057", rc_bill, 150, 30),
            ("KZ057", rc_refund, -40, -8),
            ("KZ066", rc_bill, 150, 30),
            ("KZ066", rc_refund, -40, -8),
        ):
            with self.subTest(code=code, document=document.name):
                row = rows[code, document.id]
                self.assertEqual(row["account_codes"], "5010")
                self.assertEqual(row["base_amount"], base)
                self.assertEqual(row["tax_amount"], tax)

    def test_mixed_month_reconciles_and_keeps_snapshot(self):
        self._invoice("2026-06-02", "sales_20_code022", 300)
        self._invoice("2026-06-03", "sales_10_code029", 50)
        self._invoice("2026-06-04", "sales_non_eu_0_code011", 35)
        self._invoice("2026-06-05", "purchase_20_code060", 240, "in_invoice")
        self._invoice("2026-06-06", "purchase_20_code060", 40, "in_refund")
        self._invoice("2026-06-07", "purchase_rev_charge_19_2_25_5", 150, "in_invoice")
        self._invoice("2026-06-08", "purchase_rev_charge_19_2_25_5", 40, "in_refund")
        self._invoice("2026-06-09", "purchase_eu_20", 75, "in_invoice")
        self._invoice("2026-06-09", "purchase_eu_10", 40, "in_invoice")
        statement = self._statement()
        xml = self._complete_xml(statement)
        report_file = b64decode(statement.detail_file)
        self.assertIn(b"Tax Detail Report", report_file)
        self.assertEqual(statement.detail_filename, "ESN-U30-2026-06.pdf")
        self.assertIn(
            statement.detail_filename, statement.action_download_detail()["url"]
        )
        self.assertEqual(statement.action_print(), statement.action_download_detail())
        snapshot = statement._get_tax_detail_report_data()
        summary = {
            row.get("code", row["label"]): row
            for section in snapshot["form"]["sections"]
            for row in section["rows"]
        }
        self.assertEqual(
            snapshot["settlement"],
            {"due": 106, "credit": -81, "declared": 25, "booked": 25, "difference": 0},
        )
        self.assertEqual(summary["Total"]["base"], 385)
        self.assertEqual(
            summary["Total taxable supplies, services and own consumption"]["base"],
            350,
        )
        self.assertEqual(
            summary["Total taxable intra-Community acquisitions"]["base"], 115
        )
        self.assertEqual(summary["Total deductible input VAT"]["tax"], 81)
        self.assertEqual(summary["022"]["tax"], 60)
        self.assertEqual(snapshot["form"]["payable"], 25)
        totals = {section["code"]: section["total"] for section in snapshot["sections"]}
        self.assertFalse({"KZ000", "KZ070"} & totals.keys())
        self.assertFalse({"KZ000", "KZ070"} & set(statement.detail_ids.mapped("code")))
        tax_codes = {"KZ057", "KZ060", "KZ065", "KZ066"}
        for line in statement.line_ids:
            amount = Decimal(xml.findtext(f".//{line.code}"))
            column = "tax" if line.code in tax_codes else "base"
            if amount or line.code == "KZ000":
                self.assertEqual(summary[line.code[2:]][column], amount)
            else:
                self.assertNotIn(line.code[2:], summary)
            self.assertEqual(Decimal(str(line.amount)), amount)
            if line.code in totals:
                self.assertEqual(totals[line.code][f"{column}_amount"], amount)
        self.assertEqual(totals["KZ072"]["tax_amount"], 15)
        self.assertEqual(totals["KZ073"]["tax_amount"], 4)
        control = statement.settlement_snapshot["tax_control"]
        for code, tax in (
            ("3500", -60),
            ("3501", -5),
            ("3510", -22),
            ("3511", -15),
            ("3512", -4),
            ("2500", 40),
            ("2510", 22),
            ("2511", 15),
            ("2512", 4),
        ):
            account = control[str(self._account(code).id)]
            self.assertEqual(Decimal(account["booked"]), tax)
            self.assertEqual(Decimal(account["expected"]), tax)
            self.assertEqual(Decimal(account["difference"]), 0)
        rows = statement.detail_ids
        self._invoice("2026-06-10", "sales_20_code022", 25)
        self.assertEqual(statement.detail_ids, rows)
        self.assertEqual(statement._get_tax_detail_report_data(), snapshot)
        self.assertEqual(b64decode(statement.detail_file), report_file)
        statement.action_reopen()
        self.assertFalse(rows.exists())
        self.assertFalse(statement.detail_ids)
        self.assertFalse(statement.detail_file)
        self.assertFalse(statement.detail_filename)
        self.assertEqual(statement.state, "draft")

    def test_draft_preview_renders_live(self):
        invoice = self._invoice("2026-06-05", "sales_20_code022", 115)
        statement = self._statement()
        self.assertEqual(statement.action_print()["report_type"], "qweb-pdf")
        report = self.env["ir.actions.report"]
        html, _format = report._render_qweb_html(REPORT, statement.ids)
        self.assertIn(b"Tax Detail Report", html)
        self.assertIn(invoice.name.encode(), html)
        self.assertIn("KZ 022 – Standard rate 20%".encode(), html)
        self.assertIn(b"VAT Payable", html)
        self.assertIn(b"Booked VAT", html)
        self.assertIn(b"VAT Difference", html)
        root = etree.HTML(html)
        columns = root.xpath("//table[@class='esn-documents']/thead/tr/th/text()")
        self.assertEqual(
            columns,
            ["Document", "Date", "Accounts", "Description", "Tax Base", "VAT", "Diff."],
        )
        self.assertEqual(
            root.xpath("//table[@class='esn-summary']/thead/tr/th/text()"),
            ["Tax Code", "Description", "Tax Base", "VAT"],
        )
        summary = root.xpath("//table[@class='esn-summary']")[0]
        self.assertEqual(
            summary.xpath("tbody/tr[count(td)=4]/td[1]/text()"), ["000", "022"]
        )
        self.assertEqual(
            summary.xpath("tbody/tr[@class='esn-heading']/td/text()"),
            ["Supplies, services and own consumption"],
        )
        self.assertEqual(
            summary.xpath("tbody/tr/td[@class='fst-italic']/text()"),
            ["Of which taxable at"],
        )
        subtotals = summary.xpath("tbody/tr[td[1][@colspan='2']]")
        self.assertEqual(
            [[cell.xpath("normalize-space(.)") for cell in row] for row in subtotals],
            [
                ["Total", "115.00", ""],
                ["Total taxable supplies, services and own consumption", "115.00", ""],
            ],
        )
        tables = root.xpath("//div[@class='page esn']/table/@class")
        self.assertEqual(tables[:3], ["esn-overview", "esn-summary", "esn-control"])
        self.assertNotIn("€", "".join(root.xpath("//td[@class='esn-amount']//text()")))
        self.assertFalse(statement.detail_ids)
        self.assertFalse(statement.detail_file)

    def test_control_marks_ambiguous_rate_allocation(self):
        tax_code = "sales_20_code022"
        self._invoice("2026-06-04", tax_code, 100)
        invoice = self._invoice("2026-06-05", tax_code, 50, post=False)
        tax = invoice.invoice_line_ids.tax_ids.copy({"name": "Synthetic VAT account"})
        other_account = self._account("3505")
        tax.repartition_line_ids = [
            Command.update(line.id, {"account_id": other_account.id})
            for line in tax.repartition_line_ids
            if line.repartition_type == "tax"
        ]
        invoice.invoice_line_ids.tax_ids = tax
        invoice.action_post()
        statement = self._statement()
        report = statement._get_tax_detail_report_data()
        control = report["tax_control"]
        self.assertEqual([Decimal(row["booked"]) for row in control], [-20, -10])
        self.assertEqual([row["expected"] for row in control], [None, None])
        self.assertEqual([row["difference"] for row in control], [None, None])
        self.assertEqual(report["settlement"]["declared"], 30)
        self.assertEqual(report["settlement"]["difference"], 0)
        html = self.env["ir.actions.report"]._render_qweb_html(REPORT, statement.ids)[0]
        self.assertEqual(html.count(b"Unassignable"), 2)

    def test_legacy_snapshot_without_control(self):
        self._invoice("2026-06-05", "sales_20_code022", 100)
        statement = self._statement()
        for accounts in ({str(self._account("3500").id): "-20.00"}, None):
            with self.subTest(accounts=accounts):
                legacy = {"declared": "20.00"}
                if accounts is not None:
                    legacy["tax_accounts"] = accounts
                with patch.object(
                    type(statement), "_build_settlement_snapshot", return_value=legacy
                ):
                    statement.action_complete()
                report = statement._get_tax_detail_report_data()
                self.assertIsNone(report["tax_control"])
                self.assertEqual(
                    report["settlement"]["booked"], 20 if accounts else None
                )
                self.assertIn(
                    b"Account figures are unavailable",
                    b64decode(statement.detail_file),
                )
                statement.action_reopen()

    def test_document_difference_uses_the_u30_rate(self):
        sale = "sales_20_code022"
        invoice = self._invoice("2026-06-04", sale, 2.53, post=False)
        invoice.invoice_line_ids.tax_ids = invoice.invoice_line_ids.tax_ids.copy(
            {"name": "Synthetic divergent VAT rate", "amount": 10}
        )
        invoice.action_post()
        self._invoice("2026-06-05", sale, 100)
        statement = self._statement()
        statement.action_complete()
        section = statement._get_tax_detail_report_data()["sections"][0]
        low_rate, correct_rate = section["rates"]
        difference = Decimal("-0.26")
        self.assertEqual(low_rate["rate"], "10%")
        self.assertEqual(low_rate["rows"][0]["difference"], difference)
        self.assertEqual(low_rate["subtotal"]["difference"], difference)
        self.assertEqual(correct_rate["rows"][0]["difference"], 0)
        self.assertEqual(section["total"]["difference"], difference)
        root = etree.HTML(b64decode(statement.detail_file))
        rows = root.xpath("//table[@class='esn-documents']//tr[count(td)=7]")
        self.assertEqual(
            [row.xpath("normalize-space(td[last()])") for row in rows], ["-0.26", ""]
        )

    def test_credit_label_and_report_header(self):
        self.company.partner_id.write(
            {"street": "Synthetic Street 1", "zip": "1234", "city": "Synthetic City"}
        )
        self.company.write(
            {"l10n_at_fastnr": "123456789", "l10n_at_submitter_fastnr": "234567890"}
        )
        self._invoice("2026-06-05", "purchase_20_code060", 100, "in_invoice")
        statement = self._statement()
        report = self.env["ir.actions.report"]
        html = report._render_qweb_html(REPORT, statement.ids)[0]
        root = etree.HTML(html)
        header = root.xpath("normalize-space(//div[@class='header'])")
        for text in (
            self.company.name,
            "Synthetic Street 1",
            "1234 Synthetic City",
            "Tax Office 12 Tax No.: 12 345/6789",
            "Submitter: Tax Office 23 Tax No.: 23 456/7890",
            "From: June 2026 To: June 2026",
            "Created on:",
            "Amounts in EUR",
        ):
            self.assertIn(text, header)
        terms = set()

        def collect_term(term):
            terms.add(term)
            return term

        for xmlid in ("tax_detail_report", "tax_detail_report_header"):
            view = self.env.ref(f"l10n_at_tax_statement.{xmlid}")
            xml_translate(collect_term, view.with_context(lang="en_US").arch_db)
        self.assertLessEqual(
            {"From:", "To:", "Created on:", "Tax Office", "Tax No.:", "Submitter:"},
            terms,
        )
        summary = root.xpath("//table[@class='esn-summary']")[0]
        self.assertEqual(
            summary.xpath("tbody/tr[count(td)=4]/td[1]/text()"), ["000", "060"]
        )
        self.assertEqual(
            summary.xpath("normalize-space(tbody/tr[td[1]='000']/td[3])"), "0.00"
        )
        subtotal = summary.xpath("tbody/tr[td[1][@colspan='2']]/td")
        self.assertEqual(
            [cell.xpath("normalize-space(.)") for cell in subtotal],
            ["Total deductible input VAT", "", "20.00"],
        )
        credit_cells = root.xpath(
            "//tr[td/span[normalize-space()='VAT Credit']]/td[last()]"
        )
        self.assertEqual([cell.text for cell in credit_cells], ["20.00", "20.00"])
        self.assertNotIn(b"VAT Payable", html)
        self.company.l10n_at_fastnr = False
        self.assertIn(
            b"Tax number missing", report._render_qweb_html(REPORT, statement.ids)[0]
        )

    def test_amount_format_uses_company_language(self):
        self.env["res.lang"]._activate_lang("de_DE")
        self.company.partner_id.lang = "de_DE"
        statement = self._statement().with_context(lang="en_US")
        formatter = statement._get_tax_detail_amount_formatter()
        self.assertEqual(formatter(Decimal("1234.56")), "1.234,56")

    def test_total_mismatch_aborts_completion(self):
        self._invoice("2026-06-05", "sales_20_code022", 100)
        statement = self._statement()
        details = self.env["l10n.at.tax.statement.detail"]
        prepare = type(details)._get_detail_values

        def mismatched_detail(model, *args):
            vals = prepare(model, *args)
            vals[0]["base_amount"] += 1
            return vals

        with patch.object(type(details), "_get_detail_values", mismatched_detail):
            with self.assertRaisesRegex(UserError, r"KZ022.*101\.00.*100\.00"):
                statement.action_complete()
        self.assertEqual(statement.state, "draft")
        self.assertFalse(statement.xml_file)
        self.assertFalse(statement.detail_ids)

    def test_pdf_failure_rolls_back_completion(self):
        self._invoice("2026-06-05", "sales_20_code022", 100)
        statement = self._statement()
        with self._mock_pdf(b"<html/>"), self.assertRaisesRegex(UserError, "PDF"):
            statement.action_complete()
        self.assertEqual(statement.state, "draft")
        self.assertFalse(statement.xml_file)
        self.assertFalse(statement.line_ids)
        self.assertFalse(statement.detail_ids)
        self.assertFalse(statement.detail_file)
        self.assertFalse(statement.detail_date)

    def test_manually_tagged_tax_without_base(self):
        expression = self.env.ref("l10n_at.tax_report_line_l10n_at_tva_line_5_1_tag")
        tag_ids = expression._get_matching_tags(sign="+").ids
        label = "Synthetic VAT adjustment"
        entry = (
            self.env["account.move"]
            .with_company(self.company)
            .create(
                {
                    "date": "2026-06-05",
                    "journal_id": self.chart.ref("general").id,
                    "line_ids": [
                        Command.create(
                            {
                                "account_id": self.chart.ref(
                                    "chart_at_template_2500"
                                ).id,
                                "name": label,
                                "debit": 17,
                                "tax_tag_ids": [Command.set(tag_ids)],
                            }
                        ),
                        Command.create(
                            {
                                "account_id": self.chart.ref(
                                    "chart_at_template_5010"
                                ).id,
                                "credit": 17,
                            }
                        ),
                    ],
                }
            )
        )
        entry.action_post()
        row = self._draft_rows(self._statement())["KZ060", entry.id]
        self.assertEqual(row["label"], label)
        self.assertEqual(row["tax_amount"], 17)
        self.assertIsNone(row["base_amount"])

    def test_detail_access_is_company_specific_and_read_only(self):
        self._invoice("2026-06-05", "sales_20_code022", 100)
        statement = self._statement()
        statement.action_complete()
        other_company = self.env.ref("base.main_company")
        accountant = new_test_user(
            self.env,
            login="vat-detail-accountant",
            groups="account.group_account_user",
            company_id=self.company.id,
            company_ids=[Command.set((self.company | other_company).ids)],
        )
        detail = statement.detail_ids.with_user(accountant).with_context(
            allowed_company_ids=self.company.ids
        )
        self.assertEqual(detail.read(["code"])[0]["code"], "KZ022")
        with self.assertRaises(AccessError):
            detail.write({"label": "Synthetic edit"})
        with self.assertRaises(AccessError):
            detail.unlink()
        with self.assertRaises(AccessError):
            detail.with_context(allowed_company_ids=other_company.ids).read(["code"])

    def test_control_input_vat_from_base(self):
        bill = self._invoice(
            "2026-06-04", "purchase_20_code060", 100, "in_invoice", post=False
        )
        bill.line_ids.filtered("tax_line_id").amount_currency = 20.05
        bill.action_post()
        self.assertEqual(bill.amount_tax, 20.05)
        control = self._statement()._get_tax_detail_report_data()["tax_control"]
        row = next(row for row in control if row["label"].startswith("2500 "))
        self.assertEqual(
            [Decimal(row[key]) for key in ("booked", "expected", "difference")],
            [Decimal("20.05"), Decimal("20.00"), Decimal("0.05")],
        )
